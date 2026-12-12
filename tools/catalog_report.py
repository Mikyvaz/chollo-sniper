#!/usr/bin/env python3
"""6B.3 · Informe del catálogo CeX y propuesta de ampliación (solo lectura; usar en el contenedor aislado).

    tools/run_isolated.sh tools/catalog_report.py [--json]

Audita el espejo, rehace la valoración de las alertas guardadas (como `replay_bundles.py deals`), llena una cola
EN MEMORIA con lo que falta y cuantifica cuántas consultas extra harían falta. Sin red: lo que CeX tenga o no para
cada producto de la cola es una HIPÓTESIS hasta que se consulte (con aprobación del propietario).
"""
import json
import math
import os
import sqlite3
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import catalog_intel as ci  # noqa: E402
import core_engine as ce  # noqa: E402
import replay_bundles as rb  # noqa: E402


def proposal(conn_q, active, countable_items, pol):
    rows = conn_q.execute("SELECT key, kind, platform, status, occurrences, priority, radars_json, query "
                          "FROM catalog_queue").fetchall()
    pend = [r for r in rows if r[3] == "pending"]
    paused = [r for r in rows if r[3] == "paused"]
    eligible = [r for r in pend if r[5] >= pol["min_priority"] and r[7]]
    masters = {ci._pc._canon(q) for q in ce.CEX_MASTER_QUERIES}
    queries = sorted({ci._pc._canon(r[7]) for r in eligible} - masters)
    review = [r for r in rows if r[3] == "review"]
    per_day = min(int(pol["max_queries_per_day"]), 2 * int(pol["max_queries_per_run"]))
    by_plat = {}
    for r in pend:
        e = by_plat.setdefault(r[2] or "?", {"products": 0, "occurrences": 0, "eligible": 0})
        e["products"] += 1
        e["occurrences"] += r[4]
        e["eligible"] += r[5] >= pol["min_priority"]
    occ_eligible = sum(r[4] for r in eligible)
    return {
        "hipotesis": "cada consulta encuentra la ficha (cota superior); sin red no se puede verificar",
        "products_pending_active": len(pend), "products_paused": len(paused), "products_review": len(review),
        "review_occurrences": sum(r[4] for r in review),
        "paused_occurrences": sum(r[4] for r in paused),
        "eligible_min_priority": len(eligible), "distinct_queries_needed": len(queries),
        "quota_queries_per_day": per_day,
        "days_to_cover_eligible": math.ceil(len(queries) / per_day) if per_day else None,
        "extra_queries_vs_master": f"+{per_day} sobre {2 * len(ce.CEX_MASTER_QUERIES)} al día "
                                   f"(+{round(100.0 * per_day / (2 * len(ce.CEX_MASTER_QUERIES)))} %)",
        "steady_refresh_queries_per_day": round(len(queries) / float(pol["refresh_after_days"]), 2),
        "items_recoverable_upper_bound": occ_eligible,
        "countable_items_in_replay": countable_items,
        "coverage_gain_upper_bound_pct": round(100.0 * occ_eligible / countable_items, 1) if countable_items else None,
        "by_platform_pending": dict(sorted(by_plat.items(), key=lambda kv: -kv[1]["occurrences"])),
    }


def main(argv):
    conn = rb._db()
    targets = rb._targets()
    active = {tid for tid, t in targets.items() if t.get("enabled")}
    audit = ci.audit_mirror(conn)
    evals = []
    rep = rb.replay_deals(conn, targets, evals_out=evals)
    mem = sqlite3.connect(":memory:")
    entries = ci.collect_missing(evals)
    new, _ = ci.enqueue(mem, entries, active)
    pol = ci.expansion_policy({"cex_catalog_expansion": {"enabled": True}})   # simulación: nada sale a la red
    plan = ci.plan_expansion(mem, {"cex_catalog_expansion": {"enabled": True}}, exclude=ce.CEX_MASTER_QUERIES)
    out = {
        "audit": audit,
        "replay_counts": {k: rep["counts"].get(k) for k in ("deals", "candidates", "items_countable", "items_valued",
                                                           "items_unknown")},
        "queue": ci.queue_summary(mem), "queue_new": new,
        "first_run_plan_simulated": plan,
        "proposal": proposal(mem, active, rep["counts"].get("items_countable") or 0, pol),
        "policy_defaults": ci.EXPANSION_DEFAULTS,
    }
    if "--json" in argv:
        print(json.dumps(out, ensure_ascii=False, indent=1, default=str))
    else:
        a = out["audit"]
        print(f"Espejo: {a['rows']} fichas · {a['by_status']} · motivos {a['by_issue']} · "
              f"sin refrescar en la última completa {a['not_refreshed_by_last_full_sync']}")
        for cat, e in list(a["categories"].items())[:30]:
            print(f"  {cat[:30]:30} n={e['n']:3} ok={e.get('ok', 0):3} nb={e.get('not_buying', 0):2} "
                  f"q={e.get('quarantine', 0):2} ef/venta={e['cash_over_sell_median']} vale/ef={e['voucher_over_cash_median']}"
                  f"{' UNIFORME' if e['uniform_ratio'] else ''}")
        print("Cola:", json.dumps(out["queue"]["by_status"], ensure_ascii=False))
        for t in out["queue"]["top"][:20]:
            print(f"  {t['priority']:5.1f} {t['status']:8} {t['occurrences']:3}x {t['lots']:3} lotes  {t['query']!r}"
                  f"  [{t['reason']}] {','.join(t['radars'])}")
        print("Plan simulado (1.ª completa):", plan)
        print("Propuesta:", json.dumps(out["proposal"], ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main(sys.argv[1:])
