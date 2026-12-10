#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Informe de coste de IA (F0.3). Solo lectura de la BD.

  python3 tools/cost_report.py [--days 7] [--json]
  python3 tools/cost_report.py --usd-per-eur 1.08          # conciliación con los extractos guardados
  python3 tools/cost_report.py --add-statement --provider gemini --scope account_all_keys \
      --start 2026-09-12 --end 2026-12-10 --currency EUR --gross 11.86 --credits 11.86 --net 0 \
      --source "captura consola Gemini 10/12"

Secciones: presupuesto (día y mes de Madrid, mismas funciones que el cortafuegos), ventana reciente
(ai_cost_log), histórico conservado (ai_cost_daily + filas aún sin agregar, sin duplicidades) y conciliación.
Los importes registrados no se modifican: el recálculo con tarifas verificadas se muestra aparte.
Los topes salen del entorno (AI_DAILY_BUDGET_USD, AI_MONTHLY_BUDGET_USD): ejecútalo dentro del contenedor
(`docker exec wallapop-sniper python tools/cost_report.py`) para ver los del servicio.
"""
import argparse
import json
import os
import sqlite3
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

_HERE = os.path.dirname(os.path.abspath(__file__))
for _p in (os.path.join(_HERE, "..", "app"), os.path.join(_HERE, "..")):
    if os.path.exists(os.path.join(_p, "ai_accounting.py")) and _p not in sys.path:
        sys.path.insert(0, os.path.abspath(_p))

import ai_accounting as acct  # noqa: E402


def get_db_path():
    for p in (os.getenv("DB_PATH", ""), "/app/data/sniper.db", "./data/sniper.db",
              os.path.join(_HERE, "..", "data", "sniper.db")):
        if p and os.path.exists(p):
            return os.path.abspath(p)
    return "./data/sniper.db"


def default_billing_path(db_path):
    return os.path.join(os.path.dirname(os.path.abspath(db_path)), "ai_billing.json")


def open_readonly(db_path):
    return sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=30)


def build(db_path, days=7, billing_path=None, usd_per_eur=None, now_local=None):
    conn = open_readonly(db_path)
    try:
        daily_limit, monthly_limit = acct.budget_limits_from_env()
        local_now = now_local or datetime.now(ZoneInfo("Europe/Madrid"))
        budget = acct.readonly_budget_snapshot(conn, local_now, daily_limit, monthly_limit)
        missing = [k for k in ("AI_DAILY_BUDGET_USD", "AI_MONTHLY_BUDGET_USD") if k not in os.environ]
        if missing:
            budget["limits_note"] = (f"Topes por defecto ({', '.join(missing)} sin definir en este entorno): "
                                     "ejecútalo en el contenedor para ver los del servicio")
        statements = acct.load_statements(billing_path) if billing_path else []
        return acct.build_cost_report(conn, days=days, budget=budget, statements=statements,
                                      usd_per_eur=usd_per_eur)
    finally:
        conn.close()


def jsonable(obj):
    """Claves de agrupación (tuplas) a texto para --json."""
    if isinstance(obj, dict):
        return {("|".join(map(str, k)) if isinstance(k, tuple) else k): jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [jsonable(v) for v in obj]
    return obj


def main(argv=None):
    ap = argparse.ArgumentParser(description="Informe de coste de IA (solo lectura)")
    ap.add_argument("--days", type=int, default=7, help="Ventana reciente en días (por defecto 7)")
    ap.add_argument("--db", default=None, help="Ruta de la BD (por defecto DB_PATH o data/sniper.db)")
    ap.add_argument("--billing", default=None, help="Extractos del proveedor (por defecto data/ai_billing.json)")
    ap.add_argument("--usd-per-eur", type=float, default=None, help="Tipo de cambio explícito para conciliar")
    ap.add_argument("--json", action="store_true", help="Salida JSON")
    ap.add_argument("--add-statement", action="store_true", help="Guarda un extracto del proveedor y sale")
    for name in ("provider", "scope", "start", "end", "currency", "gross", "credits", "net", "source"):
        ap.add_argument(f"--{name}")
    args = ap.parse_args(argv)
    db_path = args.db or get_db_path()
    billing = args.billing or default_billing_path(db_path)

    if args.add_statement:
        s = acct.add_statement(billing, {
            "provider": args.provider or "gemini", "scope": args.scope, "period_start": args.start,
            "period_end": args.end, "currency": (args.currency or "EUR").upper(), "gross": args.gross,
            "credits": args.credits, "net": args.net, "source": args.source or ""})
        print(f"Extracto guardado en {billing}: {json.dumps(s, ensure_ascii=False)}")
        return 0

    if not os.path.exists(db_path):
        print(f"[ERROR] No se encuentra la base de datos en: {db_path}")
        return 1
    rep = build(db_path, days=args.days, billing_path=billing, usd_per_eur=args.usd_per_eur)
    if args.json:
        print(json.dumps(jsonable(rep), ensure_ascii=False, indent=2, default=str))
    else:
        print(f"Informe de coste de IA · BD {os.path.basename(db_path)} · {rep['generated_at']}\n")
        print(acct.render_cost_report(rep, max_rows=12))
    return 0


if __name__ == "__main__":
    sys.exit(main())
