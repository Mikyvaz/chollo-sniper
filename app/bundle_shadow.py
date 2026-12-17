# -*- coding: utf-8 -*-
"""6C.1 y 6C.2 · Lotes en SOMBRA tras la Puerta 2: inventario visual v2, motor de lotes y cola del catálogo CeX.

Llamada auxiliar aparte (no se toca el prompt, el modelo ni la caché de la Puerta 2). Los escáneres llaman a
`after_gate2` cuando ya tienen el veredicto real de un anuncio que `bundle_engine.scanner_shadow` marcó como candidato a
lote; solo se deja un trabajo en una cola en memoria (microsegundos) y un hilo propio, con su propia conexión, hace el
resto: visión v2 → `vision_adapter` → `bundle_engine.evaluate` → `bundle_evaluations` y, si procede, `catalog_queue`.

Garantías:
- No decide nada: no escribe en `deals`, `ai_eval_cache` ni en la bandeja de avisos, y ningún error sale de aquí. Fuera
  de sus tablas solo deja el gasto en `ai_cost_log` y la respuesta en `ai_prompt_cache`, con claves propias.
- Interruptores en `config.json → bundles` (solo el booleano `true` enciende; ausentes = apagados): `vision_adapter`
  (la llamada y su evaluación) y `catalog_queue` (el llenado de la cola). Apagados no hay hilo, ni tablas, ni trabajo.
- Sin peticiones al marketplace ni a CeX: usa las fotos que la Puerta 2 ya descargó y las fichas CeX locales.
- El presupuesto de IA es de producción: la sombra solo gasta el sobrante (`budget_block`), con topes propios, y sus
  fallos no abren el cortacircuitos del modelo que usa la Puerta 2 (`core_engine._ReadOnlyBreaker`).
"""
import calendar
import queue
import threading
import time

import ai_accounting as _acct
import bundle_engine as be
import catalog_intel as ci
import core_engine as ce
import vision_adapter as va
from listing_classifier import radar_kind
from text_rules import anonymize_listing_text

MODEL = "gemini-3.5-flash-lite"          # único modelo (decisión del propietario, 17/12/2026); sin respaldos
CALL_TYPE = ce.LOT_SHADOW_CALL_TYPE
SOURCE_VISION, SOURCE_TEXT = "vision_shadow", "text_shadow"   # bundle_evaluations.source
MAX_PHOTOS, IMAGE_DIM = 3, 512           # configuración del piloto 5B.2 (d512); fotos: las ya descargadas
QUEUE_MAX = 20                           # trabajos en memoria por proceso; si se llena, se descarta el nuevo
START_DELAY_S = 5.0                      # deja terminar antes la valoración y el aviso reales del mismo anuncio

# Topes de la sombra, en código para que ningún ajuste los amplíe. Medido del 11 al 16/12/2026: producción gasta
# 0,11-0,16 USD al día; la sombra hará unas 15 llamadas al día de ≈ 0,0016-0,0021 USD.
MAX_CALLS_PER_DAY = 30
MAX_USD_PER_DAY = 0.05
KEEP_DAILY_USD = 0.08                    # margen que siempre queda a producción en el tope diario
PRODUCTION_USD_PER_DAY = 0.15            # lo que se reserva a producción por cada día que queda de mes


# ---------------------------------------------------------------------------------------------------------------
# Entrada desde los escáneres
# ---------------------------------------------------------------------------------------------------------------
def catalog_queue_enabled(config):
    """`bundles.catalog_queue: true`: los artículos sin ficha CeX de los lotes evaluados entran en `catalog_queue`."""
    return be.policy(config).get("catalog_queue") is True


def after_gate2(outcome, platform, item_id, title, description, price, landed_cost, target, config, photos, ai_data):
    """Encola la evaluación en sombra de un candidato a lote que ya tiene veredicto de la Puerta 2. Nunca lanza, nunca
    espera y nunca decide: solo anota `outcome["bundle"]["v2"]` («queued» o «queue_full»)."""
    try:
        detection = (outcome or {}).get("bundle")
        if not (isinstance(detection, dict) and detection.get("cand")):
            return None
        if not isinstance(ai_data, dict) or ai_data.get("_api_error"):
            return None   # sin veredicto real (proveedor caído o presupuesto en pausa) no se gasta en la sombra
        vision, catalog = va.adapter_enabled(config), catalog_queue_enabled(config)
        if not (vision or catalog):
            return None
        job = {
            "at": time.monotonic(), "platform": platform, "item_id": str(item_id), "title": title or "",
            "description": description or "", "price": float(price or 0), "landed_cost": float(landed_cost or price or 0),
            "target": dict(target), "detection": dict(detection), "vision": vision, "catalog": catalog,
            "photos": [p for p in (photos or []) if p][:MAX_PHOTOS] if vision else [],
            "active_radars": sorted(t.get("id") for t in (config.get("targets") or [])
                                    if t.get("id") and t.get("enabled", True)),
            "min_profit": ce.resolve_min_profit(target, config),
        }
        detection["v2"] = "queued" if _WORKER.submit(job) else "queue_full"
        return detection["v2"]
    except Exception as e:
        _log_once(e)
        return None


