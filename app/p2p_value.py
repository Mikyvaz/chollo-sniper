# -*- coding: utf-8 -*-
"""6B.4 · Referencias P2P (Wallapop/Vinted) solo con datos locales.

Cada precio es una OBSERVACIÓN con su tipo de evidencia, nunca un hecho de mercado por sí solo:

- own_sale       venta propia confirmada (`deals` con estado sold y precio de venta).
- external_sale  anuncio que la plataforma marcó como vendido (`alert_outcomes.final_status = 'sold'`): hubo venta,
                 pero el precio es el último anunciado, no el de la transacción (calidad `precio_anunciado`).
- listed         precio anunciado (`market_seen_items`): orienta el escenario esperado, no es una venta.
- estimate       hipótesis declarada (del propietario o de un test); solo entra en el optimista.
- disappeared    anuncio que dejó de estar sin marca de venta (`gone`): señal de liquidez, NUNCA precio de venta.
- unknown_price  anuncio sin precio útil.

Un anuncio de lote no da precio a sus componentes: se descarta (y se cuenta) en vez de repartir su total.
Agregación robusta por producto canónico (+ edición, completitud y estado): mediana, cuartiles, tamaño, edad,
dispersión, atípicos y confianza. Con poca evidencia el resultado es «insufficient» y el valor queda desconocido.
"""
import json
import re
import time
from dataclasses import asdict, dataclass, field

import product_catalog as _pc

P2P_VERSION = "p2p-2026.12.13.1"

OWN_SALE, EXTERNAL_SALE, LISTED, ESTIMATE, DISAPPEARED, UNKNOWN_PRICE = (
    "own_sale", "external_sale", "listed", "estimate", "disappeared", "unknown_price")
EVIDENCE_TYPES = (OWN_SALE, EXTERNAL_SALE, LISTED, ESTIMATE, DISAPPEARED, UNKNOWN_PRICE)
SALE_TYPES = (OWN_SALE, EXTERNAL_SALE)
PRICED_TYPES = (OWN_SALE, EXTERNAL_SALE, LISTED, ESTIMATE)

AGG_DEFAULTS = {
    "min_sales": 3,              # ventas para una referencia «sold»
    "min_listed": 4,             # anuncios para una referencia «listed»
    "max_age_days": 180,
    "outlier_mad_k": 3.5,
    "max_dispersion_listed": 0.6,  # (p75-p25)/mediana: por encima, los anuncios no orientan nada
    "external_sale_factor": 0.95,  # vendido al precio anunciado o algo menos (regateo): hipótesis declarada
}

_LOT_RE = re.compile(r"\b(lote|lotes|pack|packs|bundle|coleccion|colleccion|varios|juegos|games|giochi|jeux|consolas|"
                     r"x ?[2-9]|[2-9] ?x|[2-9] (?:juegos|games|mandos))\b|\+|&| y (?:juegos?|mandos?|accesorios)\b")
_CONSOLE_WORDS = re.compile(r"\b(consola|console|konsole|portatil|handheld)\b")
_ACCESSORY_RE = re.compile(r"\b(funda|carcasa|cargador|mando|mandos|cable|protector|stylus|lapiz|soporte|bolsa|"
                           r"tarjeta|memory|memoria|adaptador|dock|base)\b")
_SEALED = re.compile(r"\b(precintad[oa]s?|sealed|nuevo sin abrir|sin abrir)\b")
_CIB = re.compile(r"\b(completo|cib|caja y manual|con caja|en caja|boxed)\b")
_LOOSE = re.compile(r"\b(suelto|loose|solo cartucho|cartucho solo|sin caja|solo el cartucho|solo juego)\b")
_PLACEHOLDER = (0.0, 1.0, 999.0, 9999.0)


@dataclass
class Observation:
    product_key: str
    category: str                 # game | console
    platform: str
    evidence_type: str
    source: str                   # wallapop | vinted | own | owner | test
    observed_at: str              # «AAAA-MM-DD hh:mm:ss» (UTC)
    price: float = None
    canonical_id: str = None
    variant: str = None
    edition: str = "standard"     # standard | special
    condition: str = "unknown"    # unknown | working_claimed | defect_claimed | broken_confirmed
    completeness: str = "unknown"  # unknown | loose | cib | sealed
    reference_id: str = ""
    data_quality: list = field(default_factory=list)

    def to_dict(self):
        return asdict(self)


