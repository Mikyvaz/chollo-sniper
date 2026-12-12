# -*- coding: utf-8 -*-
"""Contabilidad de IA verificable (F0.3).

Módulo sin dependencias del resto de la aplicación (solo biblioteca estándar):
  - Tarifas oficiales por proveedor e identificador EXACTO de modelo, con vigencia y fuente.
  - Normalización del uso que devuelve cada proveedor a unas unidades de facturación comunes, sin
    contar dos veces los tokens de imagen, caché o razonamiento.
  - Precio de una llamada: confirmado (lo cobra el proveedor), estimado (tarifa verificada), no
    verificado (modelo sin tarifa: se carga una cota conservadora al presupuesto) o desconocido
    (la llamada pudo consumir y no hay uso: cota conservadora).
  - Histórico sin duplicidades (ai_cost_daily + filas aún no agregadas), informe y conciliación.

Unidades de facturación (verificadas el 10/12/2026):
  Gemini (usageMetadata): promptTokenCount INCLUYE imágenes y la parte en caché
    (cachedContentTokenCount); candidatesTokenCount NO incluye el razonamiento (thoughtsTokenCount), que se
    factura a precio de salida. toolUsePromptTokenCount se factura como entrada.
  OpenRouter (usage): prompt_tokens incluye cached_tokens; completion_tokens INCLUYE reasoning_tokens;
    usage.cost es lo que cobra OpenRouter (crédito en USD) y se toma como coste confirmado.
"""
import json
import math
import os
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

PRICING_VERIFIED_AT = "2026-12-10"
GEMINI_PRICING_URL = "https://ai.google.dev/gemini-api/docs/pricing"
GEMINI_DEPRECATIONS_URL = "https://ai.google.dev/gemini-api/docs/deprecations"
OPENROUTER_MODELS_URL = "https://openrouter.ai/api/v1/models"

# Estados de coste de una fila de ai_cost_log (NULL = fila anterior a F0.3, tarifa por subcadena).
COST_ESTIMATED = "estimated"    # tokens del proveedor x tarifa verificada
COST_CONFIRMED = "confirmed"    # importe devuelto por el proveedor (OpenRouter usage.cost)
COST_UNVERIFIED = "unverified"  # tokens conocidos, modelo sin tarifa: cota conservadora
COST_UNKNOWN = "unknown"        # pudo consumir y no hay uso (timeout, 5xx, respuesta ilegible): cota
COST_UNBILLED = "unbilled"      # respuesta de error sin consumo (4xx, 429)
USAGE_STATUSES = (COST_ESTIMATED, COST_CONFIRMED, COST_UNVERIFIED)


@dataclass(frozen=True)
class Tariff:
    provider: str
    model: str
    valid_from: str                 # fecha UTC (incluida)
    valid_to: str | None            # fecha UTC (excluida); None = vigente
    input_usd_mtok: float           # texto, imagen y vídeo (mismo precio en estos modelos)
    output_usd_mtok: float          # incluye razonamiento
    cache_read_usd_mtok: float | None
    source: str
    verified_at: str = PRICING_VERIFIED_AT
    note: str = ""

    @property
    def tariff_id(self):
        return f"{self.provider}:{self.model}@{self.valid_from}"

    def rates(self):
        return {"in": self.input_usd_mtok, "out": self.output_usd_mtok, "cache": self.cache_read_usd_mtok}

    def covers(self, day):
        return self.valid_from <= day and (self.valid_to is None or day < self.valid_to)


_RELEASE_NOTE = "Tarifa de la página vigente; no se ha verificado si fue la misma desde el lanzamiento."

# Nivel Standard de pago (no Batch, no Flex, no Priority). Las fechas de cambio publicadas no indican zona
# horaria: se aplican en UTC.
TARIFFS = (
    Tariff("gemini", "gemini-3.5-flash-lite", "2026-07-21", None, 0.30, 2.50, 0.03, GEMINI_PRICING_URL,
           note=_RELEASE_NOTE),
    Tariff("gemini", "gemini-3.6-flash", "2026-07-21", "2027-01-01", 0.75, 3.75, 0.075, GEMINI_PRICING_URL,
           note="Precio de lanzamiento hasta el 31/12/2026. " + _RELEASE_NOTE),
    Tariff("gemini", "gemini-3.6-flash", "2027-01-01", None, 1.50, 7.50, 0.15, GEMINI_PRICING_URL),
    Tariff("gemini", "gemini-3.8-flash", "2026-09-02", "2027-01-01", 0.75, 3.75, 0.075, GEMINI_PRICING_URL,
           note="Precio de lanzamiento hasta el 31/12/2026. " + _RELEASE_NOTE),
    Tariff("gemini", "gemini-3.8-flash", "2027-01-01", None, 1.50, 7.50, 0.15, GEMINI_PRICING_URL),
    Tariff("gemini", "gemini-2.5-flash-lite", "2025-07-22", None, 0.10, 0.40, None, GEMINI_PRICING_URL,
           note="Caché sin precio leído: se cobra a precio de entrada. " + _RELEASE_NOTE),
    Tariff("openrouter", "google/gemini-2.5-flash-lite", "2025-07-22", None, 0.10, 0.40, 0.01,
           OPENROUTER_MODELS_URL, note=_RELEASE_NOTE),
    Tariff("openrouter", "google/gemini-3.5-flash-lite", "2026-07-21", None, 0.30, 2.50, 0.03,
           OPENROUTER_MODELS_URL, note=_RELEASE_NOTE),
    Tariff("openrouter", "openai/gpt-4o-mini", "2024-07-18", None, 0.15, 0.60, 0.075, OPENROUTER_MODELS_URL,
           note=_RELEASE_NOTE),
    # 5A: candidatos de Sniper Vision Evals (catálogo público de OpenRouter leído el 11 y el 12/12/2026; solo evaluaciones,
    # ninguna cadena de producción los usa). qwen3.7-flash: imagen y response_format, sin structured_outputs.
    Tariff("openrouter", "qwen/qwen3.7-flash", "2026-07-27", None, 0.03, 0.13, 0.006, OPENROUTER_MODELS_URL,
           verified_at="2026-12-11", note=_RELEASE_NOTE),
    # qwen3.8-flash: la mayor tarifa entre sus endpoints (Alibaba 0,5071 de salida; el catálogo anuncia 0,47).
    Tariff("openrouter", "qwen/qwen3.8-flash", "2026-08-26", None, 0.15, 0.5071, 0.0186, OPENROUTER_MODELS_URL,
           verified_at="2026-12-12", note=_RELEASE_NOTE),
)

# Alias que el proveedor cambia de destino sin cambiar el nombre: solo se tarifican por el modelo que la
# respuesta dice haber usado (Gemini modelVersion, OpenRouter model).
ALIASES = {"gemini-flash-lite-latest", "gemini-flash-latest", "gemini-pro-latest"}

