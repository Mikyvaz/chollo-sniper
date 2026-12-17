#!/usr/bin/env python3
"""6A · Replay en sombra de Bundle Intelligence sobre datos históricos (solo lectura; usar en el contenedor aislado).

    tools/run_isolated.sh tools/replay_bundles.py detect     # detector sobre las evaluaciones guardadas
    tools/run_isolated.sh tools/replay_bundles.py deals      # alertas: inventario y valoración, nuevo frente a anterior
    tools/run_isolated.sh tools/replay_bundles.py case       # caso V-4be80e (comprado por el propietario)
    tools/run_isolated.sh tools/replay_bundles.py all --json

Sin red, sin IA y sin escribir en producción (la BD es la copia de run_isolated). Usa solo la evidencia guardada:
- `radar_evaluations` + `market_seen_items`: título y decisión real; SIN descripción ni fotos (no se guardan).
- `deals` + `vision_verdicts`: título, descripción y los extras que listó la visión (`bundled_queries_json`).
- CeX: espejo local y caché de consultas tal como estén en la copia (sin completar lo que falte).
Lo que falta se declara en `limitations`; no se inventan resultados.
"""
import collections
import json
import os
import re
import resource
import sqlite3
import statistics
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app"))

import bundle_engine as be  # noqa: E402
import core_engine as ce  # noqa: E402
from text_rules import anonymize_listing_text  # noqa: E402

INDIVIDUAL_FILTER_STAGES = ("filters", "filters_description", "classifier", "stale")
# Hechos del caso V-4be80e aportados por el propietario (encargo 6A). La oferta CeX de 81 € está sin verificar.
V4_OWNER = [
    {"category": "console", "product": "Nintendo Switch", "platform": "switch", "packaging": {"box": True},
     "identification": "confirmed", "uncertainty": ["variante V1/V2 pendiente"]},
    {"category": "packaging", "product": "Caja original Nintendo Switch", "platform": "switch"},
    {"category": "accessory", "product": "Dock original", "platform": "switch"},
    {"category": "accessory", "product": "Cargador", "platform": "switch"},
    {"category": "accessory", "product": "Cable HDMI", "platform": "switch"},
    {"category": "game", "product": "Super Mario Party", "platform": "switch"},
    {"category": "game", "product": "Little Nightmares", "platform": "switch", "identification": "probable",
     "uncertainty": ["edición pendiente"]},
]


def _db():
    path = os.environ.get("DB_PATH", "/work/test.db")
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def _targets():
    return {t["id"]: t for t in ce.load_config()["targets"]}


def _pct(xs, p):
    if not xs:
        return None
    xs = sorted(xs)
    return round(xs[min(len(xs) - 1, int(len(xs) * p))], 4)