def classify_title(title, platform_hint=None):
    """Producto canónico de un anuncio de UN artículo, o {"skip": motivo}. Sin plataforma no hay identidad."""
    t = _pc._canon(title)
    if not t:
        return {"skip": "sin_titulo"}
    if _LOT_RE.search(t):
        return {"skip": "lote"}
    plats = _pc.platforms_in(title)
    plat = plats[0] if plats else platform_hint
    if not plat:
        return {"skip": "sin_plataforma"}
    sig = _pc.identify(title, "game", plat)
    for k, why in (("reproduction", "reproduccion"), ("flashcart", "flashcart"), ("multicart", "multicart"),
                   ("empty_box", "caja_vacia"), ("digital", "digital")):
        if sig.get(k):
            return {"skip": why}
    base = {"platform": plat, "edition": "special" if sig.get("edition") else "standard",
            "condition": _pc.condition_state(title),
            "completeness": "sealed" if _SEALED.search(t) else "cib" if _CIB.search(t) else
            "loose" if _LOOSE.search(t) else "unknown"}
    if sig.get("canonical_id"):
        if len({x[0] for x in _pc.find_titles(title, plat)}) > 1:
            return {"skip": "lote"}           # dos títulos sin palabra de lote: sigue siendo un lote
        if _CONSOLE_WORDS.search(t):
            return {"skip": "lote"}          # consola + juego: un lote, no el juego
        g = _pc.GAME_BY_ID[sig["canonical_id"]]
        return dict(base, product_key=f"game:{g.id}", category="game", canonical_id=g.id, platform=g.platform)
    if sig.get("franchise_only") or sig.get("ambiguous_ids"):
        return {"skip": "juego_sin_identificar"}
    if _ACCESSORY_RE.search(t) and not _CONSOLE_WORDS.search(t):
        return {"skip": "accesorio"}
    var = _pc.console_variant(plat, title)
    if var and not _ACCESSORY_RE.search(t):
        return dict(base, product_key=f"console:{plat}:{_pc._canon(var)}", category="console", variant=var)
    return {"skip": "sin_producto"}


def _iso(ts):
    if ts is None:
        return ""
    if isinstance(ts, (int, float)):
        return time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(float(ts)))
    return str(ts)[:19].replace("T", " ")


def _epoch(x):
    """Epoch de un número o de un texto «AAAA-MM-DD hh:mm:ss» (UTC); TypeError/ValueError si no se puede."""
    if isinstance(x, (int, float)):
        return float(x)
    import calendar
    return float(calendar.timegm(time.strptime(str(x)[:19].replace("T", " "), "%Y-%m-%d %H:%M:%S")))


def _age_days(iso, now):
    try:
        return (now - _epoch(iso)) / 86400.0
    except (ValueError, OverflowError, TypeError):
        return None


def _obs(cls, evidence, source, at, price, ref, quality=()):
    price = float(price) if price not in (None, "") else None
    q = list(quality)
    if evidence in PRICED_TYPES and (price is None or price in _PLACEHOLDER):
        evidence, price = UNKNOWN_PRICE, None
        q.append("precio_inutil")
    return Observation(cls["product_key"], cls["category"], cls["platform"], evidence, source, _iso(at), price,
                       canonical_id=cls.get("canonical_id"), variant=cls.get("variant"), edition=cls["edition"],
                       condition=cls["condition"], completeness=cls["completeness"], reference_id=ref,
                       data_quality=q)