# Modelos retirados que el proveedor enruta a otro. Se tarifican como el destino solo si la documentación
# dice a qué precio (rate_documented); si no, son «no verificados» salvo que la respuesta resuelva el modelo.
ROUTED_MODELS = {
    ("gemini", "gemini-3.5-flash"): {"to": "gemini-3.6-flash", "since": "2026-10-08", "rate_documented": False,
                                     "source": GEMINI_DEPRECATIONS_URL},
    ("gemini", "gemini-2.5-flash"): {"to": "gemini-3.5-flash-lite", "since": "2026-12-01", "rate_documented": True,
                                     "source": GEMINI_DEPRECATIONS_URL},
}

# Tokens por imagen para acotar el consumo de una llamada sin uso conocido (Gemini: 258 por tesela de 768 px;
# se asume una imagen de hasta 4 teselas) y caracteres por token del texto (cota baja = más tokens).
_UNKNOWN_IMAGE_TOKENS = 258 * 4
_UNKNOWN_CHARS_PER_TOKEN = 3


def provider_of(model):
    """'openrouter' si el id lleva espacio de nombres (google/…, openai/…); si no, 'gemini'."""
    return "openrouter" if "/" in str(model or "").strip().removeprefix("models/") else "gemini"


def _day(at):
    if at is None:
        at = datetime.now(timezone.utc)
    if isinstance(at, str):
        return at[:10]
    if at.tzinfo is not None:
        at = at.astimezone(timezone.utc)
    return at.strftime("%Y-%m-%d")


def _clean_model(model):
    return str(model or "").strip().removeprefix("models/")


def lookup_tariff(provider, model, at=None):
    """Tarifa del modelo EXACTO vigente en la fecha (UTC). None si no hay tarifa verificada."""
    model, day = _clean_model(model), _day(at)
    for t in TARIFFS:
        if t.provider == provider and t.model == model and t.covers(day):
            return t
    return None


def resolve_tariff(provider, requested, resolved=None, at=None):
    """(tarifa, modelo tarificado, motivo). Prioridad: el modelo que devuelve la respuesta; después el pedido
    si no es un alias ni un modelo enrutado sin precio documentado. Nunca por subcadena."""
    requested, resolved = _clean_model(requested), _clean_model(resolved)
    if resolved:
        t = lookup_tariff(provider, resolved, at)
        if t:
            return t, resolved, "modelo resuelto por el proveedor"
    if requested in ALIASES:
        return None, None, f"alias {requested} sin modelo resuelto con tarifa"
    route = ROUTED_MODELS.get((provider, requested))
    if route and _day(at) >= route["since"]:
        if route["rate_documented"]:
            t = lookup_tariff(provider, route["to"], at)
            if t:
                return t, route["to"], f"enrutado a {route['to']} a su precio (documentado)"
        return None, None, f"{requested} se enruta a {route['to']} sin precio documentado"
    t = lookup_tariff(provider, requested, at)
    if t:
        return t, requested, "modelo pedido"
    return None, None, f"sin tarifa verificada para {provider}:{requested}"


def ceiling_tariff(at=None):
    """Cota conservadora para modelos sin tarifa: las tarifas más altas de la tabla en esa fecha."""
    day = _day(at)
    live = [t for t in TARIFFS if t.covers(day)] or list(TARIFFS)
    return Tariff("ceiling", "max-known", day, None, max(t.input_usd_mtok for t in live),
                  max(t.output_usd_mtok for t in live), None, "máximo de la tabla de tarifas",
                  note="Cota de presupuesto para modelos sin tarifa verificada")


@dataclass
class Usage:
    """Uso facturable normalizado. input_tokens incluye imagen, caché y prompt de herramientas;
    image_tokens y cached_tokens son SUBCONJUNTOS de input_tokens. output_tokens no incluye razonamiento."""
    input_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    cached_tokens: int = 0
    image_tokens: int = 0
    text_tokens: int = 0

    @property
    def billed_output_tokens(self):
        return self.output_tokens + self.reasoning_tokens


def _int(v):
    try:
        return max(0, int(v or 0))
    except (TypeError, ValueError):
        return 0


def gemini_usage(meta):
    meta = meta if isinstance(meta, dict) else {}
    img = text = 0
    for d in meta.get("promptTokensDetails") or []:
        if not isinstance(d, dict):
            continue
        mod = str(d.get("modality", "")).upper()
        if mod in ("IMAGE", "DOCUMENT", "VIDEO"):  # se facturan a precio de imagen (= entrada en estos modelos)
            img += _int(d.get("tokenCount"))
        elif mod == "TEXT":
            text += _int(d.get("tokenCount"))
    prompt = _int(meta.get("promptTokenCount")) + _int(meta.get("toolUsePromptTokenCount"))
    return Usage(input_tokens=prompt, output_tokens=_int(meta.get("candidatesTokenCount")),
                 reasoning_tokens=_int(meta.get("thoughtsTokenCount")),
                 cached_tokens=min(_int(meta.get("cachedContentTokenCount")), prompt),
                 image_tokens=img, text_tokens=text)


def openrouter_usage(usage):
    usage = usage if isinstance(usage, dict) else {}
    completion = _int(usage.get("completion_tokens"))
    reasoning = min(_int((usage.get("completion_tokens_details") or {}).get("reasoning_tokens")), completion)
    prompt = _int(usage.get("prompt_tokens"))
    details = usage.get("prompt_tokens_details") or {}
    return Usage(input_tokens=prompt, output_tokens=completion - reasoning, reasoning_tokens=reasoning,
                 cached_tokens=min(_int(details.get("cached_tokens")), prompt),
                 image_tokens=min(_int(details.get("image_tokens")), prompt))


def openrouter_reported_cost(usage):
    """usage.cost (USD de crédito) si viene y es un número finito ≥ 0."""
    try:
        cost = float((usage or {}).get("cost"))
    except (TypeError, ValueError, AttributeError):
        return None
    return cost if math.isfinite(cost) and cost >= 0 else None


def estimate_cost(tariff, usage):
    """Coste por partes con la tarifa. La caché se cobra a su precio (si no hay, al de entrada)."""
    per = 1_000_000.0
    cached = min(usage.cached_tokens, usage.input_tokens)
    cache_rate = tariff.cache_read_usd_mtok if tariff.cache_read_usd_mtok is not None else tariff.input_usd_mtok
    parts = {
        "input": (usage.input_tokens - cached) * tariff.input_usd_mtok / per,
        "cached": cached * cache_rate / per,
        "output": usage.output_tokens * tariff.output_usd_mtok / per,
        "reasoning": usage.reasoning_tokens * tariff.output_usd_mtok / per,
    }
    parts = {k: round(v, 9) for k, v in parts.items()}
    return round(sum(parts.values()), 9), parts


@dataclass
class CallPrice:
    cost_status: str
    usd: float                       # importe que se carga al presupuesto
    usd_estimated: float | None      # con tarifa verificada (None si no hay)
    usd_provider: float | None       # el que devuelve el proveedor
    tariff: Tariff | None
    priced_model: str | None
    reason: str
    parts: dict = field(default_factory=dict)


