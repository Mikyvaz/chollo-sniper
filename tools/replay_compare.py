#!/usr/bin/env python3
"""6B.7 · Métricas del replay de alertas, iguales para el motor 6A y el 6B (solo lectura; contenedor aislado).

    DB_SRC=<instantánea> REPO=<código> tools/run_isolated.sh tools/replay_compare.py [--p2p] > metricas.json

Mismo bucle que `replay_bundles.py deals` con las funciones públicas que tienen ambos motores, y métricas por artículo:
identificados, valorados, motivo de «sin valor», cobertura por plataforma (radares activos y en pausa por separado),
rentabilidad calculable, incertidumbre, estrategias, oportunidades conservadoras y rendimiento. Guarda, por lote y
artículo, la ficha CeX elegida para comparar después qué emparejamientos cambian. Sin red ni IA.
"""
import collections
import json
import os
import resource
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import bundle_engine as be  # noqa: E402
import core_engine as ce  # noqa: E402
import replay_bundles as rb  # noqa: E402


def _reason(item, val):
    if val["status"] in ("valued", "partial"):
        return None
    if val["status"] == "not_countable":
        return "no_contable"
    unc = " ".join(item.get("uncertainty") or [])
    if item.get("identification") == "unknown" or "solo_franquicia" in unc or "titulo_exacto_pendiente" in unc:
        return "sin_identificar"
    rej = [r.get("reason", "") for r in val.get("rejected") or []]
    if any(r.startswith("cotizacion_anomala") for r in rej):
        return "ficha_en_cuarentena"
    if "variante_incompatible" in rej:
        return "variante_sin_ficha"
    if any(r.startswith(("categoria_incompatible", "plataforma_incompatible")) for r in rej):
        return "ficha_incompatible_descartada"
    return "sin_ficha"


