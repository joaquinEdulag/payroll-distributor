#!/usr/bin/env bash
# Run on Debian from an existing Git clone. Never reset, delete volumes or overwrite local secrets.
set -Eeuo pipefail
umask 077
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"

main() {
  local branch="${1:-${DEPLOY_BRANCH:-main}}" current target commit container backup temp
  [[ $# -le 1 ]] || { echo 'Uso: bash deploy.sh [rama]' >&2; exit 2; }
  git check-ref-format --branch "$branch" >/dev/null
  git rev-parse --is-inside-work-tree >/dev/null 2>&1 || { echo 'Se requiere un clon Git. Consulta DEPLOY.md.' >&2; exit 1; }
  current=$(git symbolic-ref --short HEAD) || { echo 'HEAD separado: cambia a la rama de despliegue.' >&2; exit 1; }
  [[ "$current" == "$branch" ]] || { echo "Rama actual: $current; esperada: $branch. No se cambiara automaticamente." >&2; exit 1; }
  exec 9>"$(git rev-parse --git-path payroll-deploy.lock)"
  flock -n 9 || { echo 'Ya hay un despliegue en curso.' >&2; exit 1; }
  [[ -z "$(git status --porcelain --untracked-files=normal)" ]] || { echo 'El repositorio tiene cambios locales o archivos sin seguimiento. Revisa git status; no se borrara nada.' >&2; exit 1; }
  [[ -f .env ]] || { echo 'Falta .env local; configura primero el servicio.' >&2; exit 1; }
  docker compose version >/dev/null
  echo '==> Actualizando informacion desde GitHub (origin)'
  git fetch origin "$branch"
  target=$(git rev-parse FETCH_HEAD)
  git merge-base --is-ancestor HEAD "$target" || { echo 'La rama local diverge o tiene commits no publicados. No se hara reset.' >&2; exit 1; }
  (umask 022; git merge --ff-only "$target")
  commit=$(git rev-parse HEAD)
  [[ "$commit" == "$target" ]] || { echo 'HEAD no coincide con la revision remota.' >&2; exit 1; }
  echo "==> Revision: $commit"
  echo '==> Validando Docker Compose'
  docker compose config --quiet
  # Keep the original Compose project/volume. Detect accidental use of a different project.
  local expected_name
  expected_name=$(docker compose config --format json | python3 -c 'import json,sys; print(json.load(sys.stdin)["name"])')
  if [[ "$expected_name" != payroll-distributor && "${ALLOW_CUSTOM_COMPOSE_PROJECT:-0}" != 1 ]]; then
    echo "Proyecto Compose '$expected_name' distinto de payroll-distributor. Revisa el volumen; no se iniciara otro proyecto." >&2; exit 1
  fi
  echo '==> Construyendo imagen antes de recrear el servicio'
  docker compose build --pull --build-arg "VCS_REF=$commit" payroll
  container=$(docker compose ps -q payroll)
  if [[ -n "$container" ]] && [[ "$(docker inspect -f '{{.State.Running}}' "$container")" == true ]]; then
    # Refuse to intentionally interrupt a known active upload/sync.
    docker compose exec -T payroll python -c 'import os,sqlite3,sys; from pathlib import Path; p=Path(os.environ.get("DATA_DIR","/data"))/"jobs.sqlite3"; c=sqlite3.connect(f"file:{p}?mode=ro",uri=True); n=c.execute("SELECT count(*) FROM jobs WHERE status IN (\"queued\",\"running\")").fetchone()[0]; print(f"Trabajos pendientes: {n}"); sys.exit(bool(n))' || { echo 'Espera a que terminen los trabajos o revisa la base de datos. No se recreo el servicio.' >&2; exit 1; }
    echo '==> Respaldo SQLite en caliente (no incluye ZIP de la cola)'
    mkdir -p .deploy-backups
    chmod 700 .deploy-backups
    backup=".deploy-backups/sqlite-$(date -u +%Y%m%dT%H%M%SZ)-${commit:0:12}.tar.gz"
    temp=$(mktemp .deploy-backups/.partial.XXXXXX)
    if docker compose exec -T payroll python - < scripts/backup_sqlite.py > "$temp" && tar -tzf "$temp" >/dev/null; then
      mv -- "$temp" "$backup"
      echo "Respaldo: $backup"
    else
      rm -f -- "$temp"; echo 'Fallo el respaldo. El servicio no se recreo.' >&2; exit 1
    fi
  else
    echo 'AVISO: no hay contenedor en ejecucion para respaldo en caliente. Si existe un volumen previo, respalda antes de continuar.'
    if docker volume inspect "${expected_name}_payroll_data" >/dev/null 2>&1 && [[ "${ALLOW_OFFLINE_VOLUME:-0}" != 1 ]]; then
      echo 'Volumen previo detectado. Arranca el servicio anterior para respaldar o realiza respaldo offline y usa ALLOW_OFFLINE_VOLUME=1.' >&2; exit 1
    fi
  fi
  echo '==> Desplegando y esperando healthcheck'
  # Requires Docker Compose v2 with --wait (documented prerequisite).
  if ! docker compose up -d --no-build --wait --wait-timeout 180 payroll; then
    docker compose ps
    echo 'Despliegue no saludable. Revisa docker compose logs --tail=100 payroll. No se eliminan volumenes ni se revierte la base de datos.' >&2
    exit 1
  fi
  docker compose ps
  echo "==> Despliegue saludable: $commit"
}
main "$@"