def price_call(provider, requested, usage, resolved=None, at=None, provider_cost=None):
    """Precio de una llamada con uso conocido. Un modelo sin tarifa NO recibe una tarifa arbitraria: queda
    «no verificado» y se carga al presupuesto la cota conservadora (máximo de la tabla)."""
    tariff, priced, reason = resolve_tariff(provider, requested, resolved, at)
    est, parts = estimate_cost(tariff, usage) if tariff else (None, {})
    if provider_cost is not None:
        return CallPrice(COST_CONFIRMED, round(provider_cost, 9), est, provider_cost, tariff, priced,
                         "importe devuelto por el proveedor", parts)
    if tariff:
        return CallPrice(COST_ESTIMATED, est, est, None, tariff, priced, reason, parts)
    bound, parts = estimate_cost(ceiling_tariff(at), usage)
    return CallPrice(COST_UNVERIFIED, bound, None, None, None, None, reason, parts)


def unknown_usage_bound(provider, requested, prompt_chars, n_images, max_output_tokens, at=None):
    """Cota de una llamada que pudo consumir sin devolver uso: entrada estimada por longitud y fotos y
    salida al máximo permitido, con la tarifa del modelo si existe y si no con la cota máxima."""
    usage = Usage(input_tokens=math.ceil(max(0, prompt_chars) / _UNKNOWN_CHARS_PER_TOKEN)
                  + _UNKNOWN_IMAGE_TOKENS * max(0, n_images), output_tokens=max(0, int(max_output_tokens or 0)))
    tariff, priced, _reason = resolve_tariff(provider, requested, None, at)
    bound, parts = estimate_cost(tariff or ceiling_tariff(at), usage)
    return CallPrice(COST_UNKNOWN, bound, None, None, tariff, priced,
                     "consumo desconocido: cota por longitud del prompt, fotos y salida máxima", parts)


def unbilled_price(reason):
    """Intento rechazado por el proveedor sin consumo (4xx, 429, error de OpenRouter en el cuerpo)."""
    return CallPrice(COST_UNBILLED, 0.0, None, None, None, None, reason)


# 4A.1: solo los rechazos que el proveedor devuelve SIN invocar el modelo. 400: la guía de facturación de Gemini
# dice que una petición fallida con 400 no se cobra; 401/403: credencial o permiso rechazados antes de procesar;
# 404: modelo inexistente; 429: cuota o límite de ritmo (la petición no se procesa). Cualquier otro 4xx (408, 409,
# 413, 499 cancelada…) pudo procesarse en parte: consumo desconocido con cota, como los 5xx y los timeouts.
UNBILLED_HTTP_STATUSES = frozenset({400, 401, 403, 404, 429})


def classify_http_failure(status_code):
    """Rechazo documentado sin consumo (UNBILLED_HTTP_STATUSES): sin consumo. Cualquier otro: desconocido."""
    try:
        code = int(status_code)
    except (TypeError, ValueError):
        return COST_UNKNOWN
    return COST_UNBILLED if code in UNBILLED_HTTP_STATUSES else COST_UNKNOWN


def usage_missing(usage):
    """Respuesta 200 sin uso (Gemini sin usageMetadata, OpenRouter sin usage): no prueba que el coste sea 0."""
    return usage is None or (usage.input_tokens <= 0 and usage.output_tokens <= 0 and usage.reasoning_tokens <= 0)


# ==================== ESQUEMA (migración aditiva) ====================

AI_COST_LOG_COLUMNS = (
    ("item_key", "TEXT"), ("provider", "TEXT"), ("model_resolved", "TEXT"), ("request_id", "TEXT"),
    ("attempt", "INTEGER"), ("outcome", "TEXT"), ("http_status", "INTEGER"), ("latency_ms", "INTEGER"),
    ("tokens_cached", "INTEGER"), ("cost_status", "TEXT"), ("usd_estimated", "REAL"), ("usd_provider", "REAL"),
    ("tariff_id", "TEXT"), ("reservation_id", "TEXT"),
)
# Sumas de ai_cost_daily solo de filas con contabilidad F0.3 (NULL en filas agregadas antes de la migración:
# esas son todas «legacy»). calls/tokens_in/tokens_out/usd siguen siendo el total del grupo.
AI_COST_DAILY_COLUMNS = (
    ("calls_v2", "INTEGER"), ("tokens_in_v2", "INTEGER"), ("tokens_out_v2", "INTEGER"),
    ("tokens_thoughts_v2", "INTEGER"), ("tokens_cached_v2", "INTEGER"), ("usd_v2", "REAL"), ("usd_v2_estimated", "REAL"),
    ("usd_v2_provider", "REAL"), ("usd_v2_unverified", "REAL"), ("usd_v2_unknown", "REAL"),
    ("calls_unverified", "INTEGER"), ("calls_unknown", "INTEGER"), ("calls_failed", "INTEGER"),
)
AI_TARIFFS_SQL = """CREATE TABLE IF NOT EXISTS ai_tariffs (
    tariff_id TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    valid_from TEXT NOT NULL,
    valid_to TEXT,
    rates_json TEXT NOT NULL,
    source TEXT,
    verified_at TEXT,
    note TEXT,
    first_used_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
)"""
# 4A.1: una fila por intento potencialmente facturable, reservada ANTES de la llamada de red.
#   pending      -> cuenta en el presupuesto por usd_reserved (cota) hasta liquidarse
#   settled      -> liquidada con la fila de ai_cost_log del intento (misma transacción); cuenta esa fila
#   expired      -> abandonada (caída, reinicio, fallo al anotar): se cargó usd_reserved como fila 'unknown'
#   settled_late -> llegó el coste real después de expirar: solo se anotó la diferencia (si la había)
# created_at usa el formato y el reloj UTC de ai_cost_log: una reserva pendiente cuenta en el día y el mes de
# Madrid en que se hizo; la fila liquidada, en los de su anotación.
RESERVATIONS_SQL = """CREATE TABLE IF NOT EXISTS ai_budget_reservations (
    reservation_id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    expires_at REAL NOT NULL,
    usd_reserved REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    usd_charged REAL,
    settled_at TEXT,
    provider TEXT,
    model TEXT,
    call_type TEXT,
    platform TEXT,
    radar_id TEXT,
    item_key TEXT,
    request_id TEXT,
    attempt INTEGER,
    owner TEXT
)"""
RESERVATION_TTL_S = 300.0  # muy por encima del plazo del gateway (≤ 20 s + esperas de SQLite)