def observations_from_db(conn, since_days=180, now=None, stats=None):
    """Observaciones de la BD (solo lectura). `stats` (dict) recibe los descartes por motivo y fuente."""
    now = now or time.time()
    stats = stats if stats is not None else {}
    cut = _iso(now - since_days * 86400)
    out, outcome_refs = [], set()

    def skip(src, why):
        stats[f"{src}:{why}"] = stats.get(f"{src}:{why}", 0) + 1

    for deal_id, plat, item_id, title, sold, sold_at, status in conn.execute(
            "SELECT deal_id, platform, item_id, title, sold_price, sold_at, status FROM deals "
            "WHERE status = 'sold' AND sold_price > 0"):
        c = classify_title(title)
        if "skip" in c:
            skip("own", c["skip"])
            continue
        out.append(_obs(c, OWN_SALE, "own", sold_at, sold, f"deal:{deal_id}", ["venta_confirmada_por_el_propietario"]))
    for plat, item_id, title, final, last_price, unavailable, published, radar in conn.execute(
            "SELECT o.platform, o.item_id, d.title, o.final_status, o.last_price, o.first_unavailable_at, "
            "COALESCE(o.published_at, o.alert_at), d.radar_id FROM alert_outcomes o JOIN deals d ON d.deal_id = o.deal_id "
            "WHERE o.final_status IN ('sold', 'gone')"):
        outcome_refs.add((plat, str(item_id)))
        c = classify_title(title)
        if "skip" in c:
            skip("outcome", c["skip"])
            continue
        if final == "sold":
            out.append(_obs(c, EXTERNAL_SALE, str(plat).lower(), unavailable, last_price, f"{plat}:{item_id}",
                            ["precio_anunciado", "venta_marcada_por_la_plataforma"]))
        else:
            o = _obs(c, DISAPPEARED, str(plat).lower(), unavailable, None, f"{plat}:{item_id}",
                     ["sin_marca_de_venta"])
            days = None
            if published and unavailable:
                try:
                    days = round((_epoch(unavailable) - _epoch(published)) / 86400.0, 1)
                except (TypeError, ValueError):
                    days = None
            if days is not None and days >= 0:
                o.data_quality.append(f"dias_publicado:{days}")
            out.append(o)
    for plat, item_id, title, price, seen_at, state in conn.execute(
            "SELECT platform, item_id, title, price, seen_at, state FROM market_seen_items "
            "WHERE platform IN ('WALLAPOP', 'VINTED') AND seen_at >= ?", (cut,)):
        if (plat, str(item_id)) in outcome_refs:
            skip("listed", "ya_en_resultados")   # el mismo anuncio no cuenta dos veces
            continue
        c = classify_title(title)
        if "skip" in c:
            skip("listed", c["skip"])
            continue
        out.append(_obs(c, LISTED, str(plat).lower(), seen_at, price, f"{plat}:{item_id}",
                        ["reservado"] if state == "reserved" else []))
    return out


