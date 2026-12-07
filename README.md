# PaaS privée – Proxmox VE · Terraform · Flask

Plateforme qui déploie une application web à partir d'un dépôt GitHub public,
dans un conteneur LXC ou une machine virtuelle créé(e) à la demande sur un
cluster Proxmox VE. L'utilisateur choisit le type de machine, le framework
(Django, Flask, Node.js, Laravel ou site statique), le dépôt, la branche et la
taille ; la plateforme crée la machine avec Terraform, installe
l'environnement, clone et lance l'application derrière Nginx, puis affiche son
adresse.

```
Navigateur ──HTTP──▶ Backend Flask ──▶ terraform apply (1 répertoire / déploiement)
                         │                    │  provider bpg/proxmox (jeton API)
                         │                    ▼
                         │             Proxmox VE : LXC Debian 13 ou VM Ubuntu 24.04
                         │                    │  SSH : install_framework.sh, deploy_app.sh
                         └── état JSON        ▼
                                       Nginx :80 ─▶ systemd (gunicorn / npm / php-fpm)
```

## Arborescence

| Chemin | Rôle |
|---|---|
| `backend/app.py` | API REST, validation, allocation IP/VMID/nœud, threads Terraform |
| `backend/config.py` | Paramètres lus dans `.env` |
| `backend/pve.py` | Client API Proxmox : VMID occupés, nettoyage d'invités orphelins |
| `backend/static/` | Interface web (HTML/CSS/JS, mode sombre, responsive) |
| `terraform/template/` | Template Terraform unique (`machine_type` = `lxc` ou `vm`) |
| `terraform/template/scripts/install_framework.sh` | Nginx + runtime du framework |
| `terraform/template/scripts/deploy_app.sh` | Clonage, dépendances, service systemd, site Nginx, contrôle HTTP |
| `deployments/<id>/` | Copie du template, `terraform.tfvars.json`, état et `deploy.log` (généré) |

## Prérequis côté Proxmox

1. **Compte de service à privilèges réduits** :
   ```bash
   pveum role add PaaSRole -privs "VM.Allocate VM.Clone VM.Audit VM.PowerMgmt \
     VM.Config.CDROM VM.Config.Cloudinit VM.Config.CPU VM.Config.Disk VM.Config.HWType \
     VM.Config.Memory VM.Config.Network VM.Config.Options \
     Datastore.AllocateSpace Datastore.Audit Sys.Audit SDN.Use"
   pveum user add paas@pve
   pveum acl modify / -user paas@pve -role PaaSRole
   pveum user token add paas@pve api --privsep 0     # noter le secret affiché
   ```
2. **Template LXC** sur chaque nœud :
   `pveam download local debian-13-standard_13.6-1_amd64.tar.zst`
3. **Template VM cloud-init** (ID 9000) pour le mode VM :
   ```bash
   wget https://cloud-images.ubuntu.com/noble/current/noble-server-cloudimg-amd64.img
   qm create 9000 --name ubuntu-noble-cloud --memory 1024 --cores 1 --net0 virtio,bridge=vmbr0 \
     --scsihw virtio-scsi-pci --serial0 socket --vga serial0 --ostype l26   # + --kvm 0 sans KVM imbriqué
   qm set 9000 --scsi0 zfs-data:0,import-from=$PWD/noble-server-cloudimg-amd64.img
   qm set 9000 --ide2 zfs-data:cloudinit --boot order=scsi0 --ciupgrade 0
   qm template 9000
   ```
4. Un pool d'adresses IP libres sur le réseau des machines (ici `192.168.131.100-150`).

## Installation du backend

```powershell
cd paas-proxmox
python -m venv .venv
.venv\Scripts\pip install -r backend\requirements.txt
copy .env.example .env          # puis adapter les valeurs
ssh-keygen -t ed25519 -f $HOME\.ssh\paas_deploy -N '""'   # clé de provisionnement
```