def ensure_accounting_schema(c):
    """Columnas y tabla nuevas (idempotente; tolera que otro contenedor las añada a la vez)."""
    c.execute(AI_TARIFFS_SQL)
    for table, columns in (("ai_cost_log", AI_COST_LOG_COLUMNS), ("ai_cost_daily", AI_COST_DAILY_COLUMNS)):
        existing = {r[1] for r in c.execute(f"PRAGMA table_info({table})")}
        if not existing:
            continue
        for name, decl in columns:
            if name not in existing:
                try:
                    c.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
                except sqlite3.OperationalError as e:
                    if "duplicate column" not in str(e).lower():
                        raise
    cols = {r[1] for r in c.execute("PRAGMA table_info(ai_cost_log)")}
    if "item_key" in cols:
        c.execute("CREATE INDEX IF NOT EXISTS idx_ai_cost_item ON ai_cost_log(item_key)")
    # 4A.1: reservas de presupuesto. Una fila de coste por reserva como máximo (índice único parcial).
    c.execute(RESERVATIONS_SQL)
    c.execute("CREATE INDEX IF NOT EXISTS idx_ai_reservations_pending ON ai_budget_reservations(status, created_at)")
    if "reservation_id" in cols:
        c.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_ai_cost_reservation ON ai_cost_log(reservation_id) "
                  "WHERE reservation_id IS NOT NULL")


def record_tariff(c, tariff):
    """Guarda la tarifa usada (inmutable: si el id ya existe con otros precios, no se sobrescribe)."""
    if tariff is None:
        return None
    c.execute(
        "INSERT OR IGNORE INTO ai_tariffs (tariff_id, provider, model, valid_from, valid_to, rates_json, source,"
        " verified_at, note) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (tariff.tariff_id, tariff.provider, tariff.model, tariff.valid_from, tariff.valid_to,
         json.dumps(tariff.rates(), sort_keys=True), tariff.source, tariff.verified_at, tariff.note))
    return tariff.tariff_id


ROLLUP_PENDING_WHERE = "COALESCE(rolled_up, 0) = 0 AND id <= ?"


def rollup_select_sql(cols, where=ROLLUP_PENDING_WHERE):
    """SELECT de la agregación diaria. Las filas sin consumo (unbilled) y las de consumo desconocido no
    cuentan como llamadas con uso; su importe (cota) sí entra en usd, igual que en el presupuesto."""
    has = cols.__contains__
    status = "cost_status" if has("cost_status") else "NULL"
    v2 = f"{status} IS NOT NULL"
    usage_row = f"({status} IS NULL OR {status} IN ('estimated', 'confirmed', 'unverified'))"

    def col(name):
        return f"COALESCE({name}, 0)" if has(name) else "0"

    img = "SUM(COALESCE(tokens_img, 0))" if has("tokens_img") else "0"
    return f"""SELECT date(created_at), COALESCE(platform, ''), COALESCE(radar_id, ''), COALESCE(model, ''),
               COALESCE(call_type, ''),
               SUM(CASE WHEN {usage_row} THEN 1 ELSE 0 END), SUM(COALESCE(tokens_in, 0)),
               SUM(COALESCE(tokens_out, 0)), {img}, SUM(COALESCE(usd, 0)),
               SUM(CASE WHEN {v2} AND {usage_row} THEN 1 ELSE 0 END),
               SUM(CASE WHEN {v2} THEN COALESCE(tokens_in, 0) ELSE 0 END),
               SUM(CASE WHEN {v2} THEN COALESCE(tokens_out, 0) ELSE 0 END),
               SUM(CASE WHEN {v2} THEN {col('tokens_thoughts')} ELSE 0 END),
               SUM(CASE WHEN {v2} THEN {col('tokens_cached')} ELSE 0 END),
               SUM(CASE WHEN {v2} THEN COALESCE(usd, 0) ELSE 0 END),
               SUM(CASE WHEN {v2} THEN {col('usd_estimated')} ELSE 0 END),
               SUM(CASE WHEN {v2} THEN {col('usd_provider')} ELSE 0 END),
               SUM(CASE WHEN {status} = 'unverified' THEN COALESCE(usd, 0) ELSE 0 END),
               SUM(CASE WHEN {status} = 'unknown' THEN COALESCE(usd, 0) ELSE 0 END),
               SUM(CASE WHEN {status} = 'unverified' THEN 1 ELSE 0 END),
               SUM(CASE WHEN {status} = 'unknown' THEN 1 ELSE 0 END),
               SUM(CASE WHEN {status} = 'unbilled' THEN 1 ELSE 0 END)
        FROM ai_cost_log WHERE {where}
        GROUP BY 1, 2, 3, 4, 5"""


ROLLUP_TARGET_COLUMNS = ("day", "platform", "radar_id", "model", "call_type", "calls", "tokens_in", "tokens_out",
                         "tokens_img", "usd") + tuple(name for name, _ in AI_COST_DAILY_COLUMNS)


def rollup_insert_sql(cols):
    names = ", ".join(ROLLUP_TARGET_COLUMNS)
    updates = ", ".join(f"{n} = COALESCE({n}, 0) + excluded.{n}" for n in ROLLUP_TARGET_COLUMNS[5:])
    return (f"INSERT INTO ai_cost_daily ({names}) {rollup_select_sql(cols)}"
            f" ON CONFLICT(day, platform, radar_id, model, call_type) DO UPDATE SET {updates}")


# ==================== HISTÓRICO, RECÁLCULO E INFORME (solo lectura) ====================

def _table_cols(conn, table):
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def _row_dicts(rows, with_source=True):
    names = (("source",) if with_source else ()) + ROLLUP_TARGET_COLUMNS
    return [dict(zip(names, r)) for r in rows]


def history_rows(conn, since_day=None):
    """Histórico conservado sin duplicidades: ai_cost_daily (lo ya agregado) + ai_cost_log aún no agregado,
    en UNA consulta (una sola instantánea: un mantenimiento simultáneo no puede contar una fila dos veces).
    Días UTC (los de la agregación)."""
    log_cols = _table_cols(conn, "ai_cost_log")
    daily_cols = _table_cols(conn, "ai_cost_daily")
    if not log_cols:
        return []
    pending_where = "COALESCE(rolled_up, 0) = 0" if "rolled_up" in log_cols else "1 = 1"
    parts, params = [], []
    if daily_cols:
        daily_sel = ", ".join(n if n in daily_cols else "NULL" for n in ROLLUP_TARGET_COLUMNS)
        parts.append(f"SELECT 'daily', {daily_sel} FROM ai_cost_daily" + (" WHERE day >= ?" if since_day else ""))
        params += [since_day] if since_day else []
    if since_day:
        pending_where += " AND created_at >= ?"
        params.append(since_day)
    parts.append(rollup_select_sql(log_cols, pending_where).replace("SELECT ", "SELECT 'pending', ", 1))
    return _row_dicts(conn.execute(" UNION ALL ".join(parts), params).fetchall())


def window_rows(conn, start_utc, end_utc=None):
    """Filas de ai_cost_log (agregadas o no) entre dos instantes UTC 'YYYY-MM-DD HH:MM:SS'. La retención de
    ai_cost_log (60 días) cubre la ventana del presupuesto y la reciente del informe."""
    log_cols = _table_cols(conn, "ai_cost_log")
    if not log_cols:
        return []
    where, params = "created_at >= ?", [start_utc]
    if end_utc:
        where += " AND created_at < ?"
        params.append(end_utc)
    return _row_dicts(conn.execute(rollup_select_sql(log_cols, where), params).fetchall(), with_source=False)


