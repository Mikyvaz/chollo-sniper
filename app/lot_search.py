# -*- coding: utf-8 -*-
"""6C (preparación) · Política de búsqueda de lotes, independiente de los radares individuales y APAGADA.

- `policy(config)`: familias de lote (consola+juegos, varias consolas, solo juegos, retro, accesorios valiosos,
  mixto, títulos genéricos) con su consulta, plataformas y tope propio. No cambia el tope ni la frecuencia de ningún
  radar; nada se pide mientras `lot_search.enabled` no sea true y el propietario apruebe el plan de consultas.
- `lot_family(title)`: a qué familia pertenece un anuncio (solo texto; sin red).
- `opportunity_record(ev, ...)`: salida estructurada y reutilizable (Discord, ntfy, web privada…), independiente del
  canal; `commercial_view(...)` decide QUÉ haría la lógica comercial, sin enviar nada (`alerts_enabled=false`).
"""
import re

import product_catalog as _pc

LOT_SEARCH_VERSION = "lsearch-2026.12.13.1"

FAMILIES = ("console_games", "multi_console", "games_only", "retro", "valuable_accessories", "mixed",
            "generic_titles")

LOT_SEARCH_DEFAULTS = {
    "enabled": False,           # ninguna consulta nueva sin aprobación
    "alerts_enabled": False,    # ninguna alerta de lote
    "queries_per_cycle": 0,     # cuota de consultas de lote por ciclo (0 = ninguna); nunca suma frecuencia a los radares
    "min_items": 2,
    "families": {
        "console_games": {"platforms": ["3ds", "switch", "switch 2", "psp", "ps vita", "ds"],
                          "queries": ["lote {plat}", "{plat} con juegos", "pack {plat}"]},
        "multi_console": {"platforms": [], "queries": ["lote consolas", "consolas nintendo lote"]},
        "games_only": {"platforms": ["3ds", "ds", "switch", "psp", "ps vita", "gba", "game boy"],
                       "queries": ["lote juegos {plat}", "juegos {plat}"]},
        "retro": {"platforms": ["game boy", "game boy color", "gba", "ds"],
                  "queries": ["lote {plat}", "{plat} con juegos"]},
        "valuable_accessories": {"platforms": ["switch", "3ds"], "queries": ["lote mandos {plat}", "pro controller lote"]},
        "mixed": {"platforms": [], "queries": ["lote videojuegos", "lote nintendo"]},
        "generic_titles": {"platforms": [], "queries": ["cosas nintendo", "videojuegos varios", "limpieza trastero consolas"]},
    },
    # tope de LOTE por plataforma (EUR). Propuesta: 2,5 × el tope individual más alto, con techo 400 (bundles.cap_*)
    "caps": {},
    "cap_multiplier": 2.5,
    "cap_abs_max": 400.0,
}

_LOT_WORDS = re.compile(r"\b(lote|lotes|pack|bundle|coleccion|varios|juegos|games|consolas|conjunto)\b|\+|"
                        r"\b[2-9] ?(?:juegos|games|consolas|mandos)\b")
_CONSOLE_WORD = re.compile(r"\b(consola|consolas|console)\b")
_GENERIC = re.compile(r"\b(cosas|trastero|videojuegos varios|mudanza|liquido|liquidacion|retro gaming|videojuegos)\b")
RETRO = ("game boy", "game boy color", "gba", "ds")


def policy(config):
    raw = (config or {}).get("lot_search") if isinstance(config, dict) else None
    p = {k: (dict(v) if isinstance(v, dict) else v) for k, v in LOT_SEARCH_DEFAULTS.items()}
    if isinstance(raw, dict):
        for k in LOT_SEARCH_DEFAULTS:
            if k in raw:
                p[k] = raw[k]
    p["enabled"] = isinstance(raw, dict) and raw.get("enabled") is True
    p["alerts_enabled"] = isinstance(raw, dict) and raw.get("alerts_enabled") is True and p["enabled"]
    return p


