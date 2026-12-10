#!/usr/bin/env bash
# Python en un contenedor efímero SIN RED, con COPIA de la BD y SIN secretos.
#   tools/run_isolated.sh -m unittest discover -s tests/unit -p 'test_*.py' -v
# Código: el del repositorio que contiene este script (desarrollo si se lanza desde allí; REPO lo cambia).
# BD: copia de la de producción (DB_SRC la cambia; p. ej. una copia restaurada para la prueba de restauración).
set -euo pipefail
REPO="${REPO:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"; IMAGE="${IMAGE:-boti-sniper:v4.1}"
DB_SRC="${DB_SRC:-/opt/wallapop-sniper/data/sniper.db}"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/sniper-iso.XXXXXX")"; trap 'rm -rf "$WORK"' EXIT
mkdir -p "$WORK/kits" "$WORK/logs"
echo "[run_isolated] código: $REPO ($(git -C "$REPO" describe --tags --always --dirty 2>/dev/null || echo 'sin git')) · BD: $DB_SRC" >&2
if [ ! -f "$DB_SRC" ]; then
  echo "[run_isolated] AVISO: no existe $DB_SRC; los tests correrán sin copia de la BD" >&2
else
  python3 -I - "$DB_SRC" "$WORK/test.db" <<'PY'
import sqlite3, sys
s = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True, timeout=30); d = sqlite3.connect(sys.argv[2])
s.backup(d); d.close(); s.close()
PY
fi
docker run --rm --network none --user "$(id -u):$(id -g)" \
  -v "$REPO":/src:ro -v "$WORK":/work -w /src \
  -e DB_PATH=/work/test.db -e CONFIG_PATH=/src/config.json -e KITS_DIR=/work/kits -e LOG_DIR=/work/logs \
  -e HOME=/work -e TZ=Europe/Madrid -e PYTHONPATH=/src/app:/src -e PYTHONDONTWRITEBYTECODE=1 -e SNIPER_ISOLATED=1 \
  --entrypoint python "$IMAGE" "$@"