def recalculated_usd(row):
    """Estimación separada de una fila del histórico con las tarifas verificadas (nunca sustituye a usd).
    La parte legacy se recalcula con sus tokens: tokens_out ya incluye el razonamiento y no se vuelve a sumar.
    Devuelve (usd_recalculado, usd_sin_tarifa_original) — la parte sin tarifa se deja con su importe original."""
    legacy_in = (row.get("tokens_in") or 0) - (row.get("tokens_in_v2") or 0)
    legacy_out = (row.get("tokens_out") or 0) - (row.get("tokens_out_v2") or 0)
    legacy_calls = (row.get("calls") or 0) - (row.get("calls_v2") or 0)
    v2_usd = row.get("usd_v2") or 0.0
    legacy_usd = (row.get("usd") or 0) - v2_usd
    if legacy_calls <= 0 and legacy_in <= 0 and legacy_out <= 0:
        return v2_usd, 0.0
    model = row.get("model") or ""
    tariff, _priced, _r = resolve_tariff(provider_of(model), model, None, row.get("day"))
    if not tariff:
        return v2_usd + legacy_usd, legacy_usd
    est, _parts = estimate_cost(tariff, Usage(input_tokens=max(0, legacy_in), output_tokens=max(0, legacy_out)))
    return v2_usd + est, 0.0


def provider_label(model):
    m = _clean_model(model)
    if "embedding" in m:
        return "gemini-embedding"
    return provider_of(m)


def summarize_history(rows, group_keys=("model",)):
    """Agrupa filas de history_rows por las claves pedidas (day, month, model, provider, radar_id, call_type,
    platform). Calcula llamadas, tokens, usd registrado, recálculo con tarifas verificadas y estados."""
    out = {}
    for r in rows:
        key_parts = []
        for k in group_keys:
            if k == "provider":
                key_parts.append(provider_label(r.get("model")))
            elif k == "month":
                key_parts.append(str(r.get("day") or "")[:7])
            else:
                key_parts.append(r.get(k) or "")
        key = tuple(key_parts)
        a = out.setdefault(key, {"calls": 0, "tokens_in": 0, "tokens_out": 0, "tokens_img": 0, "usd": 0.0,
                                 "usd_recalc": 0.0, "usd_no_tariff": 0.0, "calls_v2": 0, "usd_provider": 0.0,
                                 "usd_unverified": 0.0, "usd_unknown": 0.0, "calls_unknown": 0, "calls_failed": 0,
                                 "calls_unverified": 0, "pending_rows": 0})
        for k in ("calls", "tokens_in", "tokens_out", "tokens_img", "calls_v2", "calls_unknown", "calls_failed",
                  "calls_unverified"):
            a[k] += int(r.get(k) or 0)
        a["usd"] += float(r.get("usd") or 0)
        a["usd_provider"] += float(r.get("usd_v2_provider") or 0)
        a["usd_unverified"] += float(r.get("usd_v2_unverified") or 0)
        a["usd_unknown"] += float(r.get("usd_v2_unknown") or 0)
        recalc, no_tariff = recalculated_usd(r)
        a["usd_recalc"] += recalc
        a["usd_no_tariff"] += no_tariff
        a["pending_rows"] += 1 if r.get("source") == "pending" else 0
    return out


def item_costs(conn, since_utc, limit=10):
    """Coste por anuncio (ai_cost_log, ventana de retención): llamadas, intentos y USD por item_key."""
    if "item_key" not in _table_cols(conn, "ai_cost_log"):
        return {"items": 0, "rows_with_item": 0, "rows_total": 0, "top": [], "by_radar": []}
    total, with_item = conn.execute(
        "SELECT COUNT(*), SUM(item_key IS NOT NULL AND item_key != '') FROM ai_cost_log"
        " WHERE created_at >= ? AND cost_status IS NOT NULL", (since_utc,)).fetchone()
    top = conn.execute(
        "SELECT item_key, radar_id, COUNT(*), COUNT(DISTINCT request_id), SUM(usd), GROUP_CONCAT(DISTINCT call_type)"
        " FROM ai_cost_log WHERE created_at >= ? AND COALESCE(item_key, '') != ''"
        " GROUP BY item_key ORDER BY SUM(usd) DESC LIMIT ?", (since_utc, int(limit))).fetchall()
    by_radar = conn.execute(
        "SELECT radar_id, COUNT(DISTINCT item_key), SUM(usd) FROM ai_cost_log"
        " WHERE created_at >= ? AND COALESCE(item_key, '') != '' GROUP BY radar_id ORDER BY SUM(usd) DESC",
        (since_utc,)).fetchall()
    items = conn.execute("SELECT COUNT(DISTINCT item_key) FROM ai_cost_log WHERE created_at >= ?"
                         " AND COALESCE(item_key, '') != ''", (since_utc,)).fetchone()[0]
    return {"items": items or 0, "rows_with_item": with_item or 0, "rows_total": total or 0,
            "top": [dict(zip(("item_key", "radar_id", "attempts", "requests", "usd", "call_types"), r)) for r in top],
            "by_radar": [{"radar_id": r[0], "items": r[1], "usd": r[2] or 0.0,
                          "usd_per_item": (r[2] or 0.0) / r[1] if r[1] else 0.0} for r in by_radar]}


def status_breakdown(conn, since_utc):
    """Llamadas e importe por estado de coste en la ventana reciente (legacy = filas anteriores a F0.3)."""
    if "cost_status" not in _table_cols(conn, "ai_cost_log"):
        return []
    rows = conn.execute(
        "SELECT COALESCE(cost_status, 'legacy'), COUNT(*), SUM(usd), SUM(usd_estimated), SUM(usd_provider)"
        " FROM ai_cost_log WHERE created_at >= ? GROUP BY 1 ORDER BY 1", (since_utc,)).fetchall()
    return [dict(zip(("status", "rows", "usd", "usd_estimated", "usd_provider"), r)) for r in rows]


# ==================== CONCILIACIÓN CON LA FACTURA (sin efecto en el presupuesto) ====================

STATEMENT_FIELDS = ("provider", "scope", "period_start", "period_end", "currency", "gross", "credits", "net",
                    "source", "recorded_at")
SCOPE_SNIPER_KEY = "sniper_key"      # clave dedicada solo a Sniper
SCOPE_ALL_KEYS = "account_all_keys"  # toda la cuenta (incluye otros consumidores)


def load_statements(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return []
    return [s for s in (data.get("statements") if isinstance(data, dict) else data) or [] if isinstance(s, dict)]


def add_statement(path, statement):
    """Añade un extracto del proveedor (lo aporta el propietario). Valida campos y no toca el presupuesto."""
    s = {k: statement.get(k) for k in STATEMENT_FIELDS}
    for k in ("gross", "credits", "net"):
        s[k] = None if s[k] in (None, "") else round(float(s[k]), 4)
    if s["scope"] not in (SCOPE_SNIPER_KEY, SCOPE_ALL_KEYS):
        raise ValueError("scope debe ser sniper_key o account_all_keys")
    for k in ("period_start", "period_end"):
        datetime.strptime(str(s[k]), "%Y-%m-%d")
    if s["period_end"] < s["period_start"]:
        raise ValueError("period_end anterior a period_start")
    s["recorded_at"] = s.get("recorded_at") or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    items = load_statements(path)
    items.append(s)
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"statements": items}, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
    return s