def lot_caps(pol, targets):
    """Tope de lote por plataforma: el fijado en la política o multiplicador × el tope individual más alto."""
    from p2p_value import RADAR_PLATFORMS   # mismas coberturas que las referencias P2P
    caps = {}
    for t in targets:
        if not t.get("enabled") or not t.get("max_price"):
            continue
        for p in RADAR_PLATFORMS.get(t["id"], ()):
            caps[p] = max(caps.get(p, 0.0), float(t["max_price"]))
    out = {p: round(min(float(pol["cap_abs_max"]), c * float(pol["cap_multiplier"])), 2) for p, c in caps.items()}
    out.update({p: float(v) for p, v in (pol.get("caps") or {}).items()})
    return {"lot": out, "individual": caps}


def query_plan(pol, targets, radar_queries=()):
    """Consultas que HARÍA la búsqueda de lotes (no se ejecuta nada). Marca las que ya cubre un radar."""
    caps = lot_caps(pol, targets)["lot"]
    covered = {_pc._canon(q) for q in radar_queries}
    plan, seen = [], set()
    for fam in FAMILIES:
        spec = pol["families"].get(fam) or {}
        plats = spec.get("platforms") or [None]
        for plat in plats:
            for q in spec.get("queries", []):
                text = q.format(plat=_pc.PLATFORM_DISPLAY.get(plat, plat or "").replace("Sony ", "")) if plat else q
                key = _pc._canon(text)
                if key in seen:
                    continue
                seen.add(key)
                plan.append({"family": fam, "platform": plat, "query": text,
                             "max_price": caps.get(plat) if plat else max(caps.values() or [0.0]) or None,
                             "status": "ya_cubierta_por_un_radar" if key in covered else
                             ("planificada" if pol["enabled"] else "apagada_requiere_aprobacion")})
    return plan


def lot_family(title, description=""):
    """Familia de lote de un anuncio (o None si no parece lote). Solo texto."""
    text = f"{title or ''} {description or ''}"
    t = _pc._canon(text)
    plats = _pc.platforms_in(text)
    lotw = bool(_LOT_WORDS.search(t))
    if not plats and not _GENERIC.search(t):
        return None   # sin plataforma ni título genérico: nada que buscar (y barato para 200 000 títulos)
    games = {g for g, _a, _b in _pc.find_titles(text)}
    # consola: la palabra, o una variante en el texto (si hay juegos, solo una variante que no sea la de serie:
    # «Mario Kart 7 3DS» es un juego, «New 3DS XL + Mario Kart 7» es consola con juego)
    variants = [(p, _pc.console_variant(p, text)) for p in plats[:2]]
    console = bool(_CONSOLE_WORD.search(t)) or any(
        v and (not games or _pc._canon(v) != _pc._canon(p)) for p, v in variants)
    acc = _pc.accessory_info(text)
    if _GENERIC.search(t) and not games:
        return "generic_titles"
    if (len(plats) >= 2 and console and lotw) or re.search(r"\bconsolas\b", t):
        return "multi_console"
    if console and (games or re.search(r"\bcon (?:\d+ )?juegos?\b|\by juegos?\b|\+ ?juegos?", t)):
        return "retro" if plats and all(p in RETRO for p in plats) else "console_games"
    if len(games) >= 2 or (lotw and re.search(r"\bjuegos?\b|\bgames\b", t) and not console):
        return "retro" if plats and all(p in RETRO for p in plats) else "games_only"
    if acc["value"] and (lotw or re.search(r"\b[2-9] ?(?:x|uds|unidades)\b|\bx ?[2-9]\b", t)):
        return "valuable_accessories"
    if lotw and plats:
        return "mixed"
    return None


