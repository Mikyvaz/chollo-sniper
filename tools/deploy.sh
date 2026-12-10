#!/usr/bin/env bash
# Despliega una etiqueta en producción (S0.1 de la auditoría del 18/11). Se lanza en el servidor, desde cualquier sitio.
#
#   tools/deploy.sh <etiqueta>                # despliegue normal
#   tools/deploy.sh <etiqueta> --dry-run      # comprobaciones y tests; no toca producción
#   tools/deploy.sh <etiqueta> --skip-tests   # SOLO para volver a una etiqueta que ya estuvo desplegada
#
# Pasos:
#   1. Etiqueta válida.
#   2. Producción sin cambios sin commit.
#   3. Suite aislada sobre el código exacto de la etiqueta.
#   4. Copia de la BD con etiqueta y logs de Docker guardados.
#   5. Checkout de la etiqueta y, la primera vez, migración de la configuración en vivo a data/config.json.
#   6. docker compose up -d --build --force-recreate y espera a que todos los contenedores estén healthy.
#   7. Línea en data/deploys.log.
# La configuración en vivo (data/config.json) no se toca: al final se muestra su diferencia con la del repositorio,
# que se aplica aparte con tools/config_diff.py --apply.
set -euo pipefail

PROD="${PROD:-/opt/wallapop-sniper}"
HOST_EXPECTED="${HOST_EXPECTED:-miky-p6657es}"
HEALTH_TIMEOUT_S="${HEALTH_TIMEOUT_S:-240}"
SERVICES=(wallapop-sniper vinted-sniper relister-bot outcome-tracker)

say() { printf '[deploy] %b\n' "$*"; }
die() { printf '[deploy] ERROR: %b\n' "$*" >&2; exit 1; }

TAG="${1:-}"
[ $# -gt 0 ] && shift
DRY=0; SKIP_TESTS=0
for a in "$@"; do
  case "$a" in
    --dry-run) DRY=1 ;;
    --skip-tests) SKIP_TESTS=1 ;;
    *) die "opción desconocida: $a" ;;
  esac
done
[ -n "$TAG" ] || die "uso: tools/deploy.sh <etiqueta> [--dry-run | --skip-tests]"
[ "$(hostname)" = "$HOST_EXPECTED" ] || die "solo se despliega en $HOST_EXPECTED (esto es $(hostname))"
cd "$PROD"

exec 9>"$PROD/data/.deploy.lock"
flock -n 9 || die "ya hay un despliegue en curso"

# 1. Etiqueta
git rev-parse -q --verify "refs/tags/$TAG" >/dev/null || die "no existe la etiqueta $TAG (git tag -l)"
NEW_SHA="$(git rev-parse "$TAG^{commit}")"
PREV_SHA="$(git rev-parse HEAD)"
PREV_DESC="$(git describe --tags --exact-match HEAD 2>/dev/null || git rev-parse --short HEAD)"
say "producción: $PREV_DESC (${PREV_SHA:0:7}) → $TAG (${NEW_SHA:0:7})"

# 2. Sin cambios sin commit. El único admitido: config.json editado por el bot antes de migrarlo a data/
MIGRATE_CONFIG=0
[ -f data/config.json ] || MIGRATE_CONFIG=1
DIRTY="$(git status --porcelain --untracked-files=no)"
if [ -n "$DIRTY" ]; then
  if [ "$MIGRATE_CONFIG" = 1 ] && [ "$DIRTY" = " M config.json" ]; then
    say "config.json tiene cambios del bot sin commit: se conservan al migrarlo a data/config.json"
  else
    die "producción tiene cambios sin commit:\n$DIRTY"
  fi
fi

# 3. Tests sobre el código exacto de la etiqueta (worktree temporal)
WT="$(mktemp -d "${TMPDIR:-/tmp}/deploy.XXXXXX")"
cleanup() { git -C "$PROD" worktree remove --force "$WT/src" >/dev/null 2>&1 || true; rm -rf "$WT"; git -C "$PROD" worktree prune; }
trap cleanup EXIT
git worktree add --detach -q "$WT/src" "$TAG"
if [ "$SKIP_TESTS" = 1 ]; then
  say "AVISO: sin tests (--skip-tests). Úsalo solo para volver a una etiqueta que ya estuvo desplegada."