# ---------------------------------------------------------------------------------------------------------------
# Presupuesto: solo el sobrante
# ---------------------------------------------------------------------------------------------------------------
def budget_block(conn, bound_usd):
    """Motivo por el que la sombra NO puede gastar ahora, o ''. Cuenta lo anotado y lo reservado de todos los
    procesos. El cortafuegos global y la reserva atómica de `ai_gateway_call` siguen aplicándose después."""
    now = ce._ai_budget_now()
    _day, bounds = _acct.local_day_bounds_utc(now)
    calls, usd = conn.execute("SELECT COUNT(*), COALESCE(SUM(usd), 0) FROM ai_cost_log WHERE call_type = ? AND "
                              "created_at >= ? AND created_at < ?", (CALL_TYPE,) + tuple(bounds)).fetchone()
    pend_n, pend_usd = conn.execute("SELECT COUNT(*), COALESCE(SUM(usd_reserved), 0) FROM ai_budget_reservations WHERE "
                                    "status = 'pending' AND call_type = ? AND created_at >= ? AND created_at < ?",
                                    (CALL_TYPE,) + tuple(bounds)).fetchone()
    if calls + pend_n >= MAX_CALLS_PER_DAY or usd + pend_usd + bound_usd > MAX_USD_PER_DAY:
        return "tope_diario_de_la_sombra"
    snap = ce.ai_budget_snapshot(conn)
    if snap["today"] + bound_usd + KEEP_DAILY_USD > snap["daily_limit"]:
        return "margen_diario_de_produccion"
    days_left = calendar.monthrange(now.year, now.month)[1] - now.day + 1   # hoy incluido
    if snap["month"] + bound_usd + PRODUCTION_USD_PER_DAY * days_left > snap["monthly_limit"]:
        return "margen_mensual_de_produccion"
    return ""


# ---------------------------------------------------------------------------------------------------------------
# Trabajo (hilo propio)
# ---------------------------------------------------------------------------------------------------------------
def _vision(conn, job):
    """Inventario v2 del anuncio: (salida del modelo o None, estado). Un solo modelo, sin cadena de respaldo."""
    images = [b for b in (ce.prepare_image_for_ai(p, max_dim=IMAGE_DIM) for p in job["photos"]) if b]
    if not images:
        return None, "sin_fotos"
    # Mismo prompt y mismo tratamiento del texto que el piloto 5B.2 (sin datos de contacto)
    prompt = va.build_prompt({"radar_kind": radar_kind(job["target"]), "title": anonymize_listing_text(job["title"]),
                              "description": anonymize_listing_text(job["description"], max_len=1500),
                              "_n_images": len(images)})
    bound = _acct.unknown_usage_bound("gemini", MODEL, len(prompt), len(images), ce.LOT_SHADOW_MAX_OUTPUT_TOKENS).usd
    blocked = budget_block(conn, bound)
    if blocked:
        return None, blocked
    meta = {}
    try:
        raw = ce.ai_gateway_call(
            prompt=prompt, images_b64=images, candidate_models=[MODEL], openrouter_models=[], strict_models=True,
            max_tokens=ce.LOT_SHADOW_MAX_OUTPUT_TOKENS, temperature=0.0, conn=conn, platform=job["platform"],
            radar_id=job["target"].get("id") or "", call_type=CALL_TYPE, timeout=12, deadline_s=20,
            enforce_budget=True, schema_defaults=None, item_key=f"{job['platform']}:{job['item_id']}",
            cache_namespace="lots:" + va.INVENTORY_PROMPT_VERSION, meta=meta)
    except ce.BudgetExceededError:
        return None, "presupuesto"
    if raw is None:
        return None, "error:" + ",".join(meta.get("errors") or ["sin_respuesta"])[:120]
    return raw, "cache" if str(meta.get("cache")).startswith("hit") else "ok"


