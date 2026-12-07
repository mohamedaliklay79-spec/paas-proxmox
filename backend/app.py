"""Backend Flask de la plateforme PaaS privée (Proxmox + Terraform).

Il reçoit les demandes de déploiement, les valide, réserve une adresse IP,
prépare un répertoire de travail Terraform par déploiement et lance
Terraform dans un thread séparé. L'état est conservé dans un fichier JSON
protégé par un verrou.
"""
from __future__ import annotations

import base64
import hmac
import ipaddress
import json
import os
import re
import shutil
import subprocess
import threading
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path

from flask import Flask, Response, jsonify, request, send_from_directory

import config as cfg
import pve

app = Flask(__name__, static_folder="static", static_url_path="/static")
app.json.sort_keys = False
app.json.ensure_ascii = False

# ------------------------------------------------------------------- Validation
NAME_RE = re.compile(r"^[a-z][a-z0-9-]{1,30}[a-z0-9]$")
BRANCH_RE = re.compile(r"^[A-Za-z0-9._/-]{1,100}$")
REPO_RE = re.compile(r"^https://github\.com/[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}$")

STATUS_PENDING = "en attente"
STATUS_CREATING = "création"
STATUS_ONLINE = "en ligne"
STATUS_FAILED = "échec"
STATUS_DELETING = "suppression"
ACTIVE = {STATUS_PENDING, STATUS_CREATING, STATUS_DELETING}


def validate(data: dict) -> tuple[dict, list[str]]:
    errors: list[str] = []
    name = str(data.get("name", "")).strip().lower()
    machine = str(data.get("machine_type", "")).strip()
    framework = str(data.get("framework", "")).strip()
    repo = str(data.get("repo_url", "")).strip()
    branch = str(data.get("branch", "") or "main").strip()
    size = str(data.get("size", "small")).strip()

    if repo.endswith(".git"):
        repo = repo[:-4]
    repo = repo.rstrip("/")

    if not NAME_RE.match(name):
        errors.append("Nom invalide : 3 à 32 caractères, minuscules, chiffres et tirets, commençant par une lettre.")
    if machine not in cfg.MACHINE_TYPES:
        errors.append("Type de machine invalide (lxc ou vm).")
    if framework not in cfg.FRAMEWORKS:
        errors.append("Framework non pris en charge.")
    if not REPO_RE.match(repo):
        errors.append("URL refusée : seules les URL https://github.com/utilisateur/projet sont acceptées.")
    if not BRANCH_RE.match(branch) or ".." in branch or branch.startswith(("-", "/")):
        errors.append("Nom de branche invalide.")
    if size not in cfg.SIZES:
        errors.append("Taille invalide.")
    clean = {"name": name, "machine_type": machine, "framework": framework,
             "repo_url": repo, "branch": branch, "size": size}
    if not errors and repo_missing(repo):
        errors.append("Dépôt GitHub introuvable ou privé (seuls les dépôts publics sont pris en charge).")
    return clean, errors


def repo_missing(repo: str) -> bool:
    """Interroge le protocole HTTP de Git (sans authentification) : GitHub
    répond 401/404 pour un dépôt inexistant ou privé. En cas de problème
    réseau, on ne bloque pas : le script de déploiement revérifie."""
    url = f"{repo}.git/info/refs?service=git-upload-pack"
    try:
        req = urllib.request.Request(url, method="GET", headers={"User-Agent": "git/2.45"})
        with urllib.request.urlopen(req, timeout=8):
            return False
    except urllib.error.HTTPError as exc:
        return exc.code in (401, 403, 404)
    except Exception:  # noqa: BLE001
        return False


