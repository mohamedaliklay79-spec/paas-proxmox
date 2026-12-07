"""Petit client de l'API REST Proxmox (lecture des invités, nettoyage).

Utilisé en complément de Terraform pour :
- éviter d'attribuer un VMID déjà présent sur le cluster ;
- supprimer un invité orphelin (créé par la plateforme mais absent de l'état
  Terraform, par exemple après une interruption brutale).
Seuls les invités portant le tag « paas » et le nom attendu sont supprimés.
"""
from __future__ import annotations

import json
import ssl
import time
import urllib.parse
import urllib.request

import config as cfg


def _token() -> str:
    import os
    tok = os.environ.get("PROXMOX_VE_API_TOKEN", "").strip()
    if not tok and cfg.PVE_TOKEN_FILE:
        with open(cfg.PVE_TOKEN_FILE, encoding="utf-8") as fh:
            tok = fh.read().strip()
    return tok


def _call(method: str, path: str, params: dict | None = None):
    url = cfg.PVE_ENDPOINT.rstrip("/") + "/api2/json" + path
    data = None
    if params and method in ("GET", "DELETE"):
        url += "?" + urllib.parse.urlencode(params)
    elif params:
        data = urllib.parse.urlencode(params).encode()
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Authorization": f"PVEAPIToken={_token()}"})
    ctx = ssl._create_unverified_context() if cfg.PVE_INSECURE else ssl.create_default_context()
    with urllib.request.urlopen(req, context=ctx, timeout=15) as resp:
        return json.loads(resp.read().decode())["data"]


def guests() -> list[dict]:
    return _call("GET", "/cluster/resources", {"type": "vm"})


def used_vmids() -> set[int]:
    return {int(g["vmid"]) for g in guests()}


def _wait_task(node: str, upid: str, timeout: int = 120) -> None:
    end = time.time() + timeout
    while time.time() < end:
        st = _call("GET", f"/nodes/{node}/tasks/{urllib.parse.quote(upid, safe='')}/status")
        if st.get("status") == "stopped":
            return
        time.sleep(2)


def remove_orphan(vmid: int, name: str) -> str | None:
    """Supprime l'invité `vmid` s'il existe encore, porte le tag paas et le nom
    attendu. Retourne un message décrivant l'action, ou None."""
    g = next((g for g in guests() if int(g["vmid"]) == vmid), None)
    if g is None:
        return None
    tags = (g.get("tags") or "").replace(",", ";").split(";")
    if "paas" not in tags or g.get("name") != name:
        return f"VMID {vmid} occupé par un invité étranger à la plateforme : non supprimé."
    kind = "lxc" if g["type"] == "lxc" else "qemu"
    base = f"/nodes/{g['node']}/{kind}/{vmid}"
    if g.get("status") == "running":
        _wait_task(g["node"], _call("POST", base + "/status/stop"))
    _wait_task(g["node"], _call("DELETE", base, {"purge": 1, "destroy-unreferenced-disks": 1}))
    return f"Invité orphelin {kind} {vmid} ({name}) supprimé sur {g['node']}."