Le **jeton API** n'est jamais écrit dans le projet : placer
`paas@pve!api=<secret>` dans un fichier hors du dépôt (`PVE_TOKEN_FILE`) ou
dans la variable d'environnement `PROXMOX_VE_API_TOKEN`. Le backend le
transmet à Terraform par l'environnement ; `terraform.tfvars.json` n'en
contient pas.

Terraform ≥ 1.5 doit être installé (`TERRAFORM_BIN`).

## Lancement

```powershell
cd backend
..\.venv\Scripts\python app.py      # http://127.0.0.1:5000
```

Pour protéger l'interface et l'API, renseigner `BASIC_AUTH_USER` et
`BASIC_AUTH_PASSWORD` dans `.env` (authentification HTTP Basic).

## API

| Méthode | Route | Description |
|---|---|---|
| `GET` | `/api/options` | Frameworks, types de machine, tailles, nœuds, pool IP |
| `POST` | `/api/deploy` | Crée un déploiement (`202`), `400` si entrée invalide, `409` si nom pris / pool épuisé |
| `GET` | `/api/deployments` | Liste des déploiements |
| `GET` | `/api/deployments/<id>` | Détail |
| `GET` | `/api/deployments/<id>/logs?lines=200` | Dernières lignes du journal |
| `DELETE` | `/api/deployments/<id>` | `terraform destroy` puis libération de l'IP et du VMID |

Exemple :

```bash
curl -X POST http://127.0.0.1:5000/api/deploy -H "Content-Type: application/json" -d '{
  "name": "site-statique", "machine_type": "lxc", "framework": "static",
  "repo_url": "https://github.com/cloudacademy/static-website-example",
  "branch": "master", "size": "small"}'
```

Statuts : `en attente` → `création` → `en ligne` ou `échec` ; `suppression`
pendant la destruction.

## Conventions attendues dans les dépôts

| Framework | Détection / démarrage |
|---|---|
| Statique | `index.html` à la racine ou dans `public/`, `dist/`, `build/`, `docs/`, `site/`. Si `package.json` contient un script `build` (React, Vue, Vite…) : Node.js 20, `npm ci`, `npm run build`, puis `dist/`, `build/` ou `out/` servi avec repli sur `index.html` (routes côté client) |
| Flask | `requirements.txt` ; objet `app` dans `wsgi.py`, `app.py`, `main.py`, `application.py`, `run.py` ou `server.py` ; Gunicorn |
| Django | `manage.py` + module `*/wsgi.py` ; `migrate`, `collectstatic`, Gunicorn |
| Node.js | `package.json` ; `npm ci`, `npm run build` si présent, `npm start` (`PORT=8000`) |
| Laravel | `composer.json`, `artisan` ; base SQLite, `key:generate`, `migrate`, PHP-FPM |

L'application tourne sous l'utilisateur non privilégié `paasapp`, supervisée
par systemd (`paas-<nom>`) ; Nginx écoute sur le port 80.

## Sécurité

- Validation stricte : expressions régulières et listes blanches pour le nom,
  la branche, le framework, la taille et le type ; seules les URL
  `https://github.com/<utilisateur>/<projet>` sont acceptées, et le dépôt doit
  exister et être public (vérifié à la soumission puis dans le script).
- Les scripts revalident leurs arguments, qui sont toujours passés entre
  guillemets simples.
- Jeton API hors du projet, transmis par variable d'environnement.
- Compte Proxmox dédié `paas@pve` limité au rôle `PaaSRole`.
- Seuls les invités tagués `paas` et portant le nom attendu peuvent être
  supprimés par le nettoyage automatique.

## Robustesse

- Les `terraform init` sont sérialisés (le cache de plugins n'accepte pas les
  accès concurrents) ; les `apply` restent parallèles.
- Au redémarrage du backend, les opérations interrompues passent en `échec`.
- La suppression reconstruit `.terraform` et réessaie si le premier `destroy`
  échoue, puis vérifie via l'API Proxmox qu'aucun invité ne subsiste.
- Les VMID déjà présents sur le cluster ne sont jamais réattribués.
