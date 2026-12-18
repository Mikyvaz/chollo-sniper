# -*- coding: utf-8 -*-
"""6B.3 · Inteligencia del catálogo CeX (local y determinista).

1. Auditoría del espejo (`cex_catalog_mirror`) y de la caché de consultas: cada ficha se clasifica sin borrar nada
   (`ok`, `not_buying`, `quarantine`, `unparsed`) con sus motivos, y se resumen categorías, proporciones, edad,
   procedencia y duplicados.
2. Cola persistente y deduplicada de productos por catalogar (`catalog_queue`), alimentada con las valoraciones del
   motor de lotes (artículos sin ficha o con variante sin ficha) y ordenada por una prioridad explicable.
3. Ampliación selectiva del espejo, integrada en la sincronización CeX existente y apagada si falta
   `cex_catalog_expansion.enabled: true`: con cuota por ejecución y por día, solo en sincronizaciones completas,
   caché negativa con reintentos espaciados, registro de consultas y control de edad. Apagada no pide nada.

Sin dependencias de core_engine (lo importa core_engine): solo sqlite3, json y product_catalog.
"""
import calendar
import json
import math
import re
import time

import product_catalog as _pc

INTEL_VERSION = "cintel-2026.12.18.1"

# --- 1. Clasificación de fichas ------------------------------------------------------------------------------------
# CeX paga siempre menos en efectivo que en vale. En el espejo del 12/12/2026 la proporción vale/efectivo va de 1,06 a
# 1,80 en todas las categorías salvo «PS5 Consolas» (vale = efectivo = 0,8 × venta en las 50 fichas). Desde 6C.3 el
# espejo guarda de qué campo de Algolia salió cada precio (`cash_src`, `voucher_src`); hasta entender la causa, esas
# fichas siguen en cuarentena (no se usan para valorar) sin borrarse.
MIN_VOUCHER_OVER_CASH = 1.03
CATEGORY_KINDS = ("consolas", "juegos", "accesorios")


def category_parts(category):
    """('3ds', 'juegos') para '3DS Juegos'; (None, None) si no sigue el patrón «<plataforma> <tipo>»."""
    t = re.sub(r"\s+", " ", str(category or "").strip().lower())
    m = re.match(r"^(.*?)\s+(consolas|juegos|accesorios)$", t)
    return (m.group(1), m.group(2)) if m else (None, None)


def price_issue(cash, voucher, sell):
    """Motivo de cuarentena de un precio CeX, o '' si es coherente. 0 en efectivo no es error: CeX no compra."""
    cash, voucher, sell = float(cash or 0), float(voucher or 0), float(sell or 0)
    if cash <= 0:
        return ""
    if voucher > 0 and cash >= voucher:
        return "efectivo_igual_o_mayor_que_vale"
    if voucher > 0 and voucher / cash < MIN_VOUCHER_OVER_CASH:
        return "vale_casi_igual_al_efectivo"
    if sell > 0 and cash > sell:
        return "efectivo_mayor_que_venta"
    return ""


def classify_row(row):
    """Una ficha del espejo (dict con box_name, category_name, cash_price, voucher_price, sell_price)."""
    cash = float(row.get("cash_price") or 0)
    sell = float(row.get("sell_price") or 0)
    plat, kind = category_parts(row.get("category_name"))
    issues = []
    issue = price_issue(cash, row.get("voucher_price"), sell)
    if issue:
        issues.append(issue)
    if plat and kind == "consolas":   # una consola con el nombre de otra plataforma (los accesorios sirven a varias)
        named = _pc.platforms_in(row.get("box_name") or "")
        if named and plat not in named and not any(p.startswith(plat) or plat.startswith(p) for p in named):
            issues.append("plataforma_del_nombre_distinta")
    if issues:
        status = "quarantine"
    elif cash <= 0:
        status = "not_buying"
    else:
        status = "ok"
    # gaming=False: categorías sin «<plataforma> <tipo>» (GPU, iPad…): válidas, fuera del motor de lotes
    return {"status": status, "issues": issues, "platform": plat, "kind": kind, "gaming": bool(kind)}


def _age_days(ts, now):
    try:   # last_synced es CURRENT_TIMESTAMP de SQLite: UTC
        return round((now - calendar.timegm(time.strptime(str(ts)[:19], "%Y-%m-%d %H:%M:%S"))) / 86400.0, 2)
    except (ValueError, OverflowError, TypeError):
        return None


