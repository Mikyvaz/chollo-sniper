# -*- coding: utf-8 -*-
"""Estado persistente de las evaluaciones (4A.1).

Tres capas separadas, compartidas por los escáneres de Wallapop y Vinted (un único módulo, sin dependencias del
resto de la aplicación, solo biblioteca estándar):

A. Observación global del anuncio: `market_seen_items` (una fila por plataforma e id). Guarda el último precio y la
   disponibilidad observados (seen | reserved | sold), la huella del contenido y, si lo hay, un veredicto que vale
   para cualquier radar (fraude, sin envío, ficha no disponible). `first_seen_at` NULL marca las filas anteriores a
   4A.1 (y el arranque en frío): cuentan como decididas para TODOS los radares, así el despliegue no reevalúa el
   histórico; solo un cambio relevante (rebaja, tope cruzado, fin de la reserva, contenido) las vuelve a abrir.
B. Evaluación por radar: `radar_evaluations` (plataforma, anuncio, radar). Cada radar decide por su cuenta y con su
   propia revisión: un descarte de un radar no impide que otro evalúe el mismo anuncio. La misma fila es la cola
   persistente de evaluaciones aplazadas (sin cola aparte):
       pending     -> registrada o devuelta sin decidir (se reintenta en cuanto vuelva a aparecer)
       evaluating  -> reclamada por un proceso hasta claim_until (concesión); caducada = abandonada y recuperable
       deferred    -> fallo temporal (presupuesto, proveedor de IA, ficha): motivo, intentos y siguiente intento
       rejected    -> evaluación completa sin oportunidad (definitiva para esa revisión)
       evaluated   -> evaluación completa con oportunidad (aprobada; avisada o ya avisada por otro radar)
       expired     -> aplazada demasiado tiempo o demasiados intentos, o anuncio no disponible. NO es un rechazo:
                      una rebaja, un tope cruzado o un cambio de contenido la reabren
   La recuperación es pasiva: un aplazado se reevalúa cuando su radar lo vuelve a ver en los resultados, que dan el
   precio y la reserva actuales sin peticiones extra a la plataforma.
C. Notificación: `notification_claims` reclama de forma atómica el aviso de un anuncio (un único aviso aunque dos
   radares o dos procesos lo aprueben a la vez). La entrega persistente (outbox) es 4A.2.

Versionado (preparación de 4B): cada decisión guarda `criteria_version` (huella de la configuración del radar que
influye en la decisión), `pipeline_version` y, en `outcome_json`, la identificación del producto aparte de la
decisión económica. 4A.1 NO reevalúa por cambio de criterios (sería una reevaluación masiva en cada despliegue).

Tiempos en segundos epoch (REAL). Cada escritura es una transacción corta; ninguna se mantiene durante red.
"""
import hashlib
import html
import json
import os
import re
import sqlite3
import threading
import time
import unicodedata
from dataclasses import dataclass, field

# ==================== ESQUEMA (migración aditiva) ====================

MARKET_SEEN_COLUMNS = (
    ("first_seen_at", "REAL"),    # NULL = fila anterior a 4A.1 o arranque en frío: decidida para todos los radares
    ("content_sig", "TEXT"),      # huella del contenido observado (NULL = desconocida, nunca «cambiada»)
    ("released_at", "REAL"),      # última vez que pasó de reservado a disponible
    ("item_verdict", "TEXT"),     # veredicto válido para cualquier radar: fraud | not_shippable | unavailable
    ("verdict_price", "REAL"),    # precio del veredicto (una rebaja relevante lo invalida)
)

RADAR_EVALUATIONS_SQL = """CREATE TABLE IF NOT EXISTS radar_evaluations (
    platform TEXT NOT NULL,
    item_id TEXT NOT NULL,
    radar_id TEXT NOT NULL,
    status TEXT NOT NULL,
    stage TEXT,
    reason TEXT,
    price REAL,
    cap REAL,
    content_sig TEXT,
    criteria_version TEXT,
    pipeline_version TEXT,
    outcome_json TEXT,
    revision INTEGER NOT NULL DEFAULT 0,
    content_revisions INTEGER NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 0,
    defer_reason TEXT,
    deferred_since REAL,
    next_attempt_at REAL,
    claimed_by TEXT,
    claim_until REAL,
    row_version INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    decided_at REAL,
    recovered INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (platform, item_id, radar_id)
)"""

NOTIFICATION_CLAIMS_SQL = """CREATE TABLE IF NOT EXISTS notification_claims (
    platform TEXT NOT NULL,
    item_id TEXT NOT NULL,
    radar_id TEXT,
    price REAL,
    claimed_by TEXT,
    claimed_at REAL NOT NULL,
    PRIMARY KEY (platform, item_id)
)"""

# 4B: 'observed' = radar en modo observación (ai_mode: "off"): pasó los filtros deterministas y se anotó sin IA ni
# aviso. Es definitiva para su revisión como 'rejected', pero NO es una oportunidad evaluada.
FINAL_STATUSES = ("rejected", "evaluated", "expired", "observed")