def replay_detect(conn, targets):
    """Detector sobre cada evaluación guardada (título; sin descripción), frente a la decisión real."""
    rows = conn.execute(
        "SELECT r.platform, r.item_id, r.radar_id, r.status, r.stage, r.reason_code, r.price, m.title "
        "FROM radar_evaluations r JOIN market_seen_items m ON m.platform = r.platform AND m.item_id = r.item_id "
        "WHERE m.title IS NOT NULL AND m.title <> ''").fetchall()
    lat = []
    by_type, by_mode, by_radar, by_stage, by_win = (collections.Counter() for _ in range(5))
    lost_by_individual, reached_ai, alerted = collections.Counter(), 0, 0
    examples = collections.defaultdict(list)
    n_eval = cand = 0
    pol = be.policy(ce.load_config())
    for r in rows:
        t = targets.get(r["radar_id"])
        if not t:
            continue
        n_eval += 1
        t0 = time.perf_counter()
        s = be.detect_bundle(r["title"], "", t)
        lat.append((time.perf_counter() - t0) * 1000)
        if not s.is_candidate:
            continue
        cand += 1
        by_type[s.lot_type] += 1
        by_mode[s.evidence_mode] += 1
        by_radar[r["radar_id"]] += 1
        by_stage[r["stage"] or r["status"]] += 1
        by_win[be.capture_window(r["price"], t, pol)] += 1
        if r["stage"] in INDIVIDUAL_FILTER_STAGES:
            lost_by_individual[f"{r['stage']}:{r['reason_code'] or '-'}"] += 1
        elif r["stage"] in ("prescreen", "vision", "valuation", "alerted", "fraud", "image_fraud"):
            reached_ai += 1
        if r["stage"] == "alerted":
            alerted += 1
        if len(examples[s.lot_type]) < 4:
            examples[s.lot_type].append({"radar": r["radar_id"], "title": anonymize_listing_text(r["title"], 80),
                                         "price": r["price"], "stage": r["stage"], "code": r["reason_code"],
                                         "mode": s.evidence_mode, "n": s.est_items})
    coverage = {rid: be.search_coverage(t, pol) for rid, t in targets.items() if t.get("enabled", True)}
    gaps = {rid: {"scan_max": c["scan_max"], "bundle_cap": c["bundle_cap"],
                  "games_only": {p: v["reach"]["games_only"] for p, v in c["platforms"].items()}}
            for rid, c in coverage.items() if c["kind"] == "console"}
    return {
        "evaluations": n_eval, "candidates": cand, "by_type": dict(by_type), "by_mode": dict(by_mode),
        "by_radar": dict(by_radar.most_common()), "by_stage": dict(by_stage.most_common()),
        "capture_window": dict(by_win), "lost_by_individual_filters": sum(lost_by_individual.values()),
        "lost_by_individual_detail": dict(lost_by_individual.most_common(12)), "reached_ai": reached_ai,
        "alerted": alerted, "latency_ms": {"mean": round(statistics.mean(lat), 4) if lat else None,
                                           "p95": _pct(lat, 0.95), "max": round(max(lat), 3) if lat else None},
        "examples": dict(examples), "console_radar_capture": gaps,
    }


def _vision_row(conn, platform, item_id):
    r = conn.execute("SELECT bundled_queries_json, bundled_matches_json, bundled_skipped_json, includes_box "
                     "FROM vision_verdicts WHERE item_key = ? AND stage = 'alert' ORDER BY created_at DESC LIMIT 1",
                     (f"{platform}:{item_id}",)).fetchone()
    if r is None:
        r = conn.execute("SELECT bundled_queries_json, bundled_matches_json, bundled_skipped_json, includes_box "
                         "FROM vision_verdicts WHERE item_key = ? ORDER BY created_at DESC LIMIT 1",
                         (f"{platform}:{item_id}",)).fetchone()
    return dict(r) if r else None


def _jl(s):
    try:
        v = json.loads(s or "[]")
        return v if isinstance(v, list) else []
    except (TypeError, ValueError):
        return []