def reconcile(statement, rows, usd_per_eur=None, data_since=None):
    """Compara un extracto con la estimación del mismo periodo. Nunca calcula un factor para el presupuesto.
    Estado 'pendiente' si el alcance incluye otros consumidores, la cobertura de datos es parcial, el proveedor
    no coincide o falta el tipo de cambio."""
    start, end = statement["period_start"], statement["period_end"]
    prov = statement.get("provider") or "gemini"
    sel = [r for r in rows if start <= str(r.get("day") or "") <= end and provider_label(r.get("model")) == prov]
    agg = summarize_history(sel, group_keys=()).get((), {"usd": 0.0, "usd_recalc": 0.0, "calls": 0})
    reasons = []
    if statement.get("scope") != SCOPE_SNIPER_KEY:
        reasons.append("el extracto incluye todas las claves de la cuenta, no solo Sniper")
    if data_since and data_since > start:
        reasons.append(f"los datos de Sniper empiezan el {data_since}, después del inicio del periodo ({start})")
    currency = str(statement.get("currency") or "").upper()
    if currency == "EUR" and not usd_per_eur:
        reasons.append("falta el tipo de cambio USD/EUR (parámetro explícito)")
    gross_usd = None
    if statement.get("gross") is not None:
        gross_usd = statement["gross"] * usd_per_eur if currency == "EUR" and usd_per_eur else (
            statement["gross"] if currency == "USD" else None)
    return {"status": "pendiente" if reasons else "comparable", "reasons": reasons,
            "estimate_logged_usd": round(agg["usd"], 4), "estimate_recalc_usd": round(agg["usd_recalc"], 4),
            "calls": agg["calls"], "statement_gross_usd": None if gross_usd is None else round(gross_usd, 4),
            "statement": statement}


# ==================== VENTANAS DE TIEMPO ====================

def utc_since(days, now=None):
    now = now or datetime.now(timezone.utc)
    return (now - timedelta(days=int(days))).strftime("%Y-%m-%d %H:%M:%S")


def budget_limits_from_env(environ=None):
    """(tope diario, tope mensual) en USD: AI_DAILY_BUDGET_USD y AI_MONTHLY_BUDGET_USD (0.10 por defecto)."""
    env = os.environ if environ is None else environ
    return float(env.get("AI_DAILY_BUDGET_USD", "0.10")), float(env.get("AI_MONTHLY_BUDGET_USD", "0.10"))