def _median(xs):
    xs = sorted(xs)
    if not xs:
        return None
    n = len(xs)
    return xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2.0


def audit_mirror(conn, now=None):
    """Resumen de la calidad del espejo, sin escribir nada."""
    now = now or time.time()
    rows = [dict(zip(("box_id", "box_name", "category_name", "cash_price", "voucher_price", "sell_price",
                      "last_synced"), r))
            for r in conn.execute("SELECT box_id, box_name, category_name, cash_price, voucher_price, sell_price, "
                                  "last_synced FROM cex_catalog_mirror")]
    by_status, by_issue, cats = {}, {}, {}
    cores = {}
    for r in rows:
        c = classify_row(r)
        by_status[c["status"]] = by_status.get(c["status"], 0) + 1
        for i in c["issues"]:
            by_issue[i] = by_issue.get(i, 0) + 1
        cat = r["category_name"] or "?"
        e = cats.setdefault(cat, {"n": 0, "ok": 0, "not_buying": 0, "quarantine": 0, "cash_sell": [],
                                  "voucher_cash": [], "ages": []})
        e["n"] += 1
        e[c["status"]] = e.get(c["status"], 0) + 1
        if float(r["cash_price"] or 0) > 0 and float(r["sell_price"] or 0) > 0:
            e["cash_sell"].append(float(r["cash_price"]) / float(r["sell_price"]))
            if float(r["voucher_price"] or 0) > 0:
                e["voucher_cash"].append(float(r["voucher_price"]) / float(r["cash_price"]))
        a = _age_days(r["last_synced"], now)
        if a is not None:
            e["ages"].append(a)
        key = (cat.lower(), _pc._canon(_pc.cex_box_core(r["box_name"])),
               json.dumps(_pc.cex_box_grade(r["box_name"]), sort_keys=True))
        cores.setdefault(key, []).append(r["box_id"])
    categories = {}
    for cat, e in sorted(cats.items(), key=lambda kv: -kv[1]["n"]):
        cs, vc = e.pop("cash_sell"), e.pop("voucher_cash")
        ages = e.pop("ages")
        e.update({"cash_over_sell_median": round(_median(cs), 3) if cs else None,
                  "voucher_over_cash_median": round(_median(vc), 3) if vc else None,
                  "voucher_over_cash_min": round(min(vc), 3) if vc else None,
                  "uniform_ratio": bool(cs) and len(cs) >= 5 and max(cs) - min(cs) < 0.002,
                  "age_days_max": max(ages) if ages else None})
        categories[cat] = e
    last_full = conn.execute("SELECT MAX(started_at) FROM cex_sync_runs WHERE mode='full' AND status='ok'").fetchone() \
        if _table_exists(conn, "cex_sync_runs") else (None,)
    not_refreshed = 0
    if last_full and last_full[0]:
        cut = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(float(last_full[0])))
        not_refreshed = conn.execute("SELECT COUNT(*) FROM cex_catalog_mirror WHERE last_synced < ?",
                                     (cut,)).fetchone()[0]
    cache = conn.execute("SELECT COUNT(*), MIN(fetched_at), MAX(fetched_at) FROM cex_query_hits").fetchone() \
        if _table_exists(conn, "cex_query_hits") else (0, None, None)
    return {
        "version": INTEL_VERSION, "rows": len(rows), "by_status": by_status, "by_issue": by_issue,
        "duplicates_same_grade": [v for v in cores.values() if len(v) > 1][:20],
        "not_refreshed_by_last_full_sync": not_refreshed,
        "query_cache": {"queries": cache[0], "oldest": cache[1], "newest": cache[2]},
        "categories": categories, "price_sources": price_sources(conn),
    }


def price_sources(conn):
    """6C.3: {categoría: {«campo del efectivo / campo del vale»: fichas}}. «?»: sin origen guardado (fichas anteriores)."""
    if "cash_src" not in {r[1] for r in conn.execute("PRAGMA table_info(cex_catalog_mirror)")}:
        return {}
    out = {}
    for cat, cash_src, voucher_src, n in conn.execute(
            "SELECT category_name, COALESCE(cash_src, '?'), COALESCE(voucher_src, '?'), COUNT(*) FROM cex_catalog_mirror "
            "GROUP BY 1, 2, 3 ORDER BY 1, 4 DESC"):
        out.setdefault(cat or "?", {})[f"{cash_src} / {voucher_src}"] = n
    return out