def replay_deals(conn, targets, save=False, evals_out=None, p2p_index=None):
    """Alertas guardadas: inventario (texto + extras de la visión existente), valoración local y comparación."""
    deals = conn.execute("SELECT * FROM deals WHERE platform IN ('WALLAPOP', 'VINTED') ORDER BY created_at").fetchall()
    out = collections.Counter()
    diffs, opps, legacy_wrong = [], [], []
    lat = []
    for d in deals:
        d = dict(d)
        t = targets.get(d.get("radar_id") or "")
        if not t:
            out["deals_without_radar"] += 1
            continue
        out["deals"] += 1
        vis = _vision_row(conn, d["platform"], d["item_id"])
        queries = _jl((vis or {}).get("bundled_queries_json"))
        t0 = time.perf_counter()
        s = be.detect_bundle(d["title"] or "", d.get("description") or "", t, visual_queries=queries)
        if not s.is_candidate:
            lat.append((time.perf_counter() - t0) * 1000)
            continue
        out["candidates"] += 1
        out[f"type:{s.lot_type}"] += 1
        out[f"mode:{s.evidence_mode}"] += 1
        ref = f"{d['platform']}:{d['item_id']}"
        inv_t = be.inventory_from_text(ref, d["title"] or "", d.get("description") or "", t)
        main_plat = be.RADAR_EXTRAS_PLATFORM.get(t["id"])
        inv_v = be.inventory_from_vision_queries(ref, queries, main_platform=main_plat) if queries else None
        inv = be.merge_inventories(inv_t, inv_v)
        if vis and vis.get("includes_box") is not None:
            for it in inv.items:
                if it.category == "console" and it.packaging.get("box") is None:
                    it.packaging["box"] = bool(vis["includes_box"])
        ev = be.evaluate({"platform": d["platform"], "item_id": d["item_id"], "radar_id": t["id"],
                          "price": d["price"], "landed_cost": d.get("landed_cost") or d["price"]},
                         inv, lambda it: be.cex_quotes_from_db(conn, it) + (p2p_index.quotes(it) if p2p_index else []),
                         detection=s.as_dict(compact=True))
        lat.append((time.perf_counter() - t0) * 1000)
        if save:
            be.save_evaluation(conn, ev, source="replay", deal_id=d["deal_id"])
        if evals_out is not None:
            evals_out.append(ev)
        summ = ev["summary"]
        out["items_total"] += summ["items_total"]
        out["items_countable"] += summ["items_countable"]
        out["items_valued"] += summ["items_valued"]
        out["items_unknown"] += summ["items_unknown"]
        for k, v in summ["not_counted"].items():
            out[f"not_counted:{k}"] += v
        if not ev["inventory"]["complete"]:
            out["inventory_incomplete"] += 1
        legacy = be.legacy_view(d, vis)
        new_cash = ev["strategies"]["A_cex_cash"]["expected"]["income"]
        items_by_uid = {it["uid"]: it for it in ev["inventory"]["items"]}
        new_boxes = {}
        for v in ev["valuations"]:
            if v["cex"] and items_by_uid[v["uid"]]["category"] != "console":
                new_boxes[str(v["cex"]["ref"]["box_name"]).lower()] = v["cex"]["cash"]
        out["legacy_extras"] += len(legacy["extras"])
        out["legacy_extra_cash"] += legacy["extra_cash"] or 0
        out["new_extras_valued"] += len(new_boxes)
        out["new_extra_cash"] += sum(new_boxes.values())
        for m in legacy["extras"]:
            name = str(m.get("box_name") or "").lower()
            if name in new_boxes:
                out["legacy_extras_same_box_in_new"] += 1
            # accesorio que la ficha de la consola ya incluye (dock, cargador, HDMI, Joy-Con): doble conteo evitado
            if "accesorios" in str(m.get("category") or "").lower() or re.search(
                    r"\b(dock|cargador|hdmi|joy ?con|charger|cable)\b", name):
                probe = be.BundleItem("accessory", m.get("box_name") or "", platform=main_plat)
                parent = be.BundleItem("console", "c", platform=main_plat)
                if main_plat and be._is_console_part(parent, probe):
                    out["double_counts_avoided"] += 1
                    legacy_wrong.append({"ref": ref, "extra": m.get("box_name"), "cash": m.get("cash"),
                                         "why": "incluido en la ficha de la consola"})
        if legacy["cex_cash_main"] is not None and legacy["cex_cash_total"]:
            cons_v = next((v for v in ev["valuations"] if v["cex"] and items_by_uid[v["uid"]]["category"] == "console"),
                          None)
            if cons_v:
                out["console_compared"] += 1
                out["console_cash_legacy_sum"] += legacy["cex_cash_main"]
                out["console_cash_new_sum"] += cons_v["cex"]["cash"]
            elif any(i["category"] == "console" for i in ev["inventory"]["items"]):
                out["console_without_new_quote"] += 1
        diffs.append({"ref": ref, "radar": t["id"], "price": d["price"], "status": d.get("status"),
                      "type": s.lot_type, "mode": s.evidence_mode,
                      "legacy_cex_cash": legacy["cex_cash_total"], "legacy_extras": len(legacy["extras"]),
                      "legacy_net": legacy["net_profit"], "new_A_cash_expected": new_cash,
                      "new_best": ev["best_strategy"], "new_cons_net": summ["conservative_net"],
                      "new_exp_net": summ["expected_net"], "max_buy": summ["max_purchase_price"],
                      "unknown_items": summ["items_unknown"], "claims": len(ev["inventory"]["claims"])})
        if (summ["conservative_net"] or -1) >= ce.resolve_min_profit(t, ce.load_config()):
            opps.append(diffs[-1])
    for k in ("legacy_extra_cash", "new_extra_cash", "console_cash_legacy_sum", "console_cash_new_sum"):
        out[k] = round(out[k], 2)
    legacy_pos = [x for x in diffs if (x["legacy_net"] or 0) >= ce.resolve_min_profit(targets[x["radar"]],
                                                                                       ce.load_config())]
    return {
        "counts": dict(out), "opportunities_conservative": opps[:20], "n_opportunities_conservative": len(opps),
        "n_legacy_net_above_margin": len(legacy_pos),
        "n_legacy_above_margin_new_conservative_below": sum(1 for x in legacy_pos if (x["new_cons_net"] or -1e9) <
                                                            ce.resolve_min_profit(targets[x["radar"]], ce.load_config())),
        "legacy_double_counts": legacy_wrong[:20],
        "sample": diffs[-15:],
        "latency_ms": {"mean": round(statistics.mean(lat), 3) if lat else None, "p95": _pct(lat, 0.95)},
    }