# --- Agregación ----------------------------------------------------------------------------------------------------
def _quantile(xs, p):
    if not xs:
        return None
    xs = sorted(xs)
    k = (len(xs) - 1) * p
    lo = int(k)
    hi = min(lo + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def robust_stats(prices, k=3.5):
    """Mediana, cuartiles y atípicos (MAD; con MAD 0, fuera de ±50 % de la mediana)."""
    xs = [float(p) for p in prices if p is not None and float(p) > 0]
    if not xs:
        return {"n": 0, "n_outliers": 0}
    med = _quantile(xs, 0.5)
    mad = _quantile([abs(x - med) for x in xs], 0.5)
    lim = k * 1.4826 * mad if mad else 0.5 * med
    keep = [x for x in xs if abs(x - med) <= lim and med / 4 <= x <= med * 4]
    if not keep:
        keep = xs
    med = _quantile(keep, 0.5)
    p25, p75 = _quantile(keep, 0.25), _quantile(keep, 0.75)
    return {"n": len(keep), "n_outliers": len(xs) - len(keep), "median": round(med, 2), "p25": round(p25, 2),
            "p75": round(p75, 2), "min": round(min(keep), 2), "max": round(max(keep), 2),
            "dispersion": round((p75 - p25) / med, 3) if med else None}


def aggregate(observations, now=None, policy=None, cap=None):
    """Referencia P2P de un conjunto homogéneo de observaciones (mismo producto, edición, completitud y estado)."""
    pol = dict(AGG_DEFAULTS)
    pol.update(policy or {})
    now = now or time.time()
    fresh = [o for o in observations if (_age_days(o.observed_at, now) or 0) <= pol["max_age_days"]]
    by = {t: [o for o in fresh if o.evidence_type == t] for t in EVIDENCE_TYPES}
    ext_f = float(pol["external_sale_factor"])
    sale_prices = [o.price for o in by[OWN_SALE]] + [o.price * ext_f for o in by[EXTERNAL_SALE] if o.price]
    sold = robust_stats(sale_prices, pol["outlier_mad_k"])
    listed = robust_stats([o.price for o in by[LISTED]], pol["outlier_mad_k"])
    ages = [a for a in (_age_days(o.observed_at, now) for o in fresh if o.evidence_type in PRICED_TYPES)
            if a is not None]
    gone_days = [float(q.split(":", 1)[1]) for o in by[DISAPPEARED] for q in o.data_quality
                 if q.startswith("dias_publicado:")]
    res = {
        "n_by_type": {t: len(v) for t, v in by.items() if v},
        "sold": sold, "listed": listed,
        "age_days_median": round(_quantile(ages, 0.5), 1) if ages else None,
        "age_days_max": round(max(ages), 1) if ages else None,
        "liquidity": {
            "sales_seen": len(by[OWN_SALE]) + len(by[EXTERNAL_SALE]),
            "disappeared_without_sale_mark": len(by[DISAPPEARED]),
            "days_listed_until_gone_median": round(_quantile(gone_days, 0.5), 1) if gone_days else None,
            "note": "desaparecido no es vendido; sin ventas propias fechadas no se estima plazo de venta",
        },
        "uncertainty": [],
    }
    if sold["n"] >= pol["min_sales"]:
        res.update(kind="sold", low=sold["p25"], mid=sold["median"], high=sold["p75"], n=sold["n"])
        disp = sold["dispersion"] or 0
        res["confidence"] = "high" if sold["n"] >= 5 and disp <= 0.35 else "medium" if disp <= 0.5 else "low"
        if disp > 0.5:
            res["uncertainty"].append(f"ventas_dispersas:{disp}")
        if by[EXTERNAL_SALE] and not by[OWN_SALE]:
            res["uncertainty"].append("ventas_al_precio_anunciado")
    elif listed["n"] >= pol["min_listed"] and (listed["dispersion"] or 0) <= pol["max_dispersion_listed"]:
        res.update(kind="listed", low=listed["p25"], mid=listed["median"], high=listed["p75"], n=listed["n"])
        res["confidence"] = "medium" if listed["n"] >= 10 and (listed["dispersion"] or 0) <= 0.35 else "low"
        res["uncertainty"].append("solo_precios_anunciados")
    else:
        res.update(kind=None, low=None, mid=None, high=None, n=0, confidence="unknown")
        if listed["n"] >= pol["min_listed"]:
            res["uncertainty"].append(f"dispersion_alta:{listed['dispersion']}")
        else:
            res["uncertainty"].append(f"evidencia_insuficiente:{sold['n']}_ventas_{listed['n']}_anuncios")
    if res["kind"] and cap and res["high"] is not None and res["high"] >= 0.8 * float(cap):
        # las búsquedas solo traen anuncios por debajo del tope del radar: lo caro no se ve (sesgo a la baja)
        res["uncertainty"].append(f"precios_truncados_por_tope:{cap}")
        res["confidence"] = "low"
    res["status"] = "ok" if res["kind"] else "insufficient"
    return res


# --- Índice y adaptador al motor de lotes -------------------------------------------------------------------------------
def item_profile(item):
    """(clave, edición, completitud, estado) de un BundleItem o dict de inventario."""
    g = item if isinstance(item, dict) else item.__dict__
    cat, plat = g.get("category"), g.get("platform")
    attrs = g.get("attributes") or {}
    key = None
    if cat == "game":
        cid = attrs.get("canonical_id")
        if not cid and plat:
            also = {"3ds": ("3ds", "ds"), "switch 2": ("switch 2", "switch")}.get(plat, ())
            cid = _pc.identify(g.get("product") or "", "game", plat, also=also).get("canonical_id")
        key = f"game:{cid}" if cid else None
    elif cat == "console" and plat:
        var = _pc.console_variant(plat, g.get("variant") or "") or _pc.console_variant(plat, g.get("product") or "")
        key = f"console:{plat}:{_pc._canon(var)}" if var else None
    pk = g.get("packaging") or {}
    comp = "cib" if pk.get("box") and pk.get("manual") else "loose" if pk.get("box") is False else "unknown"
    cond = str(g.get("condition") or "")
    state = "defect_claimed" if re.search(r"defect|averi|rot|no funciona", cond) else "ok"
    edition = "special" if g.get("edition") else "standard"
    return key, edition, comp, state


class P2PIndex:
    """Observaciones agrupadas por producto (en memoria: ~100 B por observación)."""

    def __init__(self, observations, now=None, policy=None, caps=None):
        self.now = now or time.time()
        self.policy = policy
        self.caps = caps or {}   # {plataforma: tope de búsqueda más alto entre los radares que la cubren}
        self.by_key = {}
        for o in observations:
            self.by_key.setdefault(o.product_key, []).append(o)

    def reference(self, item):
        key, edition, comp, state = item_profile(item)
        if not key:
            return None, "sin_clave_de_producto"
        obs = self.by_key.get(key) or []
        if not obs:
            return None, "sin_observaciones"
        if state != "ok":
            return None, "estado_con_defecto_sin_referencia"   # un precio de algo que funciona no vale
        same = [o for o in obs if o.edition == edition and o.condition not in ("defect_claimed", "broken_confirmed")
                and o.completeness != "sealed"]
        if comp != "unknown":   # completitud conocida: solo la misma (o desconocida, que suele ser la habitual)
            same = [o for o in same if o.completeness in (comp, "unknown")]
        ref = aggregate(same, now=self.now, policy=self.policy, cap=self.caps.get(obs[0].platform))
        ref.update(product_key=key, edition=edition, completeness=comp)
        return ref, None

    def quotes(self, item):
        """[PriceQuote] para `bundle_engine.value_item` (vacía si la evidencia no basta)."""
        import bundle_engine as be   # diferido: este módulo no depende del motor
        ref, _why = self.reference(item)
        if not ref or ref["status"] != "ok":
            return []
        g = item if isinstance(item, dict) else item.__dict__
        return [be.PriceQuote(f"p2p_local_{ref['kind']}", ref["kind"], g.get("category"), platform=g.get("platform"),
                              p2p_low=ref["low"], p2p_mid=ref["mid"], p2p_high=ref["high"], n=ref["n"],
                              as_of=_iso(self.now), ref={"p2p_key": ref["product_key"], "n_by_type": ref["n_by_type"],
                                                         "confidence": ref["confidence"],
                                                         "liquidity": ref["liquidity"]},
                              variant_match="exact", note=";".join(ref["uncertainty"]))]


# --- Persistencia (aditiva; solo la usan las herramientas, ningún servicio) -------------------------------------------
OBS_SQL = (
    """CREATE TABLE IF NOT EXISTS p2p_observations (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        product_key TEXT NOT NULL, canonical_id TEXT, category TEXT, platform TEXT, variant TEXT, edition TEXT,
        condition TEXT, completeness TEXT, source TEXT NOT NULL, observed_at TEXT, price REAL,
        evidence_type TEXT NOT NULL, reference_id TEXT NOT NULL, data_quality TEXT, version TEXT,
        UNIQUE(source, reference_id, evidence_type))""",
    "CREATE INDEX IF NOT EXISTS idx_p2p_obs_key ON p2p_observations(product_key, evidence_type, observed_at)",
)


def save_observations(conn, observations):
    for s in OBS_SQL:
        conn.execute(s)
    n = 0
    for o in observations:
        conn.execute("INSERT OR REPLACE INTO p2p_observations (product_key, canonical_id, category, platform, variant, "
                     "edition, condition, completeness, source, observed_at, price, evidence_type, reference_id, "
                     "data_quality, version) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (o.product_key, o.canonical_id, o.category, o.platform, o.variant, o.edition, o.condition,
                      o.completeness, o.source, o.observed_at, o.price, o.evidence_type, o.reference_id,
                      json.dumps(o.data_quality, ensure_ascii=False), P2P_VERSION))
        n += 1
    conn.commit()
    return n