# 4B: motivo estructurado por etapa cuando el escáner no da uno más fino (text_rules.REJECT_REASONS)
STAGE_REASON_CODES = {
    "stale": "stale", "fraud": "fraud_risk", "image_fraud": "fraud_risk", "prescreen_fraud": "fraud_risk",
    "not_shippable": "not_shippable", "already_alerted": "already_alerted", "pre_cex": "insufficient_margin",
    "valuation": "valuation", "semantic_duplicate": "duplicate", "prescreen": "ai_prescreen", "vision": "ai_vision",
    "unavailable": "unavailable", "unclassified": "unclassified", "classifier": "classifier",
    "observation": "observation", "alerted": "alerted", "notified_elsewhere": "notified_elsewhere",
}
CLAIM_LEASE_S = 300.0                 # > peor evaluación (Puerta 1 10 s + visión 2×20 s + CeX + aviso)
NOTIFY_WINDOW_S = 48 * 3600.0         # como is_duplicate_recent_deal
MAX_CONTENT_REVISIONS = 3             # reevaluaciones por cambio de contenido (evita el ping-pong de ediciones)
RETENTION_S = 45 * 86400.0            # como market_seen_items
# Política de aplazamiento por motivo: (espera inicial s, espera máxima s, intentos máx. o None, caducidad s)
DEFER_POLICY = {
    "budget": (600.0, 600.0, None, 36 * 3600.0),     # pausa de presupuesto: no es un fallo del anuncio
    "ai_error": (120.0, 3600.0, 6, 24 * 3600.0),     # proveedor caído, timeout, respuesta vacía
    "details": (60.0, 900.0, 3, 6 * 3600.0),         # ficha de Vinted no disponible
}
MAX_RECOVERIES_PER_TASK = 3  # aplazados que un sondeo puede reevaluar (los nuevos van antes, ver los escáneres)


def ensure_schema(conn):
    """Idempotente; tolera que otro contenedor migre a la vez. No toca filas existentes (sin reevaluación masiva)."""
    c = conn.cursor()
    existing = {r[1] for r in c.execute("PRAGMA table_info(market_seen_items)")}
    if existing:
        for name, decl in MARKET_SEEN_COLUMNS:
            if name not in existing:
                try:
                    c.execute(f"ALTER TABLE market_seen_items ADD COLUMN {name} {decl}")
                except sqlite3.OperationalError as e:
                    if "duplicate column" not in str(e).lower():
                        raise
    c.execute(RADAR_EVALUATIONS_SQL)
    re_cols = {r[1] for r in c.execute("PRAGMA table_info(radar_evaluations)")}
    for name, decl in (("recovered", "INTEGER NOT NULL DEFAULT 0"),  # 4A.2: aplazado que llegó a decidirse
                       ("reason_code", "TEXT")):                     # 4B: motivo estructurado (REJECT_REASONS)
        if name not in re_cols:
            try:
                c.execute(f"ALTER TABLE radar_evaluations ADD COLUMN {name} {decl}")
            except sqlite3.OperationalError as e:
                if "duplicate column" not in str(e).lower():
                    raise
    c.execute(NOTIFICATION_CLAIMS_SQL)
    c.execute("CREATE INDEX IF NOT EXISTS idx_radar_eval_status ON radar_evaluations(status, next_attempt_at)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_radar_eval_updated ON radar_evaluations(updated_at)")
    conn.commit()


# ==================== HUELLAS ====================

def _norm(text):
    t = html.unescape(str(text or "")).lower()
    t = re.sub(r"https?://\S+", " ", t)
    return " ".join(re.sub(r"[^\w]+", " ", t).split())


def _fold(text):
    """_norm sin tildes ni diacríticos: «Cámara» = «camara» (variación de formato, no de contenido)."""
    t = unicodedata.normalize("NFKD", _norm(text))
    return "".join(ch for ch in t if not unicodedata.combining(ch))


def _legacy_signature(*parts):
    """Huella de 4A.1 (16 hex sobre las partes no vacías). Se sigue calculando para comparar con las guardadas."""
    text = "\n".join(_norm(p) for p in parts if p)
    if not text.strip():
        return None
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]


def _h(text):
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:10]


def content_signature(title, *body):
    """Huella del contenido visible, por partes (4A.2): «v2:<título>:<cuerpo>:<4A.1 completa>:<4A.1 título>».

    El cuerpo (descripción en Wallapop; marca y estado en Vinted) solo se firma si la búsqueda lo trae: si falta,
    queda «-» y la observación es PARCIAL. Una observación parcial nunca cuenta como cambio de contenido (la
    búsqueda a veces llega sin descripción). Las dos huellas de 4A.1 permiten comparar con lo guardado antes de
    4A.2 sin reescribir nada. None si no hay título ni cuerpo."""
    body = [p for p in body if p and _norm(p)]
    t, b = _fold(title), "\n".join(_fold(p) for p in body)
    if not t and not b:
        return None
    full = _legacy_signature(title, *body) if body else None
    only_title = _legacy_signature(title) if t else None
    return ":".join(["v2", _h(t) if t else "-", _h(b) if b else "-", full or "-", only_title or "-"])