def process_job(job, conn):
    """Evalúa un lote y guarda el resultado. Devuelve un resumen para el registro."""
    platform, item_id, target = job["platform"], job["item_id"], job["target"]
    raw, status = _vision(conn, job) if job["vision"] else (None, "apagada")
    inv, res = va.inventory_for_listing(f"{platform}:{item_id}", job["title"], job["description"], target,
                                        vision_raw=raw, provider="gemini", model=MODEL)
    listing = {"platform": platform, "item_id": item_id, "radar_id": target.get("id"), "price": job["price"],
               "landed_cost": job["landed_cost"]}
    ev = be.evaluate(listing, inv, lambda it: be.cex_quotes_from_db(conn, it), detection=job["detection"],
                     costs={"target_margin_eur": job["min_profit"]})
    ev["summary"]["vision"] = {"status": status, "photos": len(job["photos"]), "prompt": va.INVENTORY_PROMPT_VERSION,
                               "adapter": va.ADAPTER_VERSION, "adapter_status": res.status if res else None,
                               "flags": list(res.flags) if res else []}
    ev["summary"]["notes"] = list(inv.notes)[:8]
    out = {"vision": status, "evaluation_id": None, "queued_products": 0, "summary": ev["summary"]}
    if job["vision"]:
        out["evaluation_id"] = be.save_evaluation(conn, compact(ev), source=SOURCE_VISION if res else SOURCE_TEXT)
    if job["catalog"] and target.get("id") in job["active_radars"]:
        missing = ci.collect_missing([ev])
        if missing:
            out["queued_products"] = sum(ci.enqueue(conn, missing, job["active_radars"]))
    return out


_SCENARIO_FIELDS = ("income", "sale_costs", "net_profit", "max_purchase_price", "items_sold")


def _compact_valuation(v):
    cex = v.get("cex") or {}
    return {"uid": v["uid"], "status": v["status"],
            "cex": {"cash": cex.get("cash"), "voucher": cex.get("voucher"), "box_id": (cex.get("ref") or {}).get("box_id"),
                    "box_name": (cex.get("ref") or {}).get("box_name"), "variant_match": cex.get("variant_match"),
                    "stale": cex.get("stale")} if cex else None,
            "cex_range": v.get("cex_range"), "n_alternatives": len(v.get("alt_quotes") or []),
            "rejected": sorted({str(r.get("reason")) for r in v.get("rejected") or []})[:6]}


def compact(ev):
    """Lo que se guarda de una evaluación en sombra: todo lo que hace falta para revisarla, sin cotizaciones
    alternativas, sin estrategias sin datos en la sombra (D: conservar, E: reventa del lote) y sin extractos del texto del
    anuncio (la evidencia queda como origen y afirmación)."""
    inv = dict(ev["inventory"])
    inv["items"] = [dict(it, evidence=[{"source": e.get("source"), "asserts": e.get("asserts")}
                                       for e in it.get("evidence") or []][:6]) for it in inv["items"]]
    return dict(ev, inventory=inv, valuations=[_compact_valuation(v) for v in ev["valuations"]],
                strategies={s: {sc: {f: ev["strategies"][s][sc].get(f) for f in _SCENARIO_FIELDS}
                                for sc in be.SCENARIOS} for s in ("A_cex_cash", "B_p2p", "C_hybrid")})


class _Worker:
    """Un hilo por proceso, creado con el primer trabajo. Los pendientes se pierden al reiniciar (es una sombra)."""

    def __init__(self):
        self._lock = threading.Lock()
        self._jobs = queue.Queue(maxsize=QUEUE_MAX)
        self._thread = None

    def submit(self, job):
        try:
            self._jobs.put_nowait(job)
        except queue.Full:
            return False
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, name="lot-shadow", daemon=True)
                self._thread.start()
        return True

    def join(self):
        self._jobs.join()

    def _run(self):
        while True:
            job = self._jobs.get()
            try:
                time.sleep(max(0.0, job["at"] + START_DELAY_S - time.monotonic()))
                run_job(job)
            finally:
                self._jobs.task_done()


def run_job(job):
    """Un trabajo con su propia conexión. Cualquier fallo se registra y se olvida."""
    conn = None
    try:
        conn = ce.get_db()
        r = process_job(job, conn)
        s = r["summary"]
        print(f"[LOTE SOMBRA] {job['platform']}:{job['item_id']} visión={r['vision']} · {s['items_valued']}/"
              f"{s['items_countable']} artículos valorados · neto conservador {s['conservative_net']} € · "
              f"catálogo +{r['queued_products']}")
        return r
    except Exception as e:
        _log_once(e)
        return None
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


_logged_errors = set()


def _log_once(e):
    if type(e).__name__ not in _logged_errors:
        _logged_errors.add(type(e).__name__)
        print(f"[LOTE SOMBRA] {type(e).__name__}: {ce._redact(e)}; el embudo sigue sin la sombra")


_WORKER = _Worker()