def coverage(index, keys=None):
    """Por plataforma: productos con referencia sold/listed/insuficiente (para el informe)."""
    out = {}
    for key, obs in index.by_key.items():
        if keys is not None and key not in keys:
            continue
        plat = obs[0].platform
        ref = aggregate([o for o in obs if o.edition == "standard" and o.condition not in
                         ("defect_claimed", "broken_confirmed") and o.completeness != "sealed"], now=index.now,
                        policy=index.policy, cap=index.caps.get(plat))
        e = out.setdefault(plat, {"products": 0, "sold": 0, "listed": 0, "insufficient": 0, "truncated": 0,
                                  "low_confidence": 0})
        e["products"] += 1
        e[ref["kind"] or "insufficient"] += 1
        e["truncated"] += any(u.startswith("precios_truncados") for u in ref["uncertainty"])
        e["low_confidence"] += ref["confidence"] == "low"
    return out


# Plataformas que cubre cada radar con búsquedas propias (además de RADAR_EXTRAS_PLATFORM del motor de lotes).
RADAR_PLATFORMS = {"new_3ds_family": ("3ds", "ds"), "switch_oled": ("switch",), "switch_std_lite": ("switch",),
                   "switch2_consoles": ("switch 2", "switch"), "ps_vita": ("ps vita",), "psp_consoles": ("psp",),
                   "ps5_consoles_gta6": ("ps5",), "pokemon_ds_gba": ("ds", "gba", "game boy", "game boy color"),
                   "retro_handhelds": ("game boy", "game boy color", "gba", "ds")}


def platform_caps(targets):
    """{plataforma: tope más alto entre los radares activos que la buscan}: por encima, el anuncio no se vio."""
    caps = {}
    for t in targets:
        if not t.get("enabled") or not t.get("max_price"):
            continue
        for p in RADAR_PLATFORMS.get(t["id"], ()):
            caps[p] = max(caps.get(p, 0), float(t["max_price"]))
    return caps
