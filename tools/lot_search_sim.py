#!/usr/bin/env python3
"""6C (preparación) · Simulador de la búsqueda de lotes con datos locales (solo lectura; contenedor aislado).

    tools/run_isolated.sh tools/lot_search_sim.py [--p2p] [--json]

Responde, sin red ni IA: cuántos anuncios de lote ya vimos (por familia y plataforma), cuántos serían evaluables,
qué filtros individuales los paran, qué señales tienen, qué familias necesitarían búsquedas propias y cuánto
costaría la IA con supuestos DECLARADOS (costes medios medidos en ai_cost_log). Lo que nunca se capturó (anuncios
por encima del tope de búsqueda) no se puede contar: se dice, no se estima.
"""
import collections
import json
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import bundle_engine as be  # noqa: E402
import core_engine as ce  # noqa: E402
import lot_search as ls  # noqa: E402
import replay_bundles as rb  # noqa: E402
from antiban import _extract_queries_for_platform  # noqa: E402


def _mean_cost(conn, call_type, model):
    r = conn.execute("SELECT COUNT(*), AVG(usd) FROM ai_cost_log WHERE call_type=? AND model=? AND usd > 0",
                     (call_type, model)).fetchone()
    return (round(r[1], 6) if r and r[1] else None), (r[0] if r else 0)


def _prescreen_pass_rate(conn):
    r = conn.execute("SELECT SUM(decision='proceed'), COUNT(*) FROM prescreen_decisions").fetchone()
    return round(r[0] / r[1], 3) if r and r[1] else None


def simulate(conn, targets, cfg):
    pol = ls.policy(cfg)
    caps = ls.lot_caps(pol, [t for t in targets.values()])
    radar_q = [q for t in targets.values() if t.get("enabled") for p in ("wallapop", "vinted")
               for q in (_extract_queries_for_platform(t, p) or [])]
    span = conn.execute("SELECT MIN(seen_at), MAX(seen_at) FROM market_seen_items "
                        "WHERE platform IN ('WALLAPOP','VINTED')").fetchone()
    days = max(1.0, (rb_epoch(span[1]) - rb_epoch(span[0])) / 86400.0)
    fam = collections.Counter()
    fam_plat = collections.Counter()
    price_win = collections.Counter()
    t0 = time.perf_counter()
    lots = {}
    for plat, item_id, title, price in conn.execute(
            "SELECT platform, item_id, title, price FROM market_seen_items WHERE platform IN ('WALLAPOP','VINTED')"):
        f = ls.lot_family(title)
        if not f:
            continue
        fam[f] += 1
        plats = be.platforms_in(title)
        p0 = plats[0] if plats else None
        fam_plat[(f, p0 or "-")] += 1
        ind = caps["individual"].get(p0)
        if price is not None and ind:
            price_win[(f, "cerca_del_tope_individual" if float(price) >= 0.8 * ind else "bajo_el_tope")] += 1
        lots[(plat, str(item_id))] = (f, price)
    classify_s = round(time.perf_counter() - t0, 1)
    # filtros que pararon esos lotes (solo los que llegó a evaluar un radar: 2 días de radar_evaluations)
    blocked, stages = collections.Counter(), collections.Counter()
    ev_span = conn.execute("SELECT MIN(created_at), MAX(created_at) FROM radar_evaluations").fetchone()
    ev_days = max(1.0, (float(ev_span[1]) - float(ev_span[0])) / 86400.0) if ev_span[0] else 1.0
    evaluated = 0
    for plat, item_id, stage, code in conn.execute(
            "SELECT platform, item_id, stage, reason_code FROM radar_evaluations"):
        k = (plat, str(item_id))
        if k not in lots:
            continue
        evaluated += 1
        stages[stage or "-"] += 1
        if stage in rb.INDIVIDUAL_FILTER_STAGES:
            blocked[f"{lots[k][0]}:{stage}:{code or '-'}"] += 1
    pre_cost, pre_n = _mean_cost(conn, "prescreen", "gemini-3.5-flash-lite")
    vis_cost, vis_n = _mean_cost(conn, "vision", "gemini-3.5-flash-lite")
    pro_cost, pro_n = _mean_cost(conn, "vision", "gemini-3.5-flash")
    pass_rate = _prescreen_pass_rate(conn)
    per_day = sum(fam.values()) / days
    share_150 = sum(1 for f, p in lots.values() if p and float(p) >= 150) / max(1, len(lots))
    cost_day = None
    if pre_cost and vis_cost and pass_rate is not None:
        cost_day = round(per_day * (pre_cost + pass_rate * ((1 - share_150) * vis_cost + share_150 *
                                                             (pro_cost or vis_cost))), 4)
    return {
        "policy": {"enabled": pol["enabled"], "alerts_enabled": pol["alerts_enabled"],
                   "queries_per_cycle": pol["queries_per_cycle"]},
        "caps": caps,
        "query_plan": ls.query_plan(pol, targets.values(), radar_q),
        "window_days_market_seen": round(days, 1), "window_days_radar_evaluations": round(ev_days, 2),
        "lots_seen": sum(fam.values()), "lots_per_day": round(per_day, 1), "by_family": dict(fam.most_common()),
        "by_family_platform": {f"{f}|{p}": n for (f, p), n in fam_plat.most_common(40)},
        "price_vs_individual_cap": {f"{f}|{w}": n for (f, w), n in sorted(price_win.items())},
        "evaluated_by_a_radar": evaluated, "stages": dict(stages.most_common()),
        "blocked_by_individual_filters": dict(blocked.most_common(20)),
        "never_observed": "anuncios por encima del tope de búsqueda de cada radar: no se capturan, no se pueden contar",
        "ai_cost_assumptions": {
            "hipotesis": "cada lote visto pasaría por prescreen; los que pasan, por visión (flash si precio >= 150 €)",
            "prescreen_usd_mean": pre_cost, "prescreen_samples": pre_n, "prescreen_pass_rate": pass_rate,
            "vision_lite_usd_mean": vis_cost, "vision_lite_samples": vis_n,
            "vision_flash_usd_mean": pro_cost, "vision_flash_samples": pro_n,
            "share_lots_price_ge_150": round(share_150, 3),
            "usd_per_day_if_all_seen_lots_were_evaluated": cost_day,
        },
        "classify_seconds": classify_s,
    }