def replay_case(conn, targets, save=True):
    """V-4be80e: motor anterior frente al nuevo con los hechos del propietario y solo datos locales."""
    t = targets["switch_std_lite"]
    d = conn.execute("SELECT * FROM deals WHERE deal_id = 'WAL_p618x15vm7z5'").fetchone()
    if d is None:
        return {"error": "la copia de la BD no tiene el anuncio"}
    d = dict(d)
    vis = _vision_row(conn, "WALLAPOP", "p618x15vm7z5")
    ref = "WALLAPOP:p618x15vm7z5"
    det = be.detect_bundle(d["title"], d["description"] or "", t, visual_queries=_jl((vis or {}).get(
        "bundled_queries_json")))
    inv = be.merge_inventories(be.inventory_from_text(ref, d["title"], d["description"] or "", t),
                               be.inventory_from_structured(ref, V4_OWNER, source="owner"))

    def quotes(item):
        qs = be.cex_quotes_from_db(conn, item)
        if item.category == "console":
            qs.append(be.PriceQuote("owner_cex_offer", "quote", "console", platform="switch", cash=81.0,
                                    verified=False, note="oferta en tienda indicada por el propietario, sin verificar"))
        return qs
    listing = {"platform": "WALLAPOP", "item_id": "p618x15vm7z5", "radar_id": t["id"], "price": 70.0,
               "landed_cost": 81.0}  # coste real pagado (= deals.bought_price)
    ev = be.evaluate(listing, inv, quotes, detection=det.as_dict(compact=True))
    eid = be.save_evaluation(conn, ev, source="replay", deal_id=d["deal_id"]) if save else None
    st = ev["strategies"]
    return {
        "legacy": be.legacy_view(d, vis),
        "detection": det.as_dict(),
        "new": {
            "items": [{"product": i["product"], "category": i["category"], "counts_as": i["counts_as"],
                       "identification": i["identification"], "inclusion": i["inclusion"]}
                      for i in ev["inventory"]["items"]],
            "valuations": [{"uid": v["uid"], "status": v["status"],
                            "cex": (v["cex"] or {}).get("ref", {}).get("box_name") if v["cex"] else None,
                            "cash": (v["cex"] or {}).get("cash"), "voucher": (v["cex"] or {}).get("voucher"),
                            "alt": [(q["source"], q["cash"], q["verified"]) for q in v["alt_quotes"]]}
                           for v in ev["valuations"]],
            "strategies": {k: {sc: {f: st[k][sc][f] for f in ("income", "sale_costs", "net_profit", "roi",
                                                              "capital_recovered_short_term", "max_purchase_price",
                                                              "voucher_total_alternative")}
                               for sc in be.SCENARIOS} for k in ("A_cex_cash", "B_p2p", "C_hybrid")},
            "pending_expected": st["C_hybrid"]["expected"]["pending"],
            "best": ev["best_strategy"], "summary": ev["summary"], "lines": be.summary_lines(ev),
            "saved_evaluation_id_in_copy": eid,
        },
    }


