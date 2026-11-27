#!/usr/bin/env bash
# Copies a MeshPulse release to any configured server and recreates its containers.
# The local .env seeds a new server once; existing remote secrets and data are preserved.
set -Eeuo pipefail

project_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

# Reads only a deployment value from the local deploy.env without evaluating its content.
read_deploy_value() {
  local key="$1"
  local env_file="${project_dir}/deploy.env"
  [ -f "$env_file" ] || return 0
  sed -n "s/^${key}=//p" "$env_file" | tail -n 1
}

# Local deployment settings may live in deploy.env; the file is never synchronized.
DEPLOY_HOST="${DEPLOY_HOST:-$(read_deploy_value DEPLOY_HOST)}"
DEPLOY_DIR="${DEPLOY_DIR:-$(read_deploy_value DEPLOY_DIR)}"

deploy_host="${DEPLOY_HOST:?Set DEPLOY_HOST, for example user@example.net}"
deploy_dir="${DEPLOY_DIR:?Define DEPLOY_DIR, por ejemplo /srv/meshpulse}"

for command in rsync ssh; do
  command -v "$command" >/dev/null || { echo "Falta el comando: $command" >&2; exit 1; }
done

echo "Preparando el directorio remoto en ${deploy_host}…"
ssh "$deploy_host" "mkdir -p '${deploy_dir}/data/mosquitto' '${deploy_dir}/data/app'"

echo "Subiendo la nueva versión…"
rsync -az --delete \
  --exclude '.env' \
  --exclude 'data/' \
  --exclude 'deploy.env' \
  --exclude '.git/' \
  --exclude '__pycache__/' \
  --exclude '.pytest_cache/' \
  "$project_dir/" "${deploy_host}:${deploy_dir}/"

if ! ssh "$deploy_host" "test -f '${deploy_dir}/.env'"; then
  if [ -f "${project_dir}/.env" ]; then
    echo "Instalando el .env local por primera vez…"
    rsync -az "${project_dir}/.env" "${deploy_host}:${deploy_dir}/.env"
    ssh "$deploy_host" "chmod 600 '${deploy_dir}/.env'"
  else
    ssh "$deploy_host" "cp '${deploy_dir}/.env.example' '${deploy_dir}/.env' && chmod 600 '${deploy_dir}/.env'"
    echo "Se ha creado ${deploy_dir}/.env desde el ejemplo. Configúralo y vuelve a ejecutar el script." >&2
    exit 1
  fi
fi

if ssh "$deploy_host" "grep -Eq '^(ADMIN_PASSWORD=CAMBIA-|SECRET_KEY=CAMBIA-)' '${deploy_dir}/.env'"; then
  echo "El .env remoto todavía contiene credenciales de ejemplo. Cámbialas antes de desplegar." >&2
  exit 1
fi

echo "Validando y arrancando MeshPulse…"
ssh "$deploy_host" "cd '${deploy_dir}' && docker compose config --quiet && docker compose up -d --build --remove-orphans && docker compose ps"

echo "Despliegue terminado. Abre el dominio definido en WEB_DOMAIN."