def rb_epoch(s):
    return time.mktime(time.strptime(str(s)[:19], "%Y-%m-%d %H:%M:%S"))


def opportunities(conn, targets, cfg, use_p2p):
    pol = ls.policy(cfg)
    p2p = None
    if use_p2p:
        import p2p_value as pv
        p2p = pv.P2PIndex(pv.observations_from_db(conn), caps=pv.platform_caps(targets.values()))
    evals = []
    rb.replay_deals(conn, targets, evals_out=evals, p2p_index=p2p)
    views = collections.Counter()
    sample = []
    for ev in evals:
        rec = ls.opportunity_record(ev, reason="replay_alertas_guardadas")
        t = targets.get(ev["listing"].get("radar_id"))
        view = ls.commercial_view(rec, ce.resolve_min_profit(t, cfg), pol)
        views[view["action"]] += 1
        if view["action"] != "none" and len(sample) < 8:
            sample.append({"record": {k: rec[k] for k in ("listing", "best_strategy", "profit_conservative",
                                                         "profit_expected", "roi_conservative", "capital_recoverable",
                                                         "max_purchase_price", "risks")},
                           "items": [{k: i[k] for k in ("product", "status")} | {
                               "cex_cash": (i["cex"] or {}).get("cash"), "p2p": (i["p2p"] or {}).get("mid"),
                               "p2p_kind": (i["p2p"] or {}).get("kind")} for i in rec["items"]],
                           "view": view})
    return {"evaluated": len(evals), "commercial_view": dict(views), "alerts_sent": 0, "sample": sample}


def main(argv):
    conn = rb._db()
    targets = rb._targets()
    cfg = ce.load_config()
    out = {"simulation": simulate(conn, targets, cfg),
           "opportunities": opportunities(conn, targets, cfg, "--p2p" in argv),
           "network_requests": 0, "ai_calls": 0}
    print(json.dumps(out, ensure_ascii=False, indent=None if "--json" in argv else 1, default=str))


if __name__ == "__main__":
    main(sys.argv[1:])