LIMITATIONS = [
    "radar_evaluations no guarda descripción ni fotos: el detector del replay solo ve el título (en producción, "
    "Wallapop ve título y descripción; Vinted, título y, tras los filtros de título, descripción).",
    "Las búsquedas piden como máximo el tope del radar: no hay ningún lote por encima del tope en el histórico, así "
    "que su volumen no se puede medir sin las búsquedas dedicadas de 6C.",
    "Solo las alertas (deals) tienen descripción, y solo las que pasaron la visión tienen extras visuales; los "
    "anuncios rechazados nunca guardaron fotos.",
    "El espejo CeX tiene ~650 fichas y la caché de consultas solo las de los últimos días: la mayoría de juegos "
    "queda sin valor (desconocido), sin completarlo con consultas nuevas.",
    "Ventas P2P confirmadas casi no hay (1 propia, 75 externas): con --p2p las referencias son sobre todo precios "
    "anunciados de market_seen_items, truncados por el tope del radar (se marcan con confianza baja); sin --p2p la "
    "estrategia B queda sin ingresos. Un anuncio desaparecido nunca cuenta como venta.",
    "Las alertas antiguas se valoran con el espejo CeX de HOY, no con el precio del día de la alerta: las "
    "«oportunidades» del replay no son resultados retrospectivos, solo la valoración que daría hoy el motor.",
    "Fichas CeX en cuarentena (catalog_intel.price_issue: efectivo >= vale, vale casi igual al efectivo o efectivo "
    "mayor que la venta; el 12/12, las 50 PS5) no se usan: esos artículos quedan sin valor.",
]


def main(argv):
    mode = argv[1] if len(argv) > 1 else "all"
    as_json = "--json" in argv
    conn, targets = _db(), _targets()
    t0, r0 = time.perf_counter(), resource.getrusage(resource.RUSAGE_SELF)
    res = {"engine_version": be.ENGINE_VERSION}
    if mode in ("detect", "all"):
        res["detect"] = replay_detect(conn, targets)
    if mode in ("deals", "all"):
        p2p = None
        if "--p2p" in argv:  # 6B.4: referencias P2P locales (anunciados truncados por el tope, ventas marcadas)
            import p2p_value as pv
            p2p = pv.P2PIndex(pv.observations_from_db(conn), caps=pv.platform_caps(targets.values()))
        res["deals"] = replay_deals(conn, targets, save="--save" in argv, p2p_index=p2p)
    if mode in ("case", "all"):
        res["case_V-4be80e"] = replay_case(conn, targets)
    r1 = resource.getrusage(resource.RUSAGE_SELF)
    res["resources"] = {"wall_s": round(time.perf_counter() - t0, 2), "cpu_s": round(
        (r1.ru_utime - r0.ru_utime) + (r1.ru_stime - r0.ru_stime), 2), "max_rss_mb": round(r1.ru_maxrss / 1024, 1),
        "network_requests": 0, "ai_calls": 0}
    res["limitations"] = LIMITATIONS
    print(json.dumps(res, ensure_ascii=False, indent=None if as_json else 1, default=str))


if __name__ == "__main__":
    main(sys.argv)
