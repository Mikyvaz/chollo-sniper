# -*- coding: utf-8 -*-
"""Bandeja de salida persistente de avisos (4A.2, *transactional outbox*). Solo biblioteca estándar.

La oportunidad (`deals`), su decisión (`radar_evaluations` -> evaluated), la reclamación del aviso
(`notification_claims`) y un trabajo por destino (`notification_outbox`: discord, ntfy) se escriben en UNA
transacción (`atomic`). La entrega va después, sin transacción abierta durante la red:

    claim_due()  -> reclama trabajos vencidos con compare-and-set (row_version) y concesión (claim_until)
    transporte   -> petición HTTP (inyectado por core_engine; aquí no hay red)
    record()     -> aplica el resultado con compare-and-set sobre la reclamación

Estados: pending -> sending -> delivered | deferred (reintento con backoff o Retry-After) | uncertain (pudo
entregarse y no se puede comprobar; sin más reenvíos) | failed (definitivo: 4xx, intentos agotados o caducado).
`delivered` = el proveedor confirmó (2xx). Reclamado (`notification_claims`) y encolado (`pending`) no son entregado.

Entregas ambiguas (timeout o conexión cortada después de enviar): nunca se suponen no entregadas.
  - Discord por bot: cada trabajo lleva un `nonce` estable con `enforce_nonce`; Discord devuelve el mensaje ya
    creado en vez de duplicarlo si se repite pocos minutos después. Dentro de NONCE_SAFE_S el reenvío es seguro.
  - Discord por webhook (sin nonce) y fuera de esa ventana: como mucho AMBIGUOUS_RESENDS reenvíos (se prefiere un
    posible duplicado a perder la alerta, como antes de 4A.2) y después `uncertain`.
  - ntfy: el transporte intenta reconciliar consultando la caché del tema; si no puede comprobarlo, `uncertain`
    sin reenviar (un segundo pitido no compensa el riesgo de duplicar).
No hay entrega exactamente una vez: Discord y ntfy no la garantizan.

Una reclamación abandonada (proceso caído en `sending`) se recupera al caducar la concesión y cuenta como intento
ambiguo: pudo enviarse antes de la caída.
"""
import hashlib
import json
import sqlite3
import time
from dataclasses import dataclass

OUTBOX_SQL = """CREATE TABLE IF NOT EXISTS notification_outbox (
    job_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    channel TEXT NOT NULL,
    platform TEXT NOT NULL,
    item_id TEXT NOT NULL,
    radar_id TEXT,
    deal_id TEXT,
    status TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    ambiguous INTEGER NOT NULL DEFAULT 0,
    first_ambiguous_at REAL,
    next_attempt_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    claimed_by TEXT,
    claim_until REAL,
    row_version INTEGER NOT NULL DEFAULT 0,
    last_status INTEGER,
    last_error TEXT,
    route TEXT,
    provider_ref TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    delivered_at REAL
)"""

STATUSES = ("pending", "sending", "delivered", "deferred", "uncertain", "failed")
TERMINAL = ("delivered", "uncertain", "failed")
CHANNELS = ("discord", "ntfy")

LEASE_S = 90.0                 # > peor envío: Discord 15 s con portada + ntfy 3 s + reconciliación
ALERT_TTL_S = 6 * 3600.0       # un aviso de chollo con más de 6 h ya no sirve: failed (la oportunidad queda en deals)
MAX_ATTEMPTS = 8
BACKOFF_S = (2.0, 10.0, 30.0, 120.0, 300.0, 900.0)
MAX_RETRY_AFTER_S = 900.0      # Retry-After absurdo: se acota (sigue siendo >= lo pedido hasta este tope)
NONCE_SAFE_S = 120.0           # Discord deduplica el nonce «en los últimos minutos»: margen conservador
AMBIGUOUS_RESENDS = {"discord": 1, "ntfy": 0}
RETENTION_S = 30 * 86400.0     # filas terminales