else
  say "tests aislados sobre $TAG…"
  if ! REPO="$WT/src" DB_SRC="$PROD/data/sniper.db" "$WT/src/tools/run_isolated.sh" \
       -m unittest discover -s tests/unit -p 'test_*.py' > "$WT/tests.log" 2>&1; then
    grep -E "^(FAIL|ERROR):|^Ran |^FAILED" "$WT/tests.log" >&2 || true
    die "tests en rojo: no se despliega"
  fi
  say "$(grep -E '^Ran [0-9]+ tests' "$WT/tests.log" || echo '¿?') · $(grep -E '^OK' "$WT/tests.log" || echo '¿?')"
fi
if [ "$DRY" = 1 ]; then
  say "dry-run: todo correcto; producción no se ha tocado"
  exit 0
fi

# 4. Copia de la BD y de la configuración en vivo, y logs de Docker de los contenedores que se van a recrear
BACKUP_PY="$PROD/tools/backup_db.py"
[ -f "$BACKUP_PY" ] || BACKUP_PY="$WT/src/tools/backup_db.py"
[ -f "$BACKUP_PY" ] || die "no hay tools/backup_db.py ni en producción ni en $TAG"
LIVE_CFG="$PROD/data/config.json"
[ -f "$LIVE_CFG" ] || LIVE_CFG="$PROD/config.json"
python3 -I "$BACKUP_PY" --db "$PROD/data/sniper.db" --dest "$PROD/data/backups" --config "$LIVE_CFG" --label "pre-$TAG" \
  || die "la copia de la BD falló: no se despliega"

STAMP="$(date +%Y%m%dT%H%M%S)"
LOGDIR="$PROD/data/logs/docker"
mkdir -p "$LOGDIR"
for s in "${SERVICES[@]}"; do
  if docker inspect "$s" >/dev/null 2>&1; then
    docker logs "$s" 2>&1 | gzip -6 > "$LOGDIR/${s}_${STAMP}.log.gz" || say "AVISO: no se pudieron guardar los logs de $s"
  fi
  # Se conservan los 10 últimos por servicio (sin archivos, ls falla: no debe cortar el despliegue)
  { ls -1t "$LOGDIR/${s}_"*.log.gz 2>/dev/null || true; } | tail -n +11 | xargs -r rm -f
done
say "logs de Docker guardados en data/logs/docker/*_${STAMP}.log.gz"

# 5. Checkout y, la primera vez, migración de la configuración en vivo
if [ "$MIGRATE_CONFIG" = 1 ]; then
  cp -p config.json data/config.json.tmp
  mv data/config.json.tmp data/config.json
  cmp -s config.json data/config.json || die "la copia de config.json a data/ no coincide"
  say "configuración en vivo migrada a data/config.json (sha256 $(sha256sum data/config.json | cut -c1-12))"
  if [ "$DIRTY" = " M config.json" ]; then
    git checkout -- config.json
  fi
fi
mkdir -p data/config_history
git checkout -q --detach "$TAG"
[ -z "$(git status --porcelain --untracked-files=no)" ] || die "tras el checkout, producción no está limpia"

# 6. Recrear y esperar a healthy
say "docker compose up -d --build --force-recreate --remove-orphans…"
# --remove-orphans retira los servicios que ya no están en docker-compose.yml (p. ej. multi-sniper, retirado en 2026-12)
docker compose up -d --build --force-recreate --remove-orphans
HEALTH="ok"
deadline=$(( $(date +%s) + HEALTH_TIMEOUT_S ))
while :; do
  pending=()
  for s in "${SERVICES[@]}"; do
    st="$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$s" 2>/dev/null || echo ausente)"
    [ "$st" = "healthy" ] || pending+=("$s=$st")
  done
  [ ${#pending[@]} -eq 0 ] && break
  if [ "$(date +%s)" -ge "$deadline" ]; then
    HEALTH="FALLO(${pending[*]})"
    break
  fi
  sleep 5
done

# 7. Registro y resumen
printf '%s tag=%s sha=%s prev=%s(%s) health=%s user=%s\n' "$(date -Is)" "$TAG" "$NEW_SHA" "$PREV_DESC" "$PREV_SHA" \
  "$HEALTH" "$(id -un)" >> data/deploys.log
docker compose ps --format 'table {{.Name}}\t{{.Status}}'
say "configuración en vivo frente al config.json de $TAG:"
python3 -I tools/config_diff.py --repo "$PROD/config.json" --live "$PROD/data/config.json" || true
say "para volver atrás: tools/deploy.sh $PREV_DESC --skip-tests"
[ "$HEALTH" = "ok" ] || die "desplegado $TAG pero no todos los contenedores están healthy: $HEALTH"
say "desplegado $TAG · git describe: $(git describe --tags)"
