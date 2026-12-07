"""Configuration de la plateforme, lue dans les variables d'environnement
(ou dans un fichier .env à la racine du projet)."""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _load_dotenv(path: Path) -> None:
    """Petit chargeur .env sans dépendance externe."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_dotenv(BASE_DIR / ".env")


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


# --- Proxmox -----------------------------------------------------------------
PVE_ENDPOINT = env("PVE_ENDPOINT", "https://192.168.131.11:8006/")
PVE_INSECURE = env("PVE_INSECURE", "true").lower() == "true"
# Jeton d'API : lu dans PROXMOX_VE_API_TOKEN ou dans le fichier PVE_TOKEN_FILE.
# Il est transmis à Terraform par variable d'environnement, jamais écrit dans un fichier.
PVE_TOKEN_FILE = env("PVE_TOKEN_FILE", "")
PVE_NODES = [n.strip() for n in env("PVE_NODES", "pve1,pve2,pve3").split(",") if n.strip()]
DATASTORE = env("PVE_DATASTORE", "zfs-data")
BRIDGE = env("PVE_BRIDGE", "vmbr0")
LXC_TEMPLATE = env("LXC_TEMPLATE", "local:vztmpl/debian-13-standard_13.6-1_amd64.tar.zst")
VM_TEMPLATE_ID = int(env("VM_TEMPLATE_ID", "9000"))
VM_TEMPLATE_NODE = env("VM_TEMPLATE_NODE", "pve1")
VMID_START = int(env("VMID_START", "300"))
VMID_END = int(env("VMID_END", "399"))

# --- Réseau ------------------------------------------------------------------
IP_POOL_START = env("IP_POOL_START", "192.168.131.100")
IP_POOL_END = env("IP_POOL_END", "192.168.131.150")
NETMASK_BITS = int(env("NETMASK_BITS", "24"))
GATEWAY = env("GATEWAY", "192.168.131.2")
DNS = env("DNS", "192.168.131.2")

# --- SSH (clé utilisée par Terraform pour provisionner les machines) --------
SSH_PUBLIC_KEY = env("SSH_PUBLIC_KEY", str(Path.home() / ".ssh" / "paas_deploy.pub"))
SSH_PRIVATE_KEY = env("SSH_PRIVATE_KEY", str(Path.home() / ".ssh" / "paas_deploy"))

# --- Terraform ---------------------------------------------------------------
TERRAFORM_BIN = env("TERRAFORM_BIN", "terraform")
TEMPLATE_DIR = BASE_DIR / "terraform" / "template"
DEPLOY_DIR = BASE_DIR / "deployments"
STATE_FILE = BASE_DIR / "deployments" / "deployments.json"
PLUGIN_CACHE = BASE_DIR / ".terraform-plugin-cache"

# --- Application -------------------------------------------------------------
HOST = env("PAAS_HOST", "127.0.0.1")
PORT = int(env("PAAS_PORT", "5000"))
# Authentification HTTP Basic facultative (activée si les deux sont définis).
BASIC_AUTH_USER = env("BASIC_AUTH_USER", "")
BASIC_AUTH_PASSWORD = env("BASIC_AUTH_PASSWORD", "")

# Tailles proposées à l'utilisateur.
SIZES = {
    "small":  {"label": "Petite (1 vCPU, 512 Mo, 4 Go)",  "cores": 1, "memory": 512,  "disk": 4},
    "medium": {"label": "Moyenne (2 vCPU, 1 Go, 8 Go)",   "cores": 2, "memory": 1024, "disk": 8},
    "large":  {"label": "Grande (2 vCPU, 2 Go, 16 Go)",   "cores": 2, "memory": 2048, "disk": 16},
}
FRAMEWORKS = {
    "django": "Django",
    "flask": "Flask",
    "nodejs": "Node.js",
    "laravel": "Laravel",
    "static": "Site statique",
}
MACHINE_TYPES = {"lxc": "Conteneur LXC", "vm": "Machine virtuelle"}
