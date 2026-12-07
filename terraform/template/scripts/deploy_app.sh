#!/usr/bin/env bash
# deploy_app.sh <framework> <repo_url> <branch> <app_name>
# Clone le dépôt, installe les dépendances, crée le service systemd
# et configure Nginx comme point d'entrée sur le port 80.
set -euo pipefail

FRAMEWORK="${1:?framework manquant}"
REPO_URL="${2:?url manquante}"
BRANCH="${3:-main}"
APP_NAME="${4:?nom manquant}"

# Contrôle défensif (le backend a déjà validé ces valeurs).
[[ "$REPO_URL" =~ ^https://github\.com/[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}$ ]] || { echo "URL refusée" >&2; exit 2; }
[[ "$BRANCH"   =~ ^[A-Za-z0-9._/-]{1,100}$ ]] || { echo "Branche refusée" >&2; exit 2; }
[[ "$APP_NAME" =~ ^[a-z][a-z0-9-]{1,30}[a-z0-9]$ ]] || { echo "Nom refusé" >&2; exit 2; }

APP_DIR="/opt/paas/$APP_NAME"
APP_PORT=8000
SERVICE="paas-$APP_NAME"
log() { echo "[deploy] $*"; }

# ---------------------------------------------------------------- Code source
# Jamais de demande d'identifiants : un dépôt absent ou privé doit échouer vite.
export GIT_TERMINAL_PROMPT=0 GIT_ASKPASS=/bin/true
log "Vérification du dépôt $REPO_URL (branche $BRANCH)"
if ! timeout 60 git ls-remote --exit-code --heads "$REPO_URL" "$BRANCH" >/dev/null 2>&1; then
  echo "[deploy] ERREUR : dépôt inaccessible (inexistant ou privé) ou branche « $BRANCH » introuvable." >&2
  exit 3
fi
log "Clonage de $REPO_URL (branche $BRANCH)"
rm -rf "$APP_DIR"
timeout 600 git clone --depth 1 --branch "$BRANCH" "$REPO_URL" "$APP_DIR"
chown -R paasapp:paasapp "$APP_DIR"
cd "$APP_DIR"
log "Commit déployé : $(git -c safe.directory='*' -C "$APP_DIR" log -1 --format='%h %s')"

as_app() { runuser -u paasapp -- "$@"; }

write_service() {   # $1 = ExecStart, $2 = répertoire de travail, $3.. = Environment
  local exec_start="$1" workdir="$2"; shift 2
  {
    echo "[Unit]"
    echo "Description=PaaS application $APP_NAME ($FRAMEWORK)"
    echo "After=network.target"
    echo
    echo "[Service]"
    echo "User=paasapp"
    echo "Group=paasapp"
    echo "WorkingDirectory=$workdir"
    for e in "$@"; do echo "Environment=$e"; done
    echo "ExecStart=$exec_start"
    echo "Restart=always"
    echo "RestartSec=3"
    echo
    echo "[Install]"
    echo "WantedBy=multi-user.target"
  } > "/etc/systemd/system/$SERVICE.service"
  systemctl daemon-reload
  systemctl enable --now "$SERVICE" >/dev/null 2>&1
  systemctl restart "$SERVICE"
}

nginx_proxy() {     # $1 = en-tête Host transmis à l'application
  cat > /etc/nginx/sites-available/paas <<EOF
server {
    listen 80 default_server;
    server_name _;
    client_max_body_size 20m;

    location /static/ {
        alias $APP_DIR/staticfiles/;
        try_files \$uri @app;
    }
    location / {
        try_files /nonexistent @app;
    }
    location @app {
        proxy_pass http://127.0.0.1:$APP_PORT;
        proxy_set_header Host $1;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_read_timeout 120s;
    }
}
EOF
}

nginx_root() {      # $1 = racine ; $2 = "php" (Laravel) ou "spa" (application monopage)
  local root="$1" php_block="" fallback="=404"
  if [ "${2:-}" = "php" ]; then
    local sock; sock=$(ls /run/php/php*-fpm.sock 2>/dev/null | head -1)
    php_block="location ~ \.php\$ { include snippets/fastcgi-php.conf; fastcgi_pass unix:$sock; }"
    fallback="/index.php?\$query_string"
  elif [ "${2:-}" = "spa" ]; then
    fallback="/index.html"   # routes côté client (React Router, Vue Router...)
  fi
  cat > /etc/nginx/sites-available/paas <<EOF
server {
    listen 80 default_server;
    server_name _;
    root $root;
    index index.html index.htm index.php;
    location / {
        try_files \$uri \$uri/ $fallback;
    }
    $php_block
    location ~ /\.(?!well-known) { deny all; }
}
EOF
}

python_venv() {
  log "Création de l'environnement virtuel Python"
  as_app python3 -m venv "$APP_DIR/.venv"
  as_app "$APP_DIR/.venv/bin/pip" install -q --upgrade pip
  if [ -f requirements.txt ]; then
    log "Installation de requirements.txt"
    as_app "$APP_DIR/.venv/bin/pip" install -q -r requirements.txt
  fi
  as_app "$APP_DIR/.venv/bin/pip" install -q gunicorn
}

case "$FRAMEWORK" in
  # ------------------------------------------------------------------ Flask
  flask)
    python_venv
    MODULE=""
    for cand in wsgi:app app:app main:app application:app run:app server:app; do
      [ -f "${cand%%:*}.py" ] && { MODULE="$cand"; break; }
    done
    [ -n "$MODULE" ] || { echo "Aucun point d'entrée Flask trouvé (app.py, wsgi.py...)" >&2; exit 3; }
    log "Point d'entrée Gunicorn : $MODULE"
    write_service "$APP_DIR/.venv/bin/gunicorn -w 2 -b 127.0.0.1:$APP_PORT $MODULE" "$APP_DIR"
    nginx_proxy '$host'
    ;;

  # ----------------------------------------------------------------- Django
  django)
    python_venv
    MANAGE=$(find "$APP_DIR" -maxdepth 3 -name manage.py -not -path '*/.venv/*' | head -1)
    [ -n "$MANAGE" ] || { echo "manage.py introuvable" >&2; exit 3; }
    PROJ_DIR=$(dirname "$MANAGE")
    WSGI=$(find "$PROJ_DIR" -maxdepth 2 -name wsgi.py -not -path '*/.venv/*' | head -1)
    [ -n "$WSGI" ] || { echo "wsgi.py introuvable" >&2; exit 3; }
    MODULE="$(basename "$(dirname "$WSGI")").wsgi:application"
    log "Projet Django : $PROJ_DIR, module $MODULE"
    cd "$PROJ_DIR"
    as_app "$APP_DIR/.venv/bin/python" manage.py migrate --noinput || log "migrate a échoué (ignoré)"
    as_app env STATIC_ROOT="$APP_DIR/staticfiles" "$APP_DIR/.venv/bin/python" manage.py collectstatic --noinput >/dev/null 2>&1 || true
    write_service "$APP_DIR/.venv/bin/gunicorn -w 2 -b 127.0.0.1:$APP_PORT $MODULE" "$PROJ_DIR" \
      "DJANGO_ALLOWED_HOSTS=*" "ALLOWED_HOSTS=*"
    # Host 127.0.0.1 : accepté par Django même si ALLOWED_HOSTS est vide en mode DEBUG.
    nginx_proxy '127.0.0.1'
    ;;

  # ---------------------------------------------------------------- Node.js
  nodejs)
    [ -f package.json ] || { echo "package.json introuvable" >&2; exit 3; }
    log "Installation des dépendances npm"
    if [ -f package-lock.json ]; then as_app npm ci --no-audit --no-fund; else as_app npm install --no-audit --no-fund; fi
    if grep -q '"build"' package.json; then log "npm run build"; as_app npm run build || true; fi
    write_service "/usr/bin/npm start" "$APP_DIR" "PORT=$APP_PORT" "HOST=127.0.0.1" "NODE_ENV=production"
    nginx_proxy '$host'
    ;;

  # ---------------------------------------------------------------- Laravel
  laravel)
    [ -f artisan ] || { echo "artisan introuvable : ce n'est pas un projet Laravel" >&2; exit 3; }
    log "composer install"
    as_app env COMPOSER_HOME=/opt/paas/.composer composer install --no-dev --optimize-autoloader --no-interaction --quiet
    [ -f .env ] || as_app cp .env.example .env
    as_app sed -i 's/^DB_CONNECTION=.*/DB_CONNECTION=sqlite/' .env
    as_app touch database/database.sqlite
    as_app php artisan key:generate --force
    as_app php artisan migrate --force || log "migrate a échoué (ignoré)"
    chown -R www-data:www-data storage bootstrap/cache database
    chmod 755 /opt/paas
    systemctl enable --now "$(systemctl list-unit-files 'php*-fpm.service' --no-legend | awk '{print $1}' | head -1)" >/dev/null 2>&1 || true
    nginx_root "$APP_DIR/public" php
    ;;

  # ----------------------------------------------------------- Site statique
  static)
    ROOT="$APP_DIR"
    MODE=""
    if [ -f package.json ] && grep -q '"build"[[:space:]]*:' package.json; then
      # Projet à compiler (React, Vue, Vite, Angular...) : on sert le résultat du build.
      log "package.json avec script build détecté : compilation du site"
      if ! command -v node >/dev/null 2>&1; then
        log "Installation de Node.js 20 (dépôt NodeSource)"
        curl -fsSL https://deb.nodesource.com/setup_20.x | bash - >/dev/null
        apt-get install -y -qq nodejs >/dev/null
      fi
      log "Node.js $(node -v) – installation des dépendances npm"
      if [ -f package-lock.json ]; then as_app npm ci --no-audit --no-fund; else as_app npm install --no-audit --no-fund; fi
      log "npm run build"
      as_app npm run build
      for d in dist build out; do
        [ -f "$APP_DIR/$d/index.html" ] && { ROOT="$APP_DIR/$d"; break; }
      done
      [ "$ROOT" != "$APP_DIR" ] || { echo "[deploy] ERREUR : le build n'a produit aucun dossier dist/, build/ ou out/ contenant index.html." >&2; exit 3; }
      MODE="spa"
    else
      for d in public dist build docs site; do
        [ -f "$APP_DIR/$d/index.html" ] && { ROOT="$APP_DIR/$d"; break; }
      done
    fi
    [ -f "$ROOT/index.html" ] || { echo "[deploy] ERREUR : aucun index.html trouvé dans le dépôt." >&2; exit 3; }
    chmod 755 /opt/paas
    log "Racine du site : $ROOT"
    nginx_root "$ROOT" $MODE
    ;;
esac

ln -sf /etc/nginx/sites-available/paas /etc/nginx/sites-enabled/paas
rm -f /etc/nginx/sites-enabled/default
nginx -t
systemctl reload nginx

# ------------------------------------------------------------ Vérification
log "Vérification de l'application..."
for i in $(seq 1 30); do
  code=$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1/ || true)
  if [ "$code" != "000" ] && [ "$code" != "502" ] && [ "$code" != "503" ]; then
    log "Application en ligne (HTTP $code)"
    exit 0
  fi
  sleep 3
done
echo "L'application ne répond pas (dernier code HTTP : $code)" >&2
[ -f "/etc/systemd/system/$SERVICE.service" ] && journalctl -u "$SERVICE" --no-pager -n 30 >&2 || true
exit 4