def _parse_sig(sig):
    """(versión, título, cuerpo, 4A.1 completa, 4A.1 título); None si no hay huella."""
    if not sig:
        return None
    if str(sig).startswith("v2:"):
        parts = (str(sig).split(":") + ["-"] * 5)[1:5]
        return ("v2",) + tuple(None if p == "-" else p for p in parts)
    return ("v1", None, None, str(sig), None)  # huella de 4A.1: no se sabe si incluía el cuerpo


def signature_changed(stored, current):
    """¿Cambio REAL de contenido entre la huella guardada y la observada? Solo compara las partes presentes en las
    dos: una observación parcial (sin cuerpo) o una huella guardada en otro formato sin parte comparable nunca es
    un cambio. Contra una huella de 4A.1 (que pudo firmarse con o sin cuerpo) hace falta que la observación actual
    sea completa y no coincida con ninguna de las dos variantes."""
    old, new = _parse_sig(stored), _parse_sig(current)
    if old is None or new is None or new[0] != "v2":
        return False
    if old[0] == "v1":
        if new[3] is None:  # observación parcial: no comparable con una huella de 4A.1
            return False
        return old[3] not in (new[3], new[4])
    if old[1] and new[1] and old[1] != new[1]:
        return True
    return bool(old[2] and new[2] and old[2] != new[2])


def merge_signature(stored, current):
    """Huella a guardar: la actual, completada con las partes que la actual no trae (una observación parcial no
    borra el cuerpo conocido). Una huella de 4A.1 se sustituye por la actual."""
    old, new = _parse_sig(stored), _parse_sig(current)
    if new is None:
        return stored
    if old is None or old[0] != "v2" or new[0] != "v2":
        return current
    t = new[1] or old[1]
    b, full = (new[2], new[3]) if new[2] else (old[2], old[3])
    only_title = new[4] or old[4]
    return ":".join(["v2"] + [p or "-" for p in (t, b, full, only_title)])


_CRITERIA_EXCLUDED = {"name", "tier", "enabled", "platforms", "keywords", "wallapop_keywords", "vinted_keywords",
                      "multi_keywords", "est_resale", "cex_cash_ref", "offer_sniping", "scheduling", "interval_s"}