# ------------------------------------------------------------------- État JSON
class Store:
    """Stockage des déploiements dans un fichier JSON protégé par un verrou."""

    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.RLock()
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            self._write({})

    def _read(self) -> dict:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, FileNotFoundError):
            return {}

    def _write(self, data: dict) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.path)

    def all(self) -> dict:
        with self.lock:
            return self._read()

    def get(self, dep_id: str) -> dict | None:
        with self.lock:
            return self._read().get(dep_id)

    def update(self, dep_id: str, **fields) -> dict:
        with self.lock:
            data = self._read()
            data[dep_id].update(fields)
            data[dep_id]["updated_at"] = now()
            self._write(data)
            return data[dep_id]

    def delete(self, dep_id: str) -> None:
        with self.lock:
            data = self._read()
            data.pop(dep_id, None)
            self._write(data)

    def reserve(self, clean: dict, cluster_ids: set[int] | None = None) -> dict:
        """Vérifie l'unicité du nom, réserve une IP, un VMID et un nœud, puis
        enregistre le déploiement « en attente » — le tout sous verrou."""
        with self.lock:
            data = self._read()
            if any(d["name"] == clean["name"] for d in data.values()):
                raise ValueError(f"Une application nommée « {clean['name']} » existe déjà.")
            used_ips = {d["ip"] for d in data.values()}
            used_ids = {d["vm_id"] for d in data.values()} | (cluster_ids or set())
            ip = next((str(a) for a in ip_pool() if str(a) not in used_ips), None)
            if ip is None:
                raise ValueError("Plus aucune adresse IP libre dans le pool.")
            vm_id = next((i for i in range(cfg.VMID_START, cfg.VMID_END + 1) if i not in used_ids), None)
            if vm_id is None:
                raise ValueError("Plus aucun VMID libre.")
            if clean["machine_type"] == "vm":
                node = cfg.VM_TEMPLATE_NODE  # le clone se fait sur le nœud du template
            else:
                load = {n: 0 for n in cfg.PVE_NODES}
                for d in data.values():
                    if d["node"] in load:
                        load[d["node"]] += 1
                node = min(load, key=lambda n: (load[n], cfg.PVE_NODES.index(n)))
            dep_id = uuid.uuid4().hex[:8]
            size = cfg.SIZES[clean["size"]]
            record = {
                **clean, "id": dep_id, "ip": ip, "vm_id": vm_id, "node": node,
                "cores": size["cores"], "memory": size["memory"], "disk": size["disk"],
                "status": STATUS_PENDING, "url": f"http://{ip}/", "error": "",
                "created_at": now(), "updated_at": now(),
            }
            data[dep_id] = record
            self._write(data)
            return record


def now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def ip_pool():
    start = ipaddress.IPv4Address(cfg.IP_POOL_START)
    end = ipaddress.IPv4Address(cfg.IP_POOL_END)
    return (ipaddress.IPv4Address(i) for i in range(int(start), int(end) + 1))


store = Store(cfg.STATE_FILE)


# ------------------------------------------------------------------- Terraform
def api_token() -> str:
    token = os.environ.get("PROXMOX_VE_API_TOKEN", "")
    if not token and cfg.PVE_TOKEN_FILE and Path(cfg.PVE_TOKEN_FILE).exists():
        token = Path(cfg.PVE_TOKEN_FILE).read_text(encoding="utf-8").strip()
    return token


def work_dir(dep_id: str) -> Path:
    return cfg.DEPLOY_DIR / dep_id


def log_path(dep_id: str) -> Path:
    return work_dir(dep_id) / "deploy.log"


def tf_env() -> dict:
    env = os.environ.copy()
    env["PROXMOX_VE_API_TOKEN"] = api_token()
    env["TF_IN_AUTOMATION"] = "1"
    env["TF_INPUT"] = "0"
    env["TF_PLUGIN_CACHE_DIR"] = str(cfg.PLUGIN_CACHE)
    cfg.PLUGIN_CACHE.mkdir(parents=True, exist_ok=True)
    return env


# Le cache de plugins Terraform n'accepte pas deux « init » simultanés :
# les initialisations sont donc sérialisées (apply/destroy restent parallèles).
INIT_LOCK = threading.Lock()


def run_tf(dep_id: str, *args: str) -> int:
    """Lance une commande Terraform et ajoute sa sortie au journal."""
    if args and args[0] == "init":
        with INIT_LOCK:
            return _run_tf(dep_id, *args)
    return _run_tf(dep_id, *args)