# --- Salida comercial estructurada (independiente del canal) ---------------------------------------------------
def opportunity_record(ev, reason="", quotes_asof=None, flags=()):
    """Registro reutilizable de una evaluación de lote: inventario, valor por artículo con fuente y fecha, precio
    puesto en casa, estrategias, beneficio esperado y conservador, ROI, capital recuperable, pendientes y riesgos."""
    items = {it["uid"]: it for it in ev["inventory"]["items"]}
    per_item = []
    for v in ev["valuations"]:
        it = items.get(v["uid"], {})
        cex, p2p = v.get("cex"), v.get("p2p")
        per_item.append({
            "uid": v["uid"], "product": it.get("product"), "category": it.get("category"),
            "platform": it.get("platform"), "variant": it.get("variant"), "quantity": it.get("quantity"),
            "identification": it.get("identification"), "inclusion": it.get("inclusion"),
            "provenance": it.get("provenance") or {}, "status": v["status"],
            "cex": {"cash": cex["cash"], "voucher": cex["voucher"], "source": cex["source"], "as_of": cex["as_of"],
                    "ref": (cex.get("ref") or {}).get("box_name"), "stale": cex["stale"]} if cex else None,
            "cex_range": v.get("cex_range"),
            "p2p": {"kind": p2p["kind"], "low": p2p["p2p_low"], "mid": p2p["p2p_mid"], "high": p2p["p2p_high"],
                    "n": p2p["n"], "source": p2p["source"], "as_of": p2p["as_of"],
                    "confidence": (p2p.get("ref") or {}).get("confidence"), "note": p2p.get("note")} if p2p else None,
            "reasons": v.get("reasons") or [],
        })
    best = ev.get("best_strategy")
    st = ev["strategies"].get(best) or {}
    cons, exp = st.get("conservative") or {}, st.get("expected") or {}
    risks = [f"entrada:{f}" for f in flags]   # avisos del adaptador visual (manipulación, salida cortada…)
    inv = ev["inventory"]
    if not inv.get("complete"):
        risks.append("inventario_incompleto")
    if inv.get("claims"):
        risks.append(f"afirmaciones_sin_comprobar:{len(inv['claims'])}")
    if any(i.get("authenticity") in ("suspect", "counterfeit") for i in inv["items"]):
        risks.append("autenticidad_dudosa")
    if any(p["cex"] and p["cex"]["stale"] for p in per_item):
        risks.append("cotizacion_cex_antigua")
    if any(p["p2p"] and (p["p2p"]["confidence"] == "low" or "truncados" in (p["p2p"]["note"] or ""))
           for p in per_item):
        risks.append("p2p_confianza_baja_o_truncada_por_tope")
    if any(p["p2p"] and p["p2p"]["kind"] == "listed" for p in per_item):
        risks.append("p2p_solo_precios_anunciados")
    if (st.get("uncertainty") or {}).get("share_income_not_in_conservative"):
        risks.append("ingreso_esperado_sin_respaldo_conservador")
    lst = ev["listing"]
    return {
        "version": LOT_SEARCH_VERSION, "listing": {k: lst.get(k) for k in ("platform", "item_id", "radar_id", "price")},
        "landed_cost": lst.get("landed_cost") or lst.get("price"),
        "inventory_complete": inv.get("complete"), "items": per_item,
        "strategies": {k: {sc: {m: (ev["strategies"][k].get(sc) or {}).get(m) for m in
                                ("income", "net_profit", "roi", "capital_recovered_short_term", "status")}
                           for sc in ("conservative", "expected", "optimistic")}
                       for k in ev["strategies"]},
        "best_strategy": best,
        "profit_conservative": cons.get("net_profit"), "profit_expected": exp.get("net_profit"),
        "roi_conservative": cons.get("roi"), "roi_expected": exp.get("roi"),
        "capital_recoverable": cons.get("capital_recovered_short_term"),
        "max_purchase_price": cons.get("max_purchase_price"),
        "pending_items": cons.get("pending") or [],
        "risks": risks, "reason": reason, "quotes_as_of": quotes_asof,
    }


def commercial_view(record, min_profit, pol):
    """Qué haría la lógica comercial con un registro (sin canal y sin enviar nada)."""
    pc, pe = record.get("profit_conservative"), record.get("profit_expected")
    if pc is not None and pc >= min_profit:
        action, why = "candidate", "beneficio_conservador_sobre_el_margen"
    elif pe is not None and pe >= min_profit:
        action, why = "review", "solo_el_esperado_supera_el_margen"
    else:
        action, why = "none", "sin_margen"
    return {"action": action, "why": why, "alert_sent": False,
            "alerts_enabled": bool(pol.get("alerts_enabled")),
            "blocked_by": None if pol.get("alerts_enabled") else "lot_search.alerts_enabled=false"}
