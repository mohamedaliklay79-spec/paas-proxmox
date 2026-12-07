#!/usr/bin/env bash
# install_framework.sh <framework>
# Installe Nginx et l'environnement d'exécution du framework choisi.
# Exécuté en root (directement dans un LXC, via sudo dans une VM).
set -euo pipefail

FRAMEWORK="${1:?framework manquant}"
export DEBIAN_FRONTEND=noninteractive

log() { echo "[install] $*"; }

case "$FRAMEWORK" in
  django|flask|nodejs|laravel|static) ;;
  *) echo "Framework inconnu : $FRAMEWORK" >&2; exit 2 ;;
esac

# Une VM cloud-init peut encore exécuter apt au premier démarrage.
if command -v cloud-init >/dev/null 2>&1; then
  log "Attente de la fin de cloud-init..."
  cloud-init status --wait >/dev/null 2>&1 || true
fi

log "Mise à jour des paquets"
apt-get update -qq
apt-get install -y -qq --no-install-recommends \
  nginx git curl ca-certificates >/dev/null

case "$FRAMEWORK" in
  django|flask)
    log "Installation de Python 3 et venv"
    apt-get install -y -qq --no-install-recommends \
      python3 python3-venv python3-pip python3-dev build-essential >/dev/null
    ;;
  nodejs)
    if ! command -v node >/dev/null 2>&1 || ! node -v | grep -q '^v20'; then
      log "Installation de Node.js 20 (dépôt NodeSource)"
      curl -fsSL https://deb.nodesource.com/setup_20.x | bash - >/dev/null
      apt-get install -y -qq nodejs >/dev/null
    fi
    log "Node.js $(node -v), npm $(npm -v)"
    ;;
  laravel)
    log "Installation de PHP-FPM et Composer"
    apt-get install -y -qq --no-install-recommends \
      php-fpm php-cli php-mbstring php-xml php-curl php-zip php-sqlite3 \
      php-bcmath php-intl unzip composer >/dev/null
    ;;
  static)
    log "Site statique : Nginx suffit"
    ;;
esac

# Utilisateur non privilégié qui exécutera l'application.
if ! id paasapp >/dev/null 2>&1; then
  useradd --system --create-home --home-dir /opt/paas --shell /usr/sbin/nologin paasapp
fi

systemctl enable --now nginx >/dev/null 2>&1 || true
log "Environnement $FRAMEWORK prêt"