def _run_tf(dep_id: str, *args: str) -> int:
    with log_path(dep_id).open("a", encoding="utf-8") as log:
        log.write(f"\n$ terraform {' '.join(args)}\n")
        log.flush()
        proc = subprocess.Popen(
            [cfg.TERRAFORM_BIN, *args, "-no-color"],
            cwd=work_dir(dep_id), env=tf_env(),
            stdout=log, stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return proc.wait()


def prepare_workspace(dep: dict) -> None:
    wd = work_dir(dep["id"])
    if wd.exists():
        shutil.rmtree(wd)
    shutil.copytree(cfg.TEMPLATE_DIR, wd, ignore=shutil.ignore_patterns(".terraform*", "*.tfstate*"))
    tfvars = {
        "pve_endpoint": cfg.PVE_ENDPOINT,
        "pve_insecure": cfg.PVE_INSECURE,
        "machine_type": dep["machine_type"],
        "app_name": dep["name"],
        "framework": dep["framework"],
        "repo_url": dep["repo_url"],
        "branch": dep["branch"],
        "node": dep["node"],
        "vm_id": dep["vm_id"],
        "cores": dep["cores"],
        "memory": dep["memory"],
        "disk_size": dep["disk"],
        "ip_cidr": f"{dep['ip']}/{cfg.NETMASK_BITS}",
        "gateway": cfg.GATEWAY,
        "dns": cfg.DNS,
        "bridge": cfg.BRIDGE,
        "datastore": cfg.DATASTORE,
        "lxc_template": cfg.LXC_TEMPLATE,
        "vm_template_id": cfg.VM_TEMPLATE_ID,
        "vm_template_node": cfg.VM_TEMPLATE_NODE,
        "ssh_public_key_path": cfg.SSH_PUBLIC_KEY.replace("\\", "/"),
        "ssh_private_key_path": cfg.SSH_PRIVATE_KEY.replace("\\", "/"),
    }
    # Aucun secret dans ce fichier : le jeton reste dans l'environnement.
    (wd / "terraform.tfvars.json").write_text(json.dumps(tfvars, indent=2), encoding="utf-8")
    log_path(dep["id"]).write_text(
        f"Déploiement {dep['id']} – {dep['name']} ({dep['framework']}, {dep['machine_type']}) "
        f"sur {dep['node']}, IP {dep['ip']}, VMID {dep['vm_id']}\n", encoding="utf-8")


def deploy_worker(dep_id: str) -> None:
    dep = store.get(dep_id)
    started = datetime.now()
    try:
        prepare_workspace(dep)
        store.update(dep_id, status=STATUS_CREATING)
        if run_tf(dep_id, "init", "-input=false") != 0:
            raise RuntimeError("terraform init a échoué")
        if run_tf(dep_id, "apply", "-auto-approve", "-input=false") != 0:
            raise RuntimeError("terraform apply a échoué")
        duration = int((datetime.now() - started).total_seconds())
        store.update(dep_id, status=STATUS_ONLINE, error="", duration_s=duration)
    except Exception as exc:  # noqa: BLE001 - toute erreur est remontée à l'interface
        with log_path(dep_id).open("a", encoding="utf-8") as log:
            log.write(f"\n[plateforme] ERREUR : {exc}\n")
        store.update(dep_id, status=STATUS_FAILED, error=str(exc))


def destroy_worker(dep_id: str) -> None:
    dep = store.get(dep_id)
    try:
        if not work_dir(dep_id).exists():
            prepare_workspace(dep)
        if not (work_dir(dep_id) / ".terraform").exists():
            run_tf(dep_id, "init", "-input=false")
        if run_tf(dep_id, "destroy", "-auto-approve", "-input=false") != 0:
            # Second essai avec un répertoire .terraform reconstruit
            # (cas d'un init précédent interrompu ou corrompu).
            shutil.rmtree(work_dir(dep_id) / ".terraform", ignore_errors=True)
            run_tf(dep_id, "init", "-input=false")
            if run_tf(dep_id, "destroy", "-auto-approve", "-input=false") != 0:
                raise RuntimeError("terraform destroy a échoué")
        # Vérification côté Proxmox : rien ne doit subsister (invité orphelin).
        msg = pve.remove_orphan(dep["vm_id"], dep["name"])
        if msg:
            with log_path(dep_id).open("a", encoding="utf-8") as log:
                log.write(f"\n[plateforme] {msg}\n")
        store.delete(dep_id)  # libère l'adresse IP et le VMID
        shutil.rmtree(work_dir(dep_id), ignore_errors=True)
    except Exception as exc:  # noqa: BLE001
        with log_path(dep_id).open("a", encoding="utf-8") as log:
            log.write(f"\n[plateforme] ERREUR : {exc}\n")
        store.update(dep_id, status=STATUS_FAILED, error=str(exc))


def start_thread(target, dep_id: str) -> None:
    threading.Thread(target=target, args=(dep_id,), daemon=True, name=f"{target.__name__}-{dep_id}").start()


# ------------------------------------------------------- Authentification
def auth_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if cfg.BASIC_AUTH_USER and cfg.BASIC_AUTH_PASSWORD:
            header = request.headers.get("Authorization", "")
            ok = False
            if header.startswith("Basic "):
                try:
                    user, _, pwd = base64.b64decode(header[6:]).decode().partition(":")
                    ok = hmac.compare_digest(user, cfg.BASIC_AUTH_USER) and \
                        hmac.compare_digest(pwd, cfg.BASIC_AUTH_PASSWORD)
                except Exception:  # noqa: BLE001
                    ok = False
            if not ok:
                return Response("Authentification requise", 401,
                                {"WWW-Authenticate": 'Basic realm="PaaS Proxmox"'})
        return view(*args, **kwargs)
    return wrapper


def public(dep: dict) -> dict:
    return {k: v for k, v in dep.items()}


# ------------------------------------------------------------------- Routes
@app.get("/")
@auth_required
def index():
    return send_from_directory(app.static_folder, "index.html")


@app.get("/api/options")
@auth_required
def options():
    return jsonify({
        "frameworks": cfg.FRAMEWORKS,
        "machine_types": cfg.MACHINE_TYPES,
        "sizes": {k: v["label"] for k, v in cfg.SIZES.items()},
        "nodes": cfg.PVE_NODES,
        "ip_pool": f"{cfg.IP_POOL_START} – {cfg.IP_POOL_END}",
    })


@app.post("/api/deploy")
@auth_required
def deploy():
    data = request.get_json(silent=True) or {}
    clean, errors = validate(data)
    if errors:
        return jsonify({"errors": errors}), 400
    try:
        cluster_ids = pve.used_vmids()  # VMID déjà pris sur le cluster
    except Exception:  # noqa: BLE001 - l'API peut être momentanément injoignable
        cluster_ids = set()
    try:
        dep = store.reserve(clean, cluster_ids)
    except ValueError as exc:
        return jsonify({"errors": [str(exc)]}), 409
    start_thread(deploy_worker, dep["id"])
    return jsonify(public(dep)), 202


@app.get("/api/deployments")
@auth_required
def list_deployments():
    deps = sorted(store.all().values(), key=lambda d: d["created_at"], reverse=True)
    return jsonify([public(d) for d in deps])


@app.get("/api/deployments/<dep_id>")
@auth_required
def get_deployment(dep_id):
    dep = store.get(dep_id)
    if not dep:
        return jsonify({"errors": ["Déploiement introuvable."]}), 404
    return jsonify(public(dep))


@app.get("/api/deployments/<dep_id>/logs")
@auth_required
def get_logs(dep_id):
    if not store.get(dep_id):
        return jsonify({"errors": ["Déploiement introuvable."]}), 404
    lines = min(max(int(request.args.get("lines", 200)), 10), 2000)
    path = log_path(dep_id)
    text = path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""
    return jsonify({"id": dep_id, "lines": text.splitlines()[-lines:]})


@app.delete("/api/deployments/<dep_id>")
@auth_required
def delete_deployment(dep_id):
    dep = store.get(dep_id)
    if not dep:
        return jsonify({"errors": ["Déploiement introuvable."]}), 404
    if dep["status"] in ACTIVE:
        return jsonify({"errors": ["Une opération est déjà en cours sur ce déploiement."]}), 409
    store.update(dep_id, status=STATUS_DELETING, error="")
    start_thread(destroy_worker, dep_id)
    return jsonify(store.get(dep_id)), 202


def recover_interrupted() -> None:
    """Au démarrage, un déploiement resté « en cours » a été interrompu."""
    for dep in store.all().values():
        if dep["status"] in ACTIVE:
            store.update(dep["id"], status=STATUS_FAILED,
                         error="Opération interrompue par un redémarrage de la plateforme.")


if __name__ == "__main__":
    if not api_token():
        print("ATTENTION : aucun jeton d'API Proxmox (PROXMOX_VE_API_TOKEN ou PVE_TOKEN_FILE).")
    recover_interrupted()
    print(f"Plateforme PaaS disponible sur http://{cfg.HOST}:{cfg.PORT}/")
    app.run(host=cfg.HOST, port=cfg.PORT, threaded=True)