def local_day_bounds_utc(local_now):
    """(día local 'YYYY-MM-DD', (inicio, fin) en UTC con el formato de created_at)."""
    start = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    end = (start + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return start.strftime("%Y-%m-%d"), tuple(d.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
                                             for d in (start, end))


def logged_spend(conn, bounds):
    """SUM(usd) de ai_cost_log en [inicio, fin): lo registrado, sin corregir el histórico legacy."""
    row = conn.execute("SELECT COALESCE(SUM(usd), 0.0) FROM ai_cost_log WHERE created_at >= ? AND created_at < ?",
                       tuple(bounds)).fetchone()
    return float(row[0]) if row and row[0] is not None else 0.0


def _has_column(conn, table, column):
    return column in {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def committed_spend(conn, bounds):
    """Gasto comprometido para el presupuesto en [inicio, fin) (4A.1). Filas F0.3: su usd (ya conservador). Filas
    legacy (cost_status NULL, tarifa antigua por subcadena, unas 4 veces por debajo): el máximo entre lo registrado y
    el recálculo con la tarifa verificada de su día, o con la cota máxima de la tabla si el modelo no tiene tarifa.
    Así el histórico infravalorado no amplía el presupuesto restante. No modifica ninguna fila."""
    if not _has_column(conn, "ai_cost_log", "cost_status"):
        return logged_spend(conn, bounds)
    row = conn.execute("SELECT COALESCE(SUM(usd), 0.0) FROM ai_cost_log WHERE cost_status IS NOT NULL "
                       "AND created_at >= ? AND created_at < ?", tuple(bounds)).fetchone()
    total = float(row[0] or 0.0)
    for model, day, t_in, t_out, usd in conn.execute(
            "SELECT model, substr(created_at, 1, 10), SUM(tokens_in), SUM(tokens_out), SUM(usd) FROM ai_cost_log "
            "WHERE cost_status IS NULL AND created_at >= ? AND created_at < ? GROUP BY 1, 2", tuple(bounds)):
        tariff, _priced, _reason = resolve_tariff(provider_of(model), model, None, day)
        # tokens_out legacy ya incluye el razonamiento (como en recalculated_usd)
        est, _parts = estimate_cost(tariff or ceiling_tariff(day),
                                    Usage(input_tokens=max(0, int(t_in or 0)), output_tokens=max(0, int(t_out or 0))))
        total += max(float(usd or 0.0), est)
    return total


def pending_reserved(conn, bounds):
    """Reservas aún sin liquidar hechas en [inicio, fin) (las caducadas también: se cargarán al menos por su cota)."""
    try:
        row = conn.execute("SELECT COALESCE(SUM(usd_reserved), 0.0) FROM ai_budget_reservations WHERE status = "
                           "'pending' AND created_at >= ? AND created_at < ?", tuple(bounds)).fetchone()
    except sqlite3.OperationalError as e:
        if "no such table" in str(e):
            return 0.0
        raise
    return float(row[0] or 0.0)


def budget_spend(conn, bounds):
    """Importe que cuenta contra el presupuesto en [inicio, fin): comprometido (committed_spend) + reservas
    pendientes. Es la única cifra del cortafuegos, de la reserva, de /estado, /costes y cost_report.py; la
    retención de ai_cost_log (60 días) cubre siempre el mes en curso."""
    return committed_spend(conn, bounds) + pending_reserved(conn, bounds)


def readonly_budget_snapshot(conn, local_now, daily_limit, monthly_limit):
    """Las mismas cifras que core_engine.ai_budget_snapshot sin importar core_engine (para el CLI en el host)."""
    day, day_bounds = local_day_bounds_utc(local_now)
    month_bounds = local_month_bounds_utc(local_now)
    return {"today": budget_spend(conn, day_bounds), "month": budget_spend(conn, month_bounds),
            "month_logged": logged_spend(conn, month_bounds), "reserved_pending": pending_reserved(conn, month_bounds),
            "daily_limit": daily_limit, "monthly_limit": monthly_limit, "day": day, "month_bounds_utc": month_bounds}


# ==================== RESERVA ATÓMICA DEL PRESUPUESTO (4A.1) ====================
# Antes de cada intento potencialmente facturable, una transacción BEGIN IMMEDIATE (un único escritor en toda la
# BD, entre procesos) suma gasto comprometido + reservas pendientes y, si cabe la cota del intento, inserta la
# reserva. La llamada de red va después, fuera de la transacción. La fila de ai_cost_log del intento liquida la
# reserva en SU MISMA transacción (settle_reservation), de modo que el importe nunca cuenta dos veces ni se pierde.

def _utc_text(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def sweep_expired_reservations(conn, now_epoch, now_utc_text=None):
    """Reservas pendientes caducadas (caída, reinicio o fallo al anotar el coste): se cargan como una fila
    'unknown' de ai_cost_log por su cota, con la fecha de la reserva. Nunca se liberan a 0. Debe ir dentro de una
    transacción de escritura del llamador. Devuelve cuántas resolvió."""
    try:
        rows = conn.execute(
            "SELECT reservation_id, created_at, usd_reserved, provider, model, call_type, platform, radar_id, item_key,"
            " request_id, attempt FROM ai_budget_reservations WHERE status = 'pending' AND expires_at <= ?",
            (float(now_epoch),)).fetchall()
    except sqlite3.OperationalError as e:
        if "no such table" in str(e):
            return 0
        raise
    settled_at = now_utc_text or _utc_text(datetime.now(timezone.utc))
    for rid, created, usd, provider, model, call_type, platform, radar_id, item_key, request_id, attempt in rows:
        conn.execute(
            "INSERT OR IGNORE INTO ai_cost_log (platform, radar_id, model, call_type, tokens_in, tokens_out, usd,"
            " created_at, item_key, provider, request_id, attempt, outcome, cost_status, reservation_id)"
            " VALUES (?, ?, ?, ?, 0, 0, ?, ?, ?, ?, ?, ?, 'abandoned', ?, ?)",
            (platform or "", radar_id or "", model or "", call_type or "unknown", float(usd), created, item_key,
             provider, request_id, attempt, COST_UNKNOWN, rid))
        conn.execute("UPDATE ai_budget_reservations SET status = 'expired', usd_charged = usd_reserved, settled_at = ?"
                     " WHERE reservation_id = ? AND status = 'pending'", (settled_at, rid))
    return len(rows)


def reserve_budget(conn, reservation_id, usd, daily_limit, monthly_limit, local_now, *, now_epoch=None,
                   ttl_s=RESERVATION_TTL_S, meta=None):
    """Reserva usd para un intento. Devuelve (True, '') o (False, motivo). La conexión no debe tener una
    transacción abierta: se abre BEGIN IMMEDIATE (espera según su busy_timeout) y se cierra aquí."""
    meta = dict(meta or {})
    usd = max(0.0, float(usd or 0.0))
    now_epoch = float(local_now.timestamp() if now_epoch is None else now_epoch)
    created = _utc_text(local_now)
    conn.execute("BEGIN IMMEDIATE")
    try:
        sweep_expired_reservations(conn, now_epoch, created)
        _day, day_bounds = local_day_bounds_utc(local_now)
        month_bounds = local_month_bounds_utc(local_now)
        month_spent = budget_spend(conn, month_bounds)
        if not math.isfinite(monthly_limit) or month_spent + usd > monthly_limit:
            conn.rollback()
            return False, f"Presupuesto IA mensual alcanzado ({month_spent:.6f}$ + {usd:.6f}$ / {monthly_limit:.2f}$)."
        day_spent = budget_spend(conn, day_bounds)
        if not math.isfinite(daily_limit) or day_spent + usd > daily_limit:
            conn.rollback()
            return False, f"Presupuesto IA diario alcanzado ({day_spent:.6f}$ + {usd:.6f}$ / {daily_limit:.2f}$)."
        conn.execute(
            "INSERT INTO ai_budget_reservations (reservation_id, created_at, expires_at, usd_reserved, status, provider,"
            " model, call_type, platform, radar_id, item_key, request_id, attempt, owner)"
            " VALUES (?, ?, ?, ?, 'pending', ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (reservation_id, created, now_epoch + float(ttl_s), usd, meta.get("provider"), meta.get("model"),
             meta.get("call_type"), meta.get("platform"), meta.get("radar_id"), meta.get("item_key"),
             meta.get("request_id"), meta.get("attempt"), meta.get("owner")))
        conn.commit()
        return True, ""
    except BaseException:
        conn.rollback()
        raise


def settle_reservation(c, reservation_id, usd, now_utc_text=None):
    """Liquida la reserva dentro de la transacción que anota el intento en ai_cost_log.
    Devuelve (usd a anotar, reservation_id de la fila) o (None, None) si ya estaba liquidada (no anotar otra vez).
    Sin reserva (llamadas sin cortafuegos o BD sin migrar): (usd, None)."""
    if not reservation_id:
        return usd, None
    try:
        row = c.execute("SELECT status, usd_charged FROM ai_budget_reservations WHERE reservation_id = ?",
                        (reservation_id,)).fetchone()
    except sqlite3.OperationalError as e:
        if "no such table" in str(e):
            return usd, None
        raise
    if row is None:
        return usd, None
    status, charged = row
    when = now_utc_text or _utc_text(datetime.now(timezone.utc))
    if status == "pending":
        cur = c.execute("UPDATE ai_budget_reservations SET status = 'settled', usd_charged = ?, settled_at = ? "
                        "WHERE reservation_id = ? AND status = 'pending'", (float(usd or 0.0), when, reservation_id))
        if cur.rowcount == 1:
            return usd, reservation_id
        return settle_reservation(c, reservation_id, usd, now_utc_text)  # la caducó otro proceso: ruta tardía
    if status == "expired":  # ya se cargó la cota como fila 'abandoned': solo la diferencia, nunca dos veces
        extra = max(0.0, float(usd or 0.0) - float(charged or 0.0))
        c.execute("UPDATE ai_budget_reservations SET status = 'settled_late', usd_charged = ?, settled_at = ? "
                  "WHERE reservation_id = ?", (float(charged or 0.0) + extra, when, reservation_id))
        return extra, f"{reservation_id}:late"
    return None, None


def purge_old_reservations(c, days=60):
    """Mantenimiento: borra reservas ya resueltas con más de `days` días (las pendientes nunca)."""
    try:
        c.execute("DELETE FROM ai_budget_reservations WHERE status != 'pending' AND created_at < ?",
                  (_utc_text(datetime.now(timezone.utc) - timedelta(days=int(days))),))
        return c.rowcount
    except sqlite3.OperationalError as e:
        if "no such table" in str(e):
            return 0
        raise


def local_month_bounds_utc(local_now):
    """Mes civil de la hora local dada (Europe/Madrid en el presupuesto) como límites UTC de created_at."""
    start = local_now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    end = start.replace(year=start.year + 1, month=1) if start.month == 12 else start.replace(month=start.month + 1)
    return tuple(d.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S") for d in (start, end))


# ==================== INFORME (compartido por tools/cost_report.py, /costes y /estado) ====================

def _totals(rows):
    return summarize_history(rows, group_keys=()).get((), summarize_history([{}], group_keys=())[()])


def build_cost_report(conn, days=7, now=None, budget=None, statements=None, usd_per_eur=None):
    """Datos del informe. Solo lectura. budget = cifras del cortafuegos (core_engine) para que informe y
    presupuesto usen la misma función: {"today", "month", "daily_limit", "monthly_limit", "month_bounds_utc"}."""
    now = now or datetime.now(timezone.utc)
    since = utc_since(days, now)
    recent = window_rows(conn, since)
    hist = history_rows(conn)
    days_seen = sorted(r["day"] for r in hist if r.get("day"))
    budget = dict(budget or {})
    if budget.get("month_bounds_utc"):
        month = _totals(window_rows(conn, *budget["month_bounds_utc"]))
        budget["month_recalc"] = month["usd_recalc"]
        budget["month_no_tariff"] = month["usd_no_tariff"]
    groups = {k: summarize_history(recent, (k,)) for k in ("provider", "model", "call_type", "radar_id", "platform")}
    return {
        "generated_at": now.strftime("%Y-%m-%d %H:%M UTC"), "days": int(days), "budget": budget,
        "recent": {"total": _totals(recent), "groups": groups, "statuses": status_breakdown(conn, since),
                   "items": item_costs(conn, since)},
        "history": {"first_day": days_seen[0] if days_seen else None, "last_day": days_seen[-1] if days_seen else None,
                    "by_month": summarize_history(hist, ("month",)), "total": _totals(hist),
                    "pending_rows": sum(1 for r in hist if r.get("source") == "pending")},
        "reconciliation": [reconcile(s, hist, usd_per_eur, days_seen[0] if days_seen else None)
                           for s in (statements or [])],
    }


def _usd(v):
    return f"{float(v or 0):.4f} $"


STATUS_LABELS = {"legacy": "legacy (tarifa por subcadena, anterior a F0.3)", COST_ESTIMATED: "estimado (tarifa verificada)",
                 COST_CONFIRMED: "confirmado por el proveedor", COST_UNVERIFIED: "NO verificado (cota máxima)",
                 COST_UNKNOWN: "consumo desconocido (cota)", COST_UNBILLED: "sin consumo (error 4xx/429)"}


def render_cost_report(rep, max_rows=8):
    """Texto del informe (Markdown sencillo, apto para Discord y terminal)."""
    L = []
    b = rep.get("budget") or {}
    if b:
        L.append("**Presupuesto (día y mes de Madrid, mismas cifras que el cortafuegos)**")
        if b.get("limits_note"):
            L.append(f"• {b['limits_note']}")
        if b.get("today") is not None:
            L.append(f"• Hoy: {_usd(b['today'])} de {_usd(b.get('daily_limit'))}")
        if b.get("month") is not None:
            L.append(f"• Mes: {_usd(b['month'])} de {_usd(b.get('monthly_limit'))}")
        if b.get("month_logged") is not None:
            L.append(f"  – registrado {_usd(b['month_logged'])}; el presupuesto carga el histórico legacy con la tarifa "
                     f"verificada (o la cota) y suma {_usd(b.get('reserved_pending'))} en reservas pendientes")
        if b.get("month_recalc") is not None:
            extra = (f" ({_usd(b['month_no_tariff'])} sin tarifa verificada, a su importe original)"
                     if b.get("month_no_tariff") else "")
            L.append(f"• Mes recalculado con tarifas verificadas (aparte, no cambia el registro): "
                     f"{_usd(b['month_recalc'])}{extra}")
        L.append("")
    r = rep["recent"]
    t = r["total"]
    L.append(f"**Ventana reciente: últimos {rep['days']} días (ai_cost_log)**")
    L.append(f"• {t['calls']} llamadas con uso · {t['tokens_in']:,} tok entrada ({t['tokens_img']:,} de imagen, ya "
             f"incluidos) · {t['tokens_out']:,} tok salida (incluye razonamiento)")
    L.append(f"• Registrado: {_usd(t['usd'])} · recalculado con tarifas verificadas: {_usd(t['usd_recalc'])}")
    if t["calls_unknown"] or t["calls_failed"] or t["calls_unverified"]:
        L.append(f"• Intentos fallidos sin consumo: {t['calls_failed']} · consumo desconocido: {t['calls_unknown']} "
                 f"({_usd(t['usd_unknown'])} de cota) · sin tarifa verificada: {t['calls_unverified']} "
                 f"({_usd(t['usd_unverified'])} de cota)")
    for st in r["statuses"]:
        L.append(f"  – {STATUS_LABELS.get(st['status'], st['status'])}: {st['rows']} filas, {_usd(st['usd'])}")
    titles = {"provider": "Proveedor", "model": "Modelo", "call_type": "Tipo de análisis", "radar_id": "Radar",
              "platform": "Plataforma"}
    for key, title in titles.items():
        g = sorted(r["groups"][key].items(), key=lambda kv: -kv[1]["usd_recalc"])[:max_rows]
        if not g:
            continue
        L.append(f"\n**Por {title.lower()}** (registrado → recalculado)")
        for (name,), a in g:
            L.append(f"• {str(name or '—')[:48]}: {a['calls']} ll. · {_usd(a['usd'])} → {_usd(a['usd_recalc'])}")
    it = r["items"]
    if it["rows_total"]:
        pct = 100.0 * it["rows_with_item"] / it["rows_total"] if it["rows_total"] else 0
        L.append(f"\n**Coste por anuncio** ({it['items']} anuncios; {pct:.0f}% de las filas F0.3 con anuncio)")
        for row in it["by_radar"][:max_rows]:
            L.append(f"• {str(row['radar_id'] or '—')[:40]}: {_usd(row['usd_per_item'])} por anuncio ({row['items']})")
    h = rep["history"]
    L.append(f"\n**Histórico conservado (ai_cost_daily + {h['pending_rows']} grupos aún sin agregar; días UTC)**")
    L.append(f"• Desde {h['first_day'] or '—'} hasta {h['last_day'] or '—'}: {h['total']['calls']} llamadas · "
             f"registrado {_usd(h['total']['usd'])} · recalculado {_usd(h['total']['usd_recalc'])}")
    for (month,), a in sorted(h["by_month"].items())[-max_rows:]:
        L.append(f"• {month}: {a['calls']} ll. · {_usd(a['usd'])} → {_usd(a['usd_recalc'])}")
    if rep.get("reconciliation"):
        L.append("\n**Conciliación con extractos del proveedor** (no modifica el presupuesto)")
        for c in rep["reconciliation"]:
            s = c["statement"]
            L.append(f"• {s.get('provider')} {s['period_start']}→{s['period_end']} ({s.get('scope')}): bruto "
                     f"{s.get('gross')} {s.get('currency')}, créditos {s.get('credits')}, neto {s.get('net')} · "
                     f"estimación Sniper {_usd(c['estimate_recalc_usd'])} (registrada {_usd(c['estimate_logged_usd'])})"
                     f" · estado: **{c['status']}**")
            for reason in c["reasons"]:
                L.append(f"  – {reason}")
    L.append("\nRecalculado = estimación aparte con las tarifas oficiales del "
             f"{PRICING_VERIFIED_AT}; los importes registrados no se modifican.")
    return "\n".join(L)