def _table_exists(conn, name):
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


# --- 2. Cola de productos por catalogar ------------------------------------------------------------------------------
QUEUE_SQL = (
    """CREATE TABLE IF NOT EXISTS catalog_queue (
        key TEXT PRIMARY KEY,
        kind TEXT NOT NULL,
        platform TEXT,
        canonical_id TEXT,
        variant TEXT,
        display TEXT NOT NULL,
        query TEXT,
        reason TEXT,
        occurrences INTEGER NOT NULL DEFAULT 0,
        lots_json TEXT NOT NULL DEFAULT '[]',
        radars_json TEXT NOT NULL DEFAULT '[]',
        priority REAL NOT NULL DEFAULT 0,
        priority_json TEXT,
        status TEXT NOT NULL DEFAULT 'pending',
        attempts INTEGER NOT NULL DEFAULT 0,
        next_attempt_at REAL,
        last_attempt_at REAL,
        last_result TEXT,
        resolved_box_ids TEXT,
        first_seen REAL NOT NULL,
        last_seen REAL NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS idx_catalog_queue_prio ON catalog_queue(status, priority)",
    """CREATE TABLE IF NOT EXISTS catalog_expansion_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts REAL NOT NULL,
        key TEXT NOT NULL,
        query TEXT NOT NULL,
        status TEXT NOT NULL,
        hits INTEGER,
        matched INTEGER,
        error TEXT
    )""",
)
QUEUE_STATUSES = ("pending", "review", "resolved", "negative", "exhausted", "paused", "error", "retired")
MAX_LOTS_KEPT = 50
VALUE_HINT = {"console": 3.0, "game": 1.0, "accessory": 0.5}
MISSING_WEIGHT = {"sin_ficha": 2.0, "variante_sin_ficha": 1.5}


def ensure_queue(conn):
    for sql in QUEUE_SQL:
        conn.execute(sql)
    conn.commit()


def canonical_id(item):
    """Id canónico del juego: el del inventario o, si vino sin él (p. ej. consultas de la visión), el del catálogo."""
    if item.get("category") != "game":
        return None
    cid = (item.get("attributes") or {}).get("canonical_id")
    if cid:
        return cid
    plat = item.get("platform")
    also = {"3ds": ("3ds", "ds"), "switch 2": ("switch 2", "switch")}.get(plat or "", ())
    return _pc.identify(item.get("product") or "", "game", plat, also=also).get("canonical_id")


def queue_key(item):
    """Clave estable del producto: id canónico; consola: plataforma+variante; resto: nombre normalizado."""
    cid = canonical_id(item)
    if cid:
        return f"game:{cid}"
    plat = item.get("platform") or "?"
    if item.get("category") == "console":
        var = _pc.console_variant(plat, item.get("variant") or item.get("product") or "")
        return f"console:{plat}:{_pc._canon(var or '?')}"
    return f"{item.get('category')}:{plat}:{_pc._canon(item.get('product') or '')}"


# 6C.6 · Qué merece una consulta al catálogo. Las piezas que trae la consola (dock, cargador, cables, correas, stylus,
# tarjetas AR, manuales) y los accesorios genéricos o de bajo valor (fundas, bolsas, protectores, grips…, en cualquier
# idioma) no tienen ficha CeX útil ni cambian la valoración del lote: nunca entran en la cola ni se consultan. Un
# accesorio solo se cataloga si `product_catalog.accessory_info` le reconoce valor de reventa propio (mandos oficiales,
# Amiibo, Memory Stick…).
LOW_VALUE_ACCESSORY = re.compile(
    r"\b(fundas?|housses?|custodias?|estuches?|pochettes?|bolsas?|bolsos?|bags?|pouch(?:es)?|covers?|sleeves?|cases?|"
    r"carcasas?|etuis?|taschen?|protector(?:es)?|protections?|cristal templado|screen protector|pellicolas?|grips?|"
    r"correas?|straps?|dragonnes?|cables?|cavos?|cargador(?:es)?|chargers?|chargeurs?|caricabatterie|alimentador|"
    r"adaptador de corriente|dock|base|estacion de acoplamiento|docking|station d accueil|stylus|lapiz|lapices|"
    r"punteros?|tarjetas? ar|ar cards?|cartes? ar|manual(?:es)?|instrucciones|documentos?|documentacion|folletos?|"
    r"cajas? vacias?|soportes?|stands?|pegatinas?|stickers?|skins?)\b")


def worth_cataloging(kind, name="", variant=None, reason=None):
    """¿Arreglaría algo consultar este producto en CeX? Juegos: sí. Consolas: sí, salvo «variante sin ficha» sin variante
    (las fichas de la plataforma existen; lo que falta es saber cuál es, y eso no lo arregla una consulta genérica).
    Accesorios: solo los de valor propio y nunca las piezas incluidas ni los genéricos de `LOW_VALUE_ACCESSORY`."""
    if kind == "game":
        return True
    if kind == "console":
        return bool(variant) or reason != "variante_sin_ficha"
    if kind == "accessory":
        if LOW_VALUE_ACCESSORY.search(_pc._canon(name or "")):
            return False
        return bool(_pc.accessory_info(name or "").get("value"))
    return False


def missing_reason(valuation, item):
    """Por qué falta la ficha y si catalogar lo arreglaría. None: no es un problema de catálogo."""
    if (valuation or {}).get("status") not in ("unknown",) or item.get("counts_as") != "standalone":
        return None
    reason = _missing_reason(valuation, item)
    if reason is None:
        return None
    variant = _pc.console_variant(item.get("platform"), item.get("variant") or item.get("product") or "") \
        if item.get("category") == "console" else None
    if not worth_cataloging(item.get("category"), item.get("product"), variant, reason):
        return None   # 6C.6: pieza incluida, accesorio de bajo valor o consola sin variante que fijar
    return reason


def _missing_reason(valuation, item):
    unc = " ".join(item.get("uncertainty") or [])
    if "solo_franquicia" in unc or item.get("identification") == "unknown" or item.get("digital"):
        return None   # falta identificar el artículo, no catalogarlo
    rej = [r.get("reason", "") for r in (valuation or {}).get("rejected") or []]
    if any(r.startswith("cotizacion_anomala") for r in rej):
        return None   # la ficha existe pero está en cuarentena: no se arregla pidiendo más
    if any(r == "variante_incompatible" for r in rej):
        return "variante_sin_ficha"
    return "sin_ficha"


def build_query(item):
    """Texto de búsqueda para CeX: nombre canónico + plataforma (lo que escribiría una persona en la web)."""
    g = _pc.GAME_BY_ID.get(canonical_id(item) or "")
    plat = item.get("platform")
    if not plat:
        return None   # sin plataforma no hay consulta fiable: queda en la cola para revisión
    if g:
        return _with_platform(g.display, g.platform)
    if item.get("category") == "console":
        var = _pc.console_variant(plat, item.get("variant") or item.get("product") or "")
        if not var:
            return None   # variante desconocida: una consulta genérica no la fija
        name = _pc.console_name(plat) or item.get("product") or ""
        if var.lower() not in name.lower():
            return f"{var if var.lower().startswith(('new', 'nintendo')) else name + ' ' + var} Consola".strip()
        return f"{name} Consola".strip()
    return _with_platform(item.get("product") or "", plat)


def _with_platform(name, plat):
    short = _pc.PLATFORM_DISPLAY.get(plat, plat).split(" ", 1)[-1]
    words = _pc._canon(name)
    named = _pc.platforms_in(name)
    if plat in named or _pc._canon(short) in words:
        return name.strip()
    return f"{name.strip()} {short}".strip()


def priority_of(entry, active_radars, paused_platforms=("ps5",)):
    """Prioridad explicable (más alta = antes). Devuelve (puntuación, componentes)."""
    comp = {
        "frecuencia": round(2.0 * math.log2(1 + entry["occurrences"]), 2),
        "lotes": round(1.5 * math.log2(1 + len(entry["lots"])), 2),
        "radares_activos": 2.0 * len([r for r in entry["radars"] if r in active_radars]),
        "plataforma_prioritaria": 3.0 if entry["platform"] in _pc.PRIORITY_PLATFORMS else 0.0,
        "pokemon": 2.0 if str(entry.get("canonical_id") or "").startswith("pkmn-") else 0.0,
        "utilidad": VALUE_HINT.get(entry["kind"], 0.5),
        "falta_ref": MISSING_WEIGHT.get(entry["reason"], 1.0),
        "resoluble": 2.0 if entry.get("canonical_id") or (entry["kind"] == "console" and entry.get("variant"))
        else 1.0 if entry.get("query")
        else 0.0,
    }
    score = round(sum(comp.values()), 2)
    if entry["platform"] in paused_platforms or not any(r in active_radars for r in entry["radars"]):
        comp["pausado"] = True
    return score, comp


def _display(item):
    g = _pc.GAME_BY_ID.get(canonical_id(item) or "")
    return g.display if g else (item.get("product") or "")


def collect_missing(evaluations):
    """Agrupa los artículos sin ficha de una lista de evaluaciones (`bundle_engine.evaluate`). Sin BD."""
    agg = {}
    for ev in evaluations:
        items = {it["uid"]: it for it in ev["inventory"]["items"]}
        lot = f"{ev['listing'].get('platform')}:{ev['listing'].get('item_id')}"
        radar = ev["listing"].get("radar_id") or ""
        for v in ev["valuations"]:
            it = items.get(v["uid"])
            if not it:
                continue
            reason = missing_reason(v, it)
            if not reason:
                continue
            k = queue_key(it)
            e = agg.setdefault(k, {"key": k, "kind": it["category"], "platform": it.get("platform"),
                                   "canonical_id": canonical_id(it),
                                   "variant": _pc.console_variant(it.get("platform"), it.get("variant") or
                                                                  it.get("product") or "")
                                   if it["category"] == "console" else None,
                                   "display": _display(it), "query": build_query(it), "reason": reason,
                                   "occurrences": 0, "lots": [], "radars": []})
            e["occurrences"] += max(1, int(it.get("quantity") or 1))
            if lot not in e["lots"]:
                e["lots"].append(lot)
            if radar and radar not in e["radars"]:
                e["radars"].append(radar)
    return list(agg.values())


def enqueue(conn, entries, active_radars, now=None):
    """Suma las entradas a la cola (deduplicada por clave) y recalcula su prioridad. Devuelve (nuevas, actualizadas).
    Nunca reabre lo resuelto ni acorta una espera de la caché negativa. 6C.2: un lote que ya contó para un producto no
    vuelve a sumar (una rebaja u otro radar lo evalúan otra vez), y la lectura y la escritura van en una transacción
    inmediata porque los dos escáneres llenan la misma cola."""
    now = now or time.time()
    ensure_queue(conn)
    conn.execute("BEGIN IMMEDIATE")
    try:
        counts = _enqueue_rows(conn, entries, active_radars, now)
        conn.commit()
        return counts
    except BaseException:
        conn.rollback()
        raise


def _enqueue_rows(conn, entries, active_radars, now):
    new = upd = 0
    for e in entries:
        row = conn.execute("SELECT occurrences, lots_json, radars_json, status FROM catalog_queue WHERE key=?",
                           (e["key"],)).fetchone()
        if row:
            known = json.loads(row[1] or "[]")
            lots = list(dict.fromkeys(known + e["lots"]))[-MAX_LOTS_KEPT:]
            radars = sorted(set(json.loads(row[2] or "[]")) | set(e["radars"]))
            repeated = bool(e["lots"]) and set(e["lots"]) <= set(known)
            merged = dict(e, occurrences=int(row[0]) + (0 if repeated else e["occurrences"]), lots=lots, radars=radars)
        else:
            merged = dict(e, lots=e["lots"][-MAX_LOTS_KEPT:], radars=sorted(set(e["radars"])))
        score, comp = priority_of(merged, active_radars)
        status = "paused" if comp.get("pausado") else ("pending" if e.get("query") else "review")
        if row:
            conn.execute("UPDATE catalog_queue SET occurrences=?, lots_json=?, radars_json=?, priority=?, "
                         "priority_json=?, last_seen=?, status=CASE WHEN status IN ('pending','paused','review') THEN ? "
                         "ELSE status END WHERE key=?",
                         (merged["occurrences"], json.dumps(merged["lots"]), json.dumps(merged["radars"]), score,
                          json.dumps(comp, ensure_ascii=False), now, status, e["key"]))
            upd += 1
        else:
            conn.execute("INSERT INTO catalog_queue (key, kind, platform, canonical_id, variant, display, query, "
                         "reason, occurrences, lots_json, radars_json, priority, priority_json, status, first_seen, "
                         "last_seen) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                         (e["key"], e["kind"], e["platform"], e["canonical_id"], e["variant"], e["display"],
                          e["query"], e["reason"], merged["occurrences"], json.dumps(merged["lots"]),
                          json.dumps(merged["radars"]), score, json.dumps(comp, ensure_ascii=False), status, now,
                          now))
            new += 1
    return new, upd


# --- 3. Ampliación selectiva (apagada si falta en la configuración) ------------------------------------------------
EXPANSION_DEFAULTS = {
    "enabled": False,
    "max_queries_per_run": 5,        # solo en sincronizaciones completas (cada 12 h): como mucho +10 consultas al día
    "max_queries_per_day": 10,
    "min_priority": 8.0,
    "retry_backoff_hours": [24, 72, 168],   # caché negativa: tras el último, «exhausted» (solo a mano)
    "refresh_after_days": 6,         # una ficha resuelta se vuelve a pedir antes de que la purga del espejo (7 d) la borre
    "refresh_only_if_seen_days": 14,  # ... pero solo si el producto sigue apareciendo en lotes
}


def expansion_policy(config):
    raw = (config or {}).get("cex_catalog_expansion") or {}
    pol = dict(EXPANSION_DEFAULTS)
    pol.update({k: v for k, v in raw.items() if k in EXPANSION_DEFAULTS})
    pol["enabled"] = raw.get("enabled") is True
    return pol


def plan_expansion(conn, config, now=None, exclude=()):
    """Consultas extra para la próxima sincronización completa: [(key, query)]. Apagada: []. Sin red.
    6C.6: las entradas que ya no merecen una consulta (`worth_cataloging`) se saltan aunque sigan en la cola."""
    pol = expansion_policy(config)
    if not pol["enabled"] or not _table_exists(conn, "catalog_queue"):
        return []
    now = now or time.time()
    used = conn.execute("SELECT COUNT(*) FROM catalog_expansion_log WHERE ts >= ?", (now - 86400,)).fetchone()[0]
    budget = max(0, min(int(pol["max_queries_per_run"]), int(pol["max_queries_per_day"]) - used))
    if not budget:
        return []
    refresh_cut = now - float(pol["refresh_after_days"]) * 86400
    seen_cut = now - float(pol["refresh_only_if_seen_days"]) * 86400
    rows = conn.execute(
        "SELECT key, query, kind, display, variant, reason FROM catalog_queue WHERE priority >= ? AND query IS NOT NULL "
        "AND query != '' AND ("
        " (status = 'pending') OR (status IN ('negative','error') AND COALESCE(next_attempt_at,0) <= ?)"
        " OR (status = 'resolved' AND COALESCE(last_attempt_at,0) <= ? AND last_seen >= ?))"
        " ORDER BY status = 'resolved', priority DESC, first_seen LIMIT ?",
        (float(pol["min_priority"]), now, refresh_cut, seen_cut, budget * 4)).fetchall()
    # una consulta maestra ya se pide en cada completa: repetirla no trae nada nuevo
    seen, out = {_pc._canon(q) for q in exclude}, []
    for key, q, kind, display, variant, reason in rows:
        if not worth_cataloging(kind, display, variant, reason):
            continue
        qn = _pc._canon(q)
        if qn not in seen:   # dos productos con la misma consulta: una sola petición
            seen.add(qn)
            out.append((key, q))
        if len(out) >= budget:
            break
    return out


def _hit_matches(entry, box):
    plat, kind = category_parts(box.get("category"))
    if entry["kind"] == "game":
        return kind == "juegos" and _pc.match_cex_box(entry["canonical_id"], box.get("box_name"), plat)
    if entry["kind"] == "console":
        if kind != "consolas" or plat != entry["platform"]:
            return False
        bv = _pc.cex_box_variant(plat, box.get("box_name"))
        return not entry.get("variant") or bv is None or _pc._canon(bv) == _pc._canon(entry["variant"])
    return False


def record_expansion(conn, key, query, rows, error="", now=None, config=None):
    """Resultado de una consulta de ampliación: filas del analizador (box_id, name, category, cash, voucher, sell, …)
    o None si falló. Actualiza la cola (resuelto / caché negativa / error con espera) y el registro. Devuelve las
    filas que encajan con el producto: las únicas que pasan al espejo (6C.6; antes se guardaban todas y una consulta
    negativa llenaba `cex_catalog_mirror` de fichas ajenas, como «Móviles Accesorios»)."""
    now = now or time.time()
    pol = expansion_policy(config)
    e = conn.execute("SELECT kind, platform, canonical_id, variant, attempts FROM catalog_queue WHERE key=?",
                     (key,)).fetchone()
    if e is None:
        return []
    entry = {"kind": e[0], "platform": e[1], "canonical_id": e[2], "variant": e[3]}
    attempts = int(e[4] or 0) + 1
    backoff = list(pol["retry_backoff_hours"]) or [24]
    matched = []
    if rows is None:
        status, result = "error", f"error:{error}"[:120]
    else:
        matched = [r for r in rows if _hit_matches(entry, {"box_name": r[1], "category": r[2]}) and
                   not price_issue(r[3], r[4], r[5])]
        status, result = ("resolved", f"{len(matched)} fichas") if matched else ("negative", f"0/{len(rows)}")
    if status == "resolved":
        nxt = None
        attempts = 0
    elif attempts > len(backoff):
        status, nxt = "exhausted", None
    else:
        nxt = now + float(backoff[min(attempts, len(backoff)) - 1]) * 3600
    conn.execute("UPDATE catalog_queue SET status=?, attempts=?, next_attempt_at=?, last_attempt_at=?, last_result=?,"
                 " resolved_box_ids=COALESCE(?, resolved_box_ids) WHERE key=?",
                 (status, attempts, nxt, now, result,
                  json.dumps([r[0] for r in matched]) if matched else None, key))
    conn.execute("INSERT INTO catalog_expansion_log (ts, key, query, status, hits, matched, error) "
                 "VALUES (?,?,?,?,?,?,?)", (now, key, query, status, None if rows is None else len(rows),
                                            len(matched), error or None))
    return matched


def run_expansion(conn, config, fetch, now=None, exclude=()):
    """Para `sync_cex_catalog_mirror` (solo completas): pide las consultas planificadas con `fetch(query)` →
    (filas, error), sin transacción abierta durante la red, y devuelve las filas para el espejo: SOLO las que encajan
    con el producto y la categoría (mismo criterio que decide «resuelto» o «negativo»); una consulta negativa no escribe
    nada. Apagada: []."""
    plan = plan_expansion(conn, config, now, exclude)
    out = []
    for key, q in plan:
        rows, err = fetch(q)
        matched = record_expansion(conn, key, q, rows, err, now=now, config=config)
        conn.commit()
        out.extend(matched or [])
    return out


def retire_unworthy(conn, apply=False, now=None):
    """6C.6 · Entradas de la cola que ya no merecen consulta (`worth_cataloging`): piezas incluidas, accesorios de bajo
    valor y consolas «variante sin ficha» sin variante. Devuelve [(key, display, status)]. Con `apply=False` (por
    defecto) solo las lista; con `apply=True` las marca `retired` (no se borra nada: el historial y los lotes siguen) en
    una transacción. `plan_expansion` ya las salta sin esto: retirarlas solo limpia la cola. Ejecutarlo en producción
    es decisión del propietario (p. ej. `tools/run_isolated.sh` sobre la copia para ver la lista antes)."""
    if not _table_exists(conn, "catalog_queue"):
        return []
    rows = conn.execute("SELECT key, kind, display, variant, reason, status FROM catalog_queue "
                        "WHERE status != 'retired' ORDER BY priority DESC").fetchall()
    out = [(k, d, st) for k, kind, d, v, r, st in rows if not worth_cataloging(kind, d, v, r)]
    if apply and out:
        with conn:
            conn.executemany("UPDATE catalog_queue SET status='retired', next_attempt_at=NULL, last_result=? "
                             "WHERE key=?", [(f"retirado:{INTEL_VERSION}", k) for k, _d, _s in out])
    return out


def queue_summary(conn):
    if not _table_exists(conn, "catalog_queue"):
        return {}
    by = {}
    for kind, plat, status, n, occ in conn.execute(
            "SELECT kind, platform, status, COUNT(*), SUM(occurrences) FROM catalog_queue "
            "GROUP BY kind, platform, status"):
        by.setdefault(status, []).append({"kind": kind, "platform": plat, "products": n, "occurrences": occ})
    top = [dict(zip(("key", "display", "query", "priority", "occurrences", "lots", "radars", "reason", "status"),
                    (r[0], r[1], r[2], r[3], r[4], len(json.loads(r[5])), json.loads(r[6]), r[7], r[8])))
           for r in conn.execute("SELECT key, display, query, priority, occurrences, lots_json, radars_json, reason, "
                                 "status FROM catalog_queue ORDER BY status != 'pending', priority DESC LIMIT 25")]
    return {"by_status": by, "top": top}