def ensure_schema(conn):
    """Idempotente y aditivo. La migración no crea trabajos: el histórico de alertas nunca se reenvía."""
    conn.execute(OUTBOX_SQL)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_outbox_due ON notification_outbox(status, next_attempt_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_outbox_item ON notification_outbox(platform, item_id)")
    conn.commit()


def job_id(kind, platform, item_id, channel, generation):
    """Identificador idempotente: el mismo aviso (misma reclamación) nunca crea dos trabajos por destino."""
    return f"{kind}:{str(platform).upper()}:{item_id}:{channel}:{int(generation)}"


def discord_nonce(jid):
    """Nonce de Discord (<= 25 caracteres), estable para el trabajo."""
    return "o" + hashlib.sha1(jid.encode("utf-8")).hexdigest()[:20]


# ==================== TRANSACCIÓN ATÓMICA ====================

class _TxnConn:
    """Conexión dentro de `atomic`: los commit() de los helpers (register_deal_in_db, save_alert_context, finish de
    evaluation_state...) no cierran la transacción; la cierra `atomic` al salir (todo o nada)."""

    def __init__(self, conn):
        self._conn = conn

    def commit(self):
        pass

    def __getattr__(self, name):
        return getattr(self._conn, name)


class atomic:
    """with atomic(conn) as tx: ... -> BEGIN IMMEDIATE ... COMMIT (o ROLLBACK si hay excepción).
    Sin red dentro: solo SQLite."""

    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        if self.conn.in_transaction:  # transacción implícita pendiente de la conexión compartida del escáner
            self.conn.commit()
        self.conn.execute("BEGIN IMMEDIATE")
        return _TxnConn(self.conn)

    def __exit__(self, exc_type, exc, tb):
        if exc_type is None:
            self.conn.commit()
        else:
            self.conn.rollback()
        return False


# ==================== ENCOLAR ====================

def enqueue(conn, jobs, *, now=None):
    """Inserta trabajos (sin commit: va dentro de la transacción de la oportunidad). INSERT OR IGNORE por job_id.
    jobs = [dict(job_id, kind, channel, platform, item_id, radar_id, deal_id, payload, ttl_s)]. Devuelve los
    job_id insertados."""
    now = time.time() if now is None else float(now)
    created = []
    for j in jobs:
        cur = conn.execute(
            "INSERT OR IGNORE INTO notification_outbox (job_id, kind, channel, platform, item_id, radar_id, deal_id, "
            "status, payload_json, next_attempt_at, expires_at, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?, ?)",
            (j["job_id"], j.get("kind", "alert"), j["channel"], str(j["platform"]).upper(), str(j["item_id"]),
             j.get("radar_id"), j.get("deal_id"),
             json.dumps(j["payload"], ensure_ascii=False, separators=(",", ":"), default=str),
             now, now + float(j.get("ttl_s") or ALERT_TTL_S), now, now))
        if cur.rowcount == 1:
            created.append(j["job_id"])
    return created


# ==================== RECLAMAR Y REGISTRAR ====================

def _row(cur, row):
    return dict(zip([d[0] for d in cur.description], row))


def claim_due(conn, owner, *, now=None, limit=10, job_ids=None, lease_s=LEASE_S):
    """Reclama trabajos vencidos (pending/deferred con next_attempt_at <= now) o abandonados (sending con la
    concesión caducada). Compare-and-set por fila: dos procesos nunca reclaman el mismo trabajo. Commit al final
    (la transacción no sigue abierta durante la red). Devuelve dicts con el payload decodificado."""
    now = time.time() if now is None else float(now)
    where = ("((status IN ('pending', 'deferred') AND next_attempt_at <= ?) OR "
             "(status = 'sending' AND claim_until < ?))")
    params = [now, now]
    if job_ids is not None:
        if not job_ids:
            return []
        where += f" AND job_id IN ({', '.join('?' for _ in job_ids)})"
        params += list(job_ids)
    cur = conn.execute(f"SELECT * FROM notification_outbox WHERE {where} ORDER BY next_attempt_at LIMIT ?",
                       params + [int(limit)])
    candidates = [_row(cur, r) for r in cur.fetchall()]
    claimed = []
    for job in candidates:
        abandoned = job["status"] == "sending"
        res = conn.execute(
            "UPDATE notification_outbox SET status = 'sending', claimed_by = ?, claim_until = ?, "
            "attempts = attempts + 1, ambiguous = ambiguous + ?, "
            "first_ambiguous_at = CASE WHEN ? AND first_ambiguous_at IS NULL THEN ? ELSE first_ambiguous_at END, "
            "row_version = row_version + 1, updated_at = ? WHERE job_id = ? AND row_version = ?",
            (owner, now + lease_s, 1 if abandoned else 0, 1 if abandoned else 0, _sent_at(job, now, lease_s), now,
             job["job_id"], job["row_version"]))
        if res.rowcount == 1:
            job.update(status="sending", claimed_by=owner, claim_until=now + lease_s, attempts=job["attempts"] + 1,
                       row_version=job["row_version"] + 1, recovered=abandoned)
            if abandoned:
                job["ambiguous"] += 1
                job["first_ambiguous_at"] = job["first_ambiguous_at"] or _sent_at(job, now, lease_s)
            try:
                job["payload"] = json.loads(job["payload_json"])
            except ValueError:
                job["payload"] = {}
            claimed.append(job)
    conn.commit()
    return claimed


def _sent_at(job, now, lease_s):
    """Momento aproximado del envío abandonado: inicio de su concesión."""
    return (float(job["claim_until"]) - lease_s) if job.get("claim_until") else now


@dataclass
class Result:
    outcome: str                 # delivered | retry | ambiguous | permanent
    status: int | None = None    # HTTP
    retry_after: float | None = None
    error: str = ""
    provider_ref: str | None = None
    route: str | None = None
    reconciled: bool = False     # entrega confirmada por reconciliación (no por la respuesta)


def _backoff(attempts):
    return BACKOFF_S[min(max(0, attempts - 1), len(BACKOFF_S) - 1)]


def resend_allowed(job, now=None):
    """¿Se puede (re)enviar? Sin intentos ambiguos, sí. Tras uno: si es seguro (nonce de Discord) o si quedan
    reenvíos de la política AMBIGUOUS_RESENDS del canal."""
    amb = int(job.get("ambiguous") or 0)
    if amb == 0 or ambiguous_resend_is_safe(job, now):
        return True
    return amb - 1 < AMBIGUOUS_RESENDS.get(job.get("channel"), 0)


def ambiguous_resend_is_safe(job, now=None):
    """¿Se puede reenviar tras un intento ambiguo sin riesgo de duplicado? Solo por el bot de Discord (nonce) y
    dentro de la ventana de deduplicación."""
    now = time.time() if now is None else float(now)
    first = job.get("first_ambiguous_at")
    return (job.get("channel") == "discord" and job.get("route") in (None, "bot") and first is not None
            and now - float(first) <= NONCE_SAFE_S)


def record(conn, job, owner, result, *, now=None):
    """Aplica el resultado de un intento. Compare-and-set sobre la reclamación (otro proceso pudo recuperarla).
    Devuelve el estado final del trabajo o None si ya no era de este proceso."""
    now = time.time() if now is None else float(now)
    sets, params = [], []
    attempts, ambiguous = int(job["attempts"]), int(job.get("ambiguous") or 0)
    first_amb = job.get("first_ambiguous_at")
    expired = now >= float(job["expires_at"])
    if result.outcome == "delivered":
        status = "delivered"
        sets += ["delivered_at = ?", "provider_ref = ?", "next_attempt_at = ?"]
        params += [now, result.provider_ref, now]
    elif result.outcome == "permanent":
        status = "failed"
    elif result.outcome == "ambiguous":
        ambiguous += 1
        first_amb = first_amb or now
        probe = dict(job, ambiguous=ambiguous, first_ambiguous_at=first_amb, route=result.route or job.get("route"))
        safe = ambiguous_resend_is_safe(probe, now)
        if expired or attempts >= MAX_ATTEMPTS or not resend_allowed(probe, now):
            status = "uncertain"
        else:
            status = "deferred"
            sets.append("next_attempt_at = ?")
            # Seguro (nonce): enseguida. Sin nonce: se deja margen por si el envío aún estaba en curso
            params.append(now + (_backoff(1) if safe else _backoff(max(attempts, 3))))
        sets += ["ambiguous = ?", "first_ambiguous_at = ?"]
        params += [ambiguous, first_amb]
    else:  # retry: 5xx, 429, error de conexión antes de enviar
        if expired or attempts >= MAX_ATTEMPTS:
            status = "failed"
            result.error = (result.error + " · " if result.error else "") + ("caducado" if expired else
                                                                              "intentos agotados")
        else:
            status = "deferred"
            wait = _backoff(attempts)
            if result.retry_after is not None:
                wait = max(wait, min(float(result.retry_after), MAX_RETRY_AFTER_S))
            sets.append("next_attempt_at = ?")
            params.append(now + wait)
    sets = ["status = ?", "last_status = ?", "last_error = ?", "route = COALESCE(?, route)"] + sets
    params = [status, result.status, str(result.error or "")[:300], result.route] + params
    cur = conn.execute(
        f"UPDATE notification_outbox SET {', '.join(sets)}, claimed_by = NULL, claim_until = NULL, "
        "row_version = row_version + 1, updated_at = ? WHERE job_id = ? AND row_version = ? AND claimed_by = ?",
        params + [now, job["job_id"], job["row_version"], owner])
    ok = cur.rowcount == 1
    conn.commit()
    if ok:
        job["row_version"] += 1
        job["status"] = status
    return status if ok else None


def run(conn, owner, transports, *, now=None, job_ids=None, limit=10, run_parallel=None, on_result=None):
    """Reclama, entrega y registra. transports = {channel: callable(job) -> Result} (red, sin BD).
    run_parallel(list[(job, fn)]) -> list[Result] ejecuta los envíos en paralelo (hilos de core_engine); por
    defecto, en serie. on_result(conn, job, result) se llama tras registrar (p. ej. guardar el message_id).
    Devuelve [(job, Result, estado)]."""
    jobs = claim_due(conn, owner, now=now, limit=limit, job_ids=job_ids)
    if not jobs:
        return []
    calls = []
    for job in jobs:
        fn = transports.get(job["channel"])
        calls.append((job, fn))
    if run_parallel is not None:
        results = run_parallel(calls)
    else:
        results = [_safe_call(fn, job) for job, fn in calls]
    out = []
    for (job, _fn), res in zip(calls, results):
        if res is None:  # el envío no terminó a tiempo: la concesión caducará y se recuperará como ambiguo
            out.append((job, None, "sending"))
            continue
        state = record(conn, job, owner, res, now=None if now is None else now)
        if state and on_result is not None:
            try:
                on_result(conn, job, res)
            except Exception as e:  # nunca rompe la entrega ya registrada
                print(f"[OUTBOX] on_result {job['job_id']}: {type(e).__name__}: {e}")
        out.append((job, res, state))
    return out


def _safe_call(fn, job):
    if fn is None:
        return Result("permanent", error=f"sin transporte para {job['channel']}")
    try:
        return fn(job)
    except Exception as e:  # el transporte no debería lanzar; si lo hace, pudo haber enviado
        return Result("ambiguous", error=f"{type(e).__name__}: {e}")


# ==================== MANTENIMIENTO Y SALUD ====================

def run_maintenance(c, now=None):
    """Dentro de la transacción de run_db_maintenance (sin commit). Caduca lo vencido que nadie entregó y purga lo
    terminal antiguo. Devuelve recuentos."""
    now = time.time() if now is None else float(now)
    out = {}
    try:
        cur = c.execute("UPDATE notification_outbox SET status = 'failed', last_error = 'caducado', "
                        "row_version = row_version + 1, updated_at = ? "
                        "WHERE status IN ('pending', 'deferred') AND expires_at <= ?", (now, now))
        out["outbox_expired"] = cur.rowcount
        cur = c.execute("DELETE FROM notification_outbox WHERE status IN ('delivered', 'uncertain', 'failed') "
                        "AND updated_at < ?", (now - RETENTION_S,))
        out["notification_outbox"] = cur.rowcount
    except sqlite3.OperationalError as e:
        if "no such table" not in str(e):
            raise
    return out


def health(conn, *, now=None, window_s=86400.0):
    """Resumen para /estado y health_report: pendientes, en envío, aplazados, inciertos, fallidos y caducados de la
    ventana, entregados y el pendiente más antiguo (s)."""
    now = time.time() if now is None else float(now)
    try:
        open_rows = dict(conn.execute(
            "SELECT status, COUNT(*) FROM notification_outbox WHERE status IN ('pending', 'sending', 'deferred') "
            "GROUP BY status").fetchall())
        recent = dict(conn.execute(
            "SELECT status, COUNT(*) FROM notification_outbox WHERE status IN ('delivered', 'uncertain', 'failed') "
            "AND updated_at >= ? GROUP BY status", (now - window_s,)).fetchall())
        expired = conn.execute("SELECT COUNT(*) FROM notification_outbox WHERE status = 'failed' AND "
                               "last_error LIKE '%caducado%' AND updated_at >= ?", (now - window_s,)).fetchone()[0]
        oldest = conn.execute("SELECT MIN(created_at) FROM notification_outbox WHERE status IN "
                              "('pending', 'sending', 'deferred')").fetchone()[0]
    except sqlite3.OperationalError:
        return {}
    return {
        "pending": open_rows.get("pending", 0), "sending": open_rows.get("sending", 0),
        "deferred": open_rows.get("deferred", 0), "delivered": recent.get("delivered", 0),
        "uncertain": recent.get("uncertain", 0), "failed": recent.get("failed", 0), "expired": expired,
        "oldest_open_s": round(now - oldest) if oldest else None,
    }