def criteria_version(target):
    """Huella de la configuración del radar que influye en la decisión (topes, listas, guía, reglas). Se guarda con
    cada decisión; no dispara reevaluaciones en 4A.1."""
    if not isinstance(target, dict):
        return None
    relevant = {k: v for k, v in target.items() if k not in _CRITERIA_EXCLUDED}
    blob = json.dumps(relevant, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()[:12]


def _num(v):
    try:
        f = float(v)
        return f if f > 0 else None
    except (TypeError, ValueError):
        return None


def radar_caps(target):
    """Topes del radar (max_price, direct_buy_max_price y topes por submodelo), de menor a mayor."""
    if not isinstance(target, dict):
        return []
    caps = {_num(target.get("max_price")), _num(target.get("direct_buy_max_price"))}
    sub = target.get("submodel_price_caps")
    values = sub.values() if isinstance(sub, dict) else (sub if isinstance(sub, list) else [])
    for v in values:
        caps.add(_num(v.get("max_price") if isinstance(v, dict) else v))
    return sorted(c for c in caps if c)


# ==================== CAPA A: OBSERVACIÓN GLOBAL ====================

@dataclass
class Observation:
    platform: str
    item_id: str
    price: float
    state: str                 # seen | reserved | sold
    legacy: bool               # decidida para todos los radares (anterior a 4A.1 o arranque en frío)
    is_new: bool
    ref_price: float | None    # legacy: precio de su decisión
    content_sig: str | None    # actual
    ref_sig: str | None        # legacy: huella de referencia (primera observada)
    released_at: float | None
    item_verdict: str | None
    verdict_price: float | None


def observe(conn, platform, item_id, title, price, *, reserved=False, sold=False, content_sig=None, now=None):
    """Registra lo observado en la búsqueda y devuelve la observación. Solo escribe si es nuevo o cambia el estado,
    el precio o la huella (los anuncios repetidos en cada sondeo no generan escrituras)."""
    now = time.time() if now is None else float(now)
    plat, sid, price = str(platform).upper(), str(item_id), float(price or 0.0)
    state = "sold" if sold else ("reserved" if reserved else "seen")
    row = conn.execute("SELECT price, state, first_seen_at, content_sig, released_at, item_verdict, verdict_price "
                       "FROM market_seen_items WHERE platform = ? AND item_id = ?", (plat, sid)).fetchone()
    if row is None:
        conn.execute("INSERT OR IGNORE INTO market_seen_items (platform, item_id, title, price, state, seen_at, "
                     "first_seen_at, content_sig) VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP, ?, ?)",
                     (plat, sid, title, price, state, now, content_sig))
        conn.commit()
        return Observation(plat, sid, price, state, False, True, None, content_sig, None, None, None, None)
    old_price, old_state, first_seen, old_sig, released_at, verdict, verdict_price = row
    old_state = str(old_state or "seen").strip().lower() or "seen"
    legacy = first_seen is None
    sets, params = [], []
    if old_state == "reserved" and state == "seen":
        released_at = now
        sets.append("released_at = ?")
        params.append(now)
    if state != old_state:
        sets.append("state = ?")
        params.append(state)
    if not legacy and abs(float(old_price or 0.0) - price) > 1e-9:
        sets += ["price = ?", "title = ?"]
        params += [price, title]
    # Legacy: la huella guardada es la referencia; solo se completa (o se pasa al formato v2) si no hay cambio real,
    # para que un cambio se siga detectando hasta que el radar lo evalúe. El resto: la última observada, completada.
    if content_sig and not (legacy and signature_changed(old_sig, content_sig)):
        new_sig = merge_signature(old_sig, content_sig)
        if new_sig != old_sig:
            sets.append("content_sig = ?")
            params.append(new_sig)
    if sets:
        conn.execute(f"UPDATE market_seen_items SET {', '.join(sets)} WHERE platform = ? AND item_id = ?",
                     params + [plat, sid])
        conn.commit()
    ref_sig = (old_sig or content_sig) if legacy else None
    return Observation(plat, sid, price, state, legacy, False, float(old_price or 0.0) if legacy else None,
                       content_sig, ref_sig, released_at, verdict, verdict_price)


def set_item_verdict(conn, platform, item_id, verdict, price):
    """Veredicto válido para cualquier radar (fraude, sin envío, ficha no disponible)."""
    conn.execute("UPDATE market_seen_items SET item_verdict = ?, verdict_price = ?, seen_at = CURRENT_TIMESTAMP "
                 "WHERE platform = ? AND item_id = ?", (verdict, float(price or 0.0), str(platform).upper(),
                                                         str(item_id)))
    conn.commit()


def mark_cold_start(conn, platform, item_id, title, price):
    """Arranque en frío (BD vacía): visto para todos los radares, como una fila anterior a 4A.1."""
    conn.execute("INSERT OR IGNORE INTO market_seen_items (platform, item_id, title, price, state, seen_at) "
                 "VALUES (?, ?, ?, ?, 'seen', CURRENT_TIMESTAMP)",
                 (str(platform).upper(), str(item_id), title, float(price or 0.0)))
    conn.commit()


# ==================== CAPA B: EVALUACIÓN POR RADAR ====================

@dataclass
class Decision:
    action: str                       # evaluate | skip
    reason: str
    platform: str
    item_id: str
    radar_id: str
    row_version: int | None = None    # None = sin fila (se insertará al reclamar)
    price_drop_info: dict | None = None
    was_deferred: bool = False        # recuperación: sin alerta flash y sin filtro de antigüedad
    defer_reason: str | None = None
    row: dict = field(default_factory=dict)


def _drop_info(old_price, new_price, drop_pct, drop_eur, caps):
    """(info de rebaja o None, motivo). Rebaja relevante = umbral general (pct y €) o cruce de un tope del radar."""
    if not old_price or old_price <= 0 or new_price <= 0 or new_price >= old_price:
        return None, None
    diff = old_price - new_price
    pct = diff / old_price * 100.0
    info = {"old_price": old_price, "new_price": new_price, "drop_eur": diff, "drop_pct": round(pct)}
    if diff >= drop_eur and pct >= drop_pct:
        return info, "price_drop"
    if any(new_price <= cap < old_price for cap in caps):
        return dict(info, cap_crossed=True), "cap_crossed"
    return None, None


def _load_row(conn, platform, item_id, radar_id):
    cur = conn.execute("SELECT * FROM radar_evaluations WHERE platform = ? AND item_id = ? AND radar_id = ?",
                       (platform, item_id, radar_id))
    row = cur.fetchone()
    return dict(zip([d[0] for d in cur.description], row)) if row else None


def decide(conn, obs, target, *, drop_pct=15.0, drop_eur=10.0, now=None, budget_paused=None):
    """¿Tiene que evaluar este radar el anuncio ahora? Sin escrituras."""
    now = time.time() if now is None else float(now)
    radar_id = str((target or {}).get("id") or "")
    base = dict(platform=obs.platform, item_id=obs.item_id, radar_id=radar_id)
    if obs.state in ("reserved", "sold"):
        return Decision("skip", obs.state, **base)
    caps = radar_caps(target)
    row = _load_row(conn, obs.platform, obs.item_id, radar_id)

    if obs.item_verdict and (row is None or row["status"] in FINAL_STATUSES):
        info, why = _drop_info(obs.verdict_price, obs.price, drop_pct, drop_eur, caps)
        if not why:
            return Decision("skip", f"item_{obs.item_verdict}", **base)
    if row is None:
        if not obs.legacy:
            return Decision("evaluate", "new", **base)
        info, why = _drop_info(obs.ref_price, obs.price, drop_pct, drop_eur, caps)
        if why:
            return Decision("evaluate", why, price_drop_info=info, **base)
        if obs.released_at:
            return Decision("evaluate", "reservation_released", **base)
        if signature_changed(obs.ref_sig, obs.content_sig):
            return Decision("evaluate", "content_changed", **base)
        return Decision("skip", "legacy", **base)

    common = dict(base, row_version=row["row_version"], row=row)
    status = row["status"]
    if status == "evaluating":
        if (row["claim_until"] or 0) > now:
            return Decision("skip", "claimed", **common)
        return Decision("evaluate", "abandoned", was_deferred=True, defer_reason=row["defer_reason"], **common)
    if status in ("pending", "deferred"):
        if status == "deferred" and (row["next_attempt_at"] or 0) > now:
            return Decision("skip", "backoff", **common)
        if row["defer_reason"] == "budget" and budget_paused is not None and budget_paused():
            return Decision("skip", "budget_paused", **common)
        info, _why = _drop_info(row["price"], obs.price, drop_pct, drop_eur, caps)
        return Decision("evaluate", "deferred_due" if status == "deferred" else "pending", price_drop_info=info,
                        was_deferred=True, defer_reason=row["defer_reason"], **common)

    # Decidida (rejected | evaluated | expired): solo un cambio relevante la reabre
    info, why = _drop_info(row["price"], obs.price, drop_pct, drop_eur, caps)
    if not why and row["cap"] and (row["price"] or 0) > row["cap"] and caps and obs.price <= max(caps):
        info, why = {"old_price": row["price"], "new_price": obs.price,
                     "drop_eur": max(0.0, (row["price"] or 0) - obs.price),
                     "drop_pct": round(max(0.0, (row["price"] - obs.price) / row["price"] * 100.0)),
                     "cap_crossed": True}, "cap_crossed"   # el propietario subió el tope
    if why:
        return Decision("evaluate", why, price_drop_info=info, **common)
    if obs.released_at and obs.released_at > (row["decided_at"] or 0):
        return Decision("evaluate", "reservation_released", **common)
    if signature_changed(row["content_sig"], obs.content_sig) and row["content_revisions"] < MAX_CONTENT_REVISIONS:
        return Decision("evaluate", "content_changed", **common)
    return Decision("skip", status, **common)


def claim(conn, decision, owner, *, now=None, lease_s=CLAIM_LEASE_S, price=None, content_sig=None):
    """Reclama la evaluación (compare-and-set sobre row_version): solo un proceso gana aunque dos decidan a la vez.
    Devuelve True si este proceso la ha reclamado."""
    now = time.time() if now is None else float(now)
    content_rev = 1 if decision.reason == "content_changed" else 0
    if decision.row_version is None:
        cur = conn.execute(
            "INSERT OR IGNORE INTO radar_evaluations (platform, item_id, radar_id, status, price, content_sig, "
            "revision, content_revisions, claimed_by, claim_until, row_version, created_at, updated_at) "
            "VALUES (?, ?, ?, 'evaluating', ?, ?, 1, ?, ?, ?, 1, ?, ?)",
            (decision.platform, decision.item_id, decision.radar_id, price, content_sig, content_rev, owner,
             now + lease_s, now, now))
    else:
        cur = conn.execute(
            "UPDATE radar_evaluations SET status = 'evaluating', claimed_by = ?, claim_until = ?, "
            "revision = revision + 1, content_revisions = content_revisions + ?, row_version = row_version + 1, "
            "updated_at = ? WHERE platform = ? AND item_id = ? AND radar_id = ? AND row_version = ?",
            (owner, now + lease_s, content_rev, now, decision.platform, decision.item_id, decision.radar_id,
             decision.row_version))
    won = cur.rowcount == 1
    conn.commit()
    if won:
        decision.row_version = (decision.row_version or 0) + 1
    return won


def _update_owned(conn, decision, owner, sets, params, now):
    """Actualiza la fila solo si sigue reclamada por este proceso (otro pudo recuperarla tras caducar)."""
    cur = conn.execute(
        f"UPDATE radar_evaluations SET {', '.join(sets)}, claimed_by = NULL, claim_until = NULL, "
        "row_version = row_version + 1, updated_at = ? WHERE platform = ? AND item_id = ? AND radar_id = ? "
        "AND row_version = ? AND claimed_by = ?",
        list(params) + [now, decision.platform, decision.item_id, decision.radar_id, decision.row_version, owner])
    ok = cur.rowcount == 1
    conn.commit()
    if ok:
        decision.row_version += 1
    return ok


def finish(conn, decision, owner, status, *, stage, reason="", price=None, cap=None, content_sig=None,
           criteria=None, pipeline_version=None, outcome=None, now=None, reason_code=None):
    """Decisión definitiva para esta revisión: rejected | evaluated | expired."""
    assert status in FINAL_STATUSES, status
    now = time.time() if now is None else float(now)
    content_sig = merge_signature((decision.row or {}).get("content_sig"), content_sig)
    sets = ["status = ?", "stage = ?", "reason = ?", "price = ?", "cap = ?", "content_sig = COALESCE(?, content_sig)",
            "criteria_version = ?", "pipeline_version = ?", "outcome_json = ?", "attempts = 0", "defer_reason = NULL",
            "deferred_since = NULL", "next_attempt_at = NULL", "decided_at = ?", "recovered = ?", "reason_code = ?"]
    params = [status, stage, str(reason or "")[:200], price, cap, content_sig, criteria, pipeline_version,
              json.dumps(outcome, ensure_ascii=False, separators=(",", ":"), default=str) if outcome else None, now,
              1 if decision.was_deferred else 0, reason_code or STAGE_REASON_CODES.get(stage, stage)]
    return _update_owned(conn, decision, owner, sets, params, now)


def defer(conn, decision, owner, reason, *, price=None, content_sig=None, now=None):
    """Fallo temporal: backoff por motivo; al agotar intentos o caducar pasa a 'expired' (nunca a 'rejected').
    Devuelve el estado resultante ('deferred' | 'expired') o None si la reclamación ya no era de este proceso."""
    now = time.time() if now is None else float(now)
    first_wait, max_wait, max_attempts, ttl = DEFER_POLICY.get(reason, DEFER_POLICY["ai_error"])
    row = _load_row(conn, decision.platform, decision.item_id, decision.radar_id) or {}
    content_sig = merge_signature(row.get("content_sig"), content_sig)
    same = row.get("defer_reason") == reason
    attempts = (int(row.get("attempts") or 0) if same else 0) + (0 if reason == "budget" else 1)
    since = row.get("deferred_since") if row.get("deferred_since") else now
    if (max_attempts is not None and attempts >= max_attempts) or now - since >= ttl:
        sets = ["status = 'expired'", "stage = 'deferred'", "reason = ?", "price = COALESCE(?, price)",
                "attempts = ?", "decided_at = ?", "next_attempt_at = NULL", "reason_code = ?"]
        ok = _update_owned(conn, decision, owner, sets, [f"{reason}: agotado", price, attempts, now,
                                                         f"expired_{reason}"], now)
        return "expired" if ok else None
    wait = min(max_wait, first_wait * (2 ** max(0, attempts - 1)))
    sets = ["status = 'deferred'", "defer_reason = ?", "attempts = ?", "deferred_since = ?", "next_attempt_at = ?",
            "price = COALESCE(?, price)", "content_sig = COALESCE(?, content_sig)"]
    ok = _update_owned(conn, decision, owner, sets, [reason, attempts, since, now + wait, price, content_sig], now)
    return "deferred" if ok else None


def release(conn, decision, owner, *, now=None):
    """Devuelve la reclamación sin decidir (p. ej. pausa de la plataforma a mitad): 'pending', sin penalizar."""
    now = time.time() if now is None else float(now)
    return _update_owned(conn, decision, owner, ["status = 'pending'"], [], now)


# ==================== 5B.1: MUESTRA DE RECHAZADOS (apagada por defecto) ====================
# Vision Evals y la revisión del clasificador no pueden salir solo de las alertas aceptadas. Con config.json →
# "eval_capture": {"enabled": true}, el escáner anota una muestra de los anuncios que YA estaba descartando, con lo que
# ya tenía en memoria: ni peticiones, ni descargas, ni IA. Las fotos se recogen después, con autorización.

CAPTURE_STAGES = frozenset({"filters", "filters_description", "classifier", "prescreen", "vision", "observation"})
# En los filtros deterministas solo interesa lo que enseña algo sobre el producto, no precios ni listas negras
CAPTURE_FILTER_CODES = frozenset({"accessory", "empty_box", "loose_game", "not_main_product", "defective",
                                  "category_mismatch"})
_capture_lock = threading.Lock()
_capture_state = {}  # fichero -> (anuncios ya anotados, anotados por (radar, etapa))


def capture_context(config, directory, platform, item_id, radar_id, title, description, price, urls):
    """Datos del anuncio para la muestra, o None si está apagada (por defecto). El fichero queda en `directory`
    (data/, fuera de Git)."""
    cfg = (config or {}).get("eval_capture") if isinstance(config, dict) else None
    if not (isinstance(cfg, dict) and cfg.get("enabled") is True):
        return None
    return {"path": os.path.join(directory, f"eval_capture.{str(platform).lower()}.jsonl"),
            "per_bucket": int(cfg.get("per_bucket", 5)), "max_total": int(cfg.get("max_total", 150)),
            "platform": str(platform), "item_id": str(item_id), "radar_id": str(radar_id), "title": title,
            "description": description, "price": price, "urls": list(urls or [])}


def _capture_load(path):
    keys, buckets = set(), {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                try:
                    r = json.loads(line)
                    keys.add(f"{r['platform']}:{r['item_id']}")
                    b = (r["radar_id"], r["stage"])
                    buckets[b] = buckets.get(b, 0) + 1
                except (ValueError, KeyError, TypeError):
                    continue
    return keys, buckets


def capture_rejected(sample, stage, code=None):
    """Anota un descarte en la muestra, con topes por (radar, etapa) y total, sin repetir anuncio. Nunca lanza."""
    try:
        if stage not in CAPTURE_STAGES or (stage.startswith("filters") and code not in CAPTURE_FILTER_CODES):
            return False
        from text_rules import anonymize_listing_text
        urls = [u for u in sample.get("urls") or [] if isinstance(u, str) and u.startswith("https://")][:3]
        if not urls:
            return False
        path, key = sample["path"], f"{sample['platform']}:{sample['item_id']}"
        with _capture_lock:
            if path not in _capture_state:
                _capture_state[path] = _capture_load(path)
            keys, buckets = _capture_state[path]
            bucket = (sample["radar_id"], stage)
            if key in keys or len(keys) >= sample["max_total"] or buckets.get(bucket, 0) >= sample["per_bucket"]:
                return False
            row = {"platform": sample["platform"], "item_id": sample["item_id"], "radar_id": sample["radar_id"],
                   "stage": stage, "code": code, "price": sample.get("price"),
                   "title": anonymize_listing_text(sample.get("title") or ""),
                   "description": anonymize_listing_text(sample.get("description") or "", max_len=800),
                   "image_urls": urls, "captured_at": int(time.time())}
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            keys.add(key)
            buckets[bucket] = buckets.get(bucket, 0) + 1
        return True
    except Exception as e:  # la muestra nunca rompe el embudo
        print(f"[EVAL_CAPTURE] no anotado ({type(e).__name__}: {e})")
        return False


class ItemEvaluation:
    """Una evaluación reclamada por el escáner. Cada salida del embudo la cierra con reject/approve/defer/release;
    close_if_open() es la red de seguridad al pasar al siguiente anuncio."""

    def __init__(self, conn, decision, owner, target, price, content_sig, pipeline_version=None, now=None):
        self.conn, self.decision, self.owner = conn, decision, owner
        self.now = now  # reloj fijo solo en pruebas; None = hora real en cada cierre
        self.target, self.price, self.content_sig = target or {}, float(price or 0.0), content_sig
        self.pipeline_version = pipeline_version
        self.open = True
        self.outcome = {}
        self.sample = None  # 5B.1: capture_context(), solo si la muestra está activada

    def _cap(self):
        caps = radar_caps(self.target)
        return _num(self.target.get("max_price")) or (max(caps) if caps else None)

    def _finish(self, status, stage, reason, conn=None, code=None):
        if not self.open:
            return False
        self.open = False
        if self.sample and status in ("rejected", "observed"):
            capture_rejected(self.sample, stage, code)
        return finish(conn if conn is not None else self.conn, self.decision, self.owner, status, stage=stage, reason=reason, price=self.price,
                      cap=self._cap(), content_sig=self.content_sig, criteria=criteria_version(self.target),
                      pipeline_version=self.pipeline_version, outcome=self.outcome or None, now=self.now,
                      reason_code=code)

    def reject(self, stage, reason="", item_verdict=None, code=None):
        """code: motivo estructurado (text_rules.REJECT_REASONS); por defecto, el de la etapa."""
        if item_verdict:
            set_item_verdict(self.conn, self.decision.platform, self.decision.item_id, item_verdict, self.price)
        return self._finish("rejected", stage, reason, code=code)

    def observe_only(self, reason="", code="observation"):
        """4B (ai_mode: "off"): el anuncio pasó los filtros deterministas del radar y se anota como observación,
        sin IA ni aviso. Queda decidido para esta revisión (no se repite), pero no es una oportunidad evaluada."""
        return self._finish("observed", "observation", reason, code=code)

    def approve(self, stage="alerted", reason="", conn=None):
        """conn: la transacción de la oportunidad (4A.2, notification_outbox.atomic) para que la decisión se
        confirme junto con deals y los trabajos de aviso."""
        return self._finish("evaluated", stage, reason, conn=conn)

    def unavailable(self, reason="unavailable"):
        set_item_verdict(self.conn, self.decision.platform, self.decision.item_id, "unavailable", self.price)
        return self._finish("expired", "unavailable", reason)

    def defer(self, reason):
        if not self.open:
            return False
        self.open = False
        status = defer(self.conn, self.decision, self.owner, reason, price=self.price, content_sig=self.content_sig,
                       now=self.now)
        if status == "expired" and reason == "details":  # ficha agotada: no disponible para cualquier radar
            set_item_verdict(self.conn, self.decision.platform, self.decision.item_id, "unavailable", self.price)
        return status

    def release(self):
        if not self.open:
            return False
        self.open = False
        return release(self.conn, self.decision, self.owner, now=self.now)

    def close_if_open(self):
        """Salida no clasificada (no debería ocurrir): se cierra como rechazo para no repetir llamadas de pago."""
        if self.open:
            print(f"[EVAL_STATE] Salida sin cerrar en {self.decision.platform}:{self.decision.item_id} "
                  f"({self.decision.radar_id}); se cierra como rechazo")
            return self.reject("unclassified")
        return False


def plan(conn, target, observations, *, drop_pct=15.0, drop_eur=10.0, budget_paused=None,
         max_recoveries=MAX_RECOVERIES_PER_TASK, now=None):
    """Decide para un sondeo de un radar. observations = [(Observation, payload)] en orden de prioridad (fast-lane).
    Devuelve [(Decision, Observation, payload)] a evaluar: primero lo nuevo y los cambios relevantes (rebajas, topes,
    reservas, contenido) y después, como mucho max_recoveries recuperaciones (aplazados y abandonados), para que un
    atasco al reanudarse el presupuesto o el proveedor no retrase los anuncios frescos ni dispare ráfagas."""
    fresh, recoveries = [], []
    for obs, payload in observations:
        d = decide(conn, obs, target, drop_pct=drop_pct, drop_eur=drop_eur, now=now, budget_paused=budget_paused)
        if d.action == "evaluate":
            (recoveries if d.was_deferred else fresh).append((d, obs, payload))
    return fresh + recoveries[:max(0, int(max_recoveries))]


def start(conn, decision, obs, target, owner, *, pipeline_version=None, now=None):
    """Reclama una decisión de plan(). None si otro proceso la reclamó antes (o cambió desde que se decidió)."""
    if not claim(conn, decision, owner, now=now, price=obs.price, content_sig=obs.content_sig):
        return None
    return ItemEvaluation(conn, decision, owner, target, obs.price, obs.content_sig, pipeline_version, now)


def begin(conn, obs, target, owner, *, drop_pct, drop_eur, budget_paused=None, pipeline_version=None, now=None):
    """decide + claim. Devuelve (ItemEvaluation o None, Decision)."""
    d = decide(conn, obs, target, drop_pct=drop_pct, drop_eur=drop_eur, now=now, budget_paused=budget_paused)
    if d.action != "evaluate":
        return None, d
    if not claim(conn, d, owner, now=now, price=obs.price, content_sig=obs.content_sig):
        d.action, d.reason = "skip", "claim_lost"
        return None, d
    return ItemEvaluation(conn, d, owner, target, obs.price, obs.content_sig, pipeline_version, now), d


# ==================== CAPA C: NOTIFICACIÓN ====================

def claim_notification(conn, platform, item_id, radar_id, price, owner, *, now=None, window_s=NOTIFY_WINDOW_S):
    """Reclama de forma atómica el aviso de un anuncio. False si otro radar o proceso ya lo avisó en la ventana."""
    now = time.time() if now is None else float(now)
    cur = conn.execute(
        "INSERT INTO notification_claims (platform, item_id, radar_id, price, claimed_by, claimed_at) "
        "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(platform, item_id) DO UPDATE SET radar_id = excluded.radar_id, "
        "price = excluded.price, claimed_by = excluded.claimed_by, claimed_at = excluded.claimed_at "
        "WHERE notification_claims.claimed_at < ?",
        (str(platform).upper(), str(item_id), radar_id, float(price or 0.0), owner, now, now - window_s))
    won = cur.rowcount == 1
    conn.commit()
    return won


# ==================== MANTENIMIENTO Y MÉTRICAS ====================

def run_maintenance(c, now=None):
    """Dentro de la transacción de run_db_maintenance (sin commit). Caduca aplazados viejos y reclamaciones
    olvidadas y purga lo decidido hace más de 45 días. Devuelve recuentos."""
    now = time.time() if now is None else float(now)
    out = {}
    try:
        expired = 0
        for reason, (_w, _m, _a, ttl) in DEFER_POLICY.items():
            cur = c.execute("UPDATE radar_evaluations SET status = 'expired', stage = 'deferred', reason = ?, "
                            "reason_code = ?, decided_at = ?, next_attempt_at = NULL, row_version = row_version + 1, "
                            "updated_at = ? WHERE status = 'deferred' AND defer_reason = ? AND deferred_since <= ?",
                            (f"{reason}: caducado", f"expired_{reason}", now, now, reason, now - ttl))
            expired += cur.rowcount
        out["radar_evaluations_expired"] = expired
        cur = c.execute("DELETE FROM radar_evaluations WHERE updated_at < ?", (now - RETENTION_S,))
        out["radar_evaluations"] = cur.rowcount
        cur = c.execute("DELETE FROM notification_claims WHERE claimed_at < ?", (now - 7 * 86400.0,))
        out["notification_claims"] = cur.rowcount
    except sqlite3.OperationalError as e:
        if "no such table" not in str(e):
            raise
    return out


def status_counts(conn):
    """{estado: filas} y aplazados por motivo, para métricas y /estado."""
    try:
        by_status = dict(conn.execute("SELECT status, COUNT(*) FROM radar_evaluations GROUP BY status").fetchall())
        deferred = dict(conn.execute("SELECT defer_reason, COUNT(*) FROM radar_evaluations WHERE status = 'deferred' "
                                     "GROUP BY defer_reason").fetchall())
    except sqlite3.OperationalError:
        return {}, {}
    return by_status, deferred


def downgrade_signatures(conn):
    """Solo para VOLVER A 4A.1 (antes de desplegar la etiqueta anterior): el código de 4A.1 compara las huellas como
    texto y leería cada huella v2 como un cambio de contenido (una ola de reevaluaciones). Sustituye cada huella v2
    por la de 4A.1 que lleva dentro (la completa o, si no la hay, la del título), que es lo que 4A.1 calcula para la
    misma observación. Idempotente. Devuelve las filas convertidas por tabla. 4A.2 acepta las huellas de 4A.1."""
    out = {}
    for table in ("market_seen_items", "radar_evaluations"):
        try:
            rows = conn.execute(f"SELECT rowid, content_sig FROM {table} WHERE content_sig LIKE 'v2:%'").fetchall()
        except sqlite3.OperationalError:
            continue
        conv = []
        for rid, sig in rows:
            p = _parse_sig(sig)
            conv.append((p[3] or p[4], rid))
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.executemany(f"UPDATE {table} SET content_sig = ? WHERE rowid = ?", conv)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        out[table] = len(conv)
    return out


if __name__ == "__main__":  # docker exec wallapop-sniper python evaluation_state.py --downgrade-signatures
    import sys
    if sys.argv[1:] == ["--downgrade-signatures"]:
        import core_engine
        _c = core_engine.get_db()
        try:
            print(downgrade_signatures(_c))
        finally:
            _c.close()
    else:
        print("uso: python evaluation_state.py --downgrade-signatures   (solo antes de volver a 4A.1)")