def run(conn, targets, cfg, p2p=None):
    deals = conn.execute("SELECT * FROM deals WHERE platform IN ('WALLAPOP', 'VINTED') ORDER BY created_at").fetchall()
    c = collections.Counter()
    by_plat = collections.defaultdict(collections.Counter)
    reasons = collections.defaultdict(collections.Counter)
    best = collections.Counter()
    spreads, shares = [], []
    matches, opps, lat = {}, [], []
    for d in deals:
        d = dict(d)
        t = targets.get(d.get("radar_id") or "")
        if not t:
            continue
        group = "active" if t.get("enabled") else "paused"
        vis = rb._vision_row(conn, d["platform"], d["item_id"])
        queries = rb._jl((vis or {}).get("bundled_queries_json"))
        t0 = time.perf_counter()
        s = be.detect_bundle(d["title"] or "", d.get("description") or "", t, visual_queries=queries)
        if not s.is_candidate:
            continue
        ref = f"{d['platform']}:{d['item_id']}"
        inv_t = be.inventory_from_text(ref, d["title"] or "", d.get("description") or "", t)
        main_plat = be.RADAR_EXTRAS_PLATFORM.get(t["id"])
        inv_v = be.inventory_from_vision_queries(ref, queries, main_platform=main_plat) if queries else None
        inv = be.merge_inventories(inv_t, inv_v)
        if vis and vis.get("includes_box") is not None:
            for it in inv.items:
                if it.category == "console" and it.packaging.get("box") is None:
                    it.packaging["box"] = bool(vis["includes_box"])
        quotes = (lambda it: be.cex_quotes_from_db(conn, it) + p2p.quotes(it)) if p2p else \
            (lambda it: be.cex_quotes_from_db(conn, it))
        ev = be.evaluate({"platform": d["platform"], "item_id": d["item_id"], "radar_id": t["id"],
                          "price": d["price"], "landed_cost": d.get("landed_cost") or d["price"]}, inv, quotes)
        lat.append((time.perf_counter() - t0) * 1000)
        c[f"{group}:lots"] += 1
        items = {i["uid"]: i for i in ev["inventory"]["items"]}
        n_countable = n_valued = 0
        for v in ev["valuations"]:
            it = items[v["uid"]]
            plat = it.get("platform") or "-"
            key = f"{group}|{plat}|{it['category']}"
            if it.get("counts_as") != "standalone":
                by_plat[key]["not_countable"] += 1
                continue
            n_countable += 1
            by_plat[key]["countable"] += 1
            by_plat[key][f"id_{it.get('identification')}"] += 1
            if (it.get("attributes") or {}).get("canonical_id"):
                by_plat[key]["canonical"] += 1
            r = _reason(it, v)
            if r is None:
                n_valued += 1
                by_plat[key]["valued"] += 1
                by_plat[key]["valued_cex"] += bool(v.get("cex"))
                by_plat[key]["valued_p2p"] += bool(v.get("p2p"))
                if v.get("cex_range"):
                    by_plat[key]["cex_range"] += 1
            else:
                reasons[f"{group}|{it['category']}"][r] += 1
            box = ((v.get("cex") or {}).get("ref") or {}).get("box_name")
            matches[f"{ref}|{it['category']}|{be.norm(it['product'])}"] = box
        c[f"{group}:countable"] += n_countable
        c[f"{group}:valued"] += n_valued
        if n_countable and n_valued == n_countable:
            c[f"{group}:lots_fully_valued"] += 1
        elif n_valued:
            c[f"{group}:lots_partially_valued"] += 1
        else:
            c[f"{group}:lots_without_value"] += 1
        b = ev.get("best_strategy")
        best[f"{group}:{b}"] += 1
        st = ev["strategies"].get(b) or {}
        unc = st.get("uncertainty") or {}
        if unc.get("spread_eur") is not None:
            spreads.append(unc["spread_eur"])
        if unc.get("share_income_not_in_conservative") is not None:
            shares.append(unc["share_income_not_in_conservative"])
        cons = (st.get("conservative") or {}).get("net_profit")
        if cons is not None and (st.get("conservative") or {}).get("income"):
            c[f"{group}:profit_computable_conservative"] += 1
        margin = ce.resolve_min_profit(t, cfg)
        if cons is not None and cons >= margin:
            opps.append({"ref": ref, "radar": t["id"], "group": group, "price": d["price"], "best": b,
                         "cons": cons, "exp": (st.get("expected") or {}).get("net_profit"),
                         "complete": ev["inventory"]["complete"],
                         "p2p_items": sum(1 for v in ev["valuations"] if v.get("p2p")),
                         "legacy_net": d.get("net_profit")})
    r1 = resource.getrusage(resource.RUSAGE_SELF)
    return {
        "engine_version": be.ENGINE_VERSION, "p2p": bool(p2p), "counts": dict(c),
        "by_platform": {k: dict(v) for k, v in sorted(by_plat.items())},
        "unvalued_reasons": {k: dict(v) for k, v in sorted(reasons.items())},
        "best_strategy": dict(best),
        "uncertainty": {"spread_eur_mean": round(sum(spreads) / len(spreads), 2) if spreads else None,
                        "share_income_not_in_conservative_mean": round(sum(shares) / len(shares), 3)
                        if shares else None},
        "opportunities_conservative": opps, "matches": matches,
        "latency_ms_mean": round(sum(lat) / len(lat), 3) if lat else None,
        "max_rss_mb": round(r1.ru_maxrss / 1024, 1), "cpu_s": round(r1.ru_utime + r1.ru_stime, 2),
    }


def main(argv):
    conn = rb._db()
    targets = rb._targets()
    cfg = ce.load_config()
    p2p = None
    t0 = time.perf_counter()
    if "--p2p" in argv:
        import p2p_value as pv
        p2p = pv.P2PIndex(pv.observations_from_db(conn), caps=pv.platform_caps(targets.values()))
    p2p_s = round(time.perf_counter() - t0, 1)
    out = run(conn, targets, cfg, p2p)
    out["p2p_build_s"] = p2p_s
    out["wall_s"] = round(time.perf_counter() - t0, 1)
    print(json.dumps(out, ensure_ascii=False, default=str))


if __name__ == "__main__":
    main(sys.argv[1:])
