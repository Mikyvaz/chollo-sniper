#!/usr/bin/env python3
"""Salud funcional de los cuatro servicios (4A.2), solo lectura (`mode=ro`): estado de cada servicio (detenido, en
pausa, sin lecturas, correcto sin nuevos, correcto), bandeja de avisos (pendientes, inciertos, fallidos, caducados),
espejo CeX (antigüedad, último resultado, fallos seguidos) y evaluaciones aplazadas (recuperadas y caducadas).

    docker exec wallapop-sniper python tools/health_report.py [--json]
    tools/run_isolated.sh tools/health_report.py           # sobre la copia de la BD de producción

No hace peticiones ni reinicia nada. Código de salida 0 siempre (es un informe, no un control de Docker).
"""
import argparse
import json
import os
import sqlite3
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
for _p in (os.path.join(_HERE, "..", "app"), os.path.join(_HERE, "..")):
    if os.path.exists(os.path.join(_p, "service_health.py")) and _p not in sys.path:
        sys.path.insert(0, os.path.abspath(_p))

import core_engine  # noqa: E402
import service_health  # noqa: E402


def get_db_path():
    for p in (os.getenv("DB_PATH", ""), "/app/data/sniper.db", "./data/sniper.db",
              os.path.join(_HERE, "..", "data", "sniper.db")):
        if p and os.path.exists(p):
            return os.path.abspath(p)
    return "./data/sniper.db"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", default=None)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    conn = sqlite3.connect(f"file:{args.db or get_db_path()}?mode=ro", uri=True, timeout=10)
    try:
        rep = core_engine.health_report(conn)
    finally:
        conn.close()
    print(json.dumps(rep, ensure_ascii=False, indent=2, default=str) if args.json else service_health.render(rep))
    return 0


if __name__ == "__main__":
    sys.exit(main())
