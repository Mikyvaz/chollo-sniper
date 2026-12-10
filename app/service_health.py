# -*- coding: utf-8 -*-
"""Salud funcional de los cuatro servicios (4A.2). Solo biblioteca estándar.

El healthcheck de Docker solo mira el latido del proceso (`/tmp/heartbeat`) y no cambia: con `restart:
unless-stopped`, un contenedor «unhealthy» no se reinicia, y endurecerlo solo bloquearía `deploy.sh`. Esto es
otra capa, de solo observación: cada servicio deja en `service_health` su estado funcional (latido, arranques,
rondas con y sin lecturas, pausas de la plataforma) y `report()` lo cruza con la bandeja de avisos, el espejo
CeX y las evaluaciones aplazadas para `/estado` y `tools/health_report.py`. Nunca reinicia nada ni hace peticiones.

Estados de un escáner (de más a menos grave):
  detenido       sin latido en STOPPED_S (el contenedor puede seguir «activo» pero el bucle no avanza)
  en_pausa       la plataforma está en enfriamiento (bloqueo o límite): espera sin pedir
  sin_lecturas   CONSECUTIVE_EMPTY_ALERT rondas seguidas sin un solo anuncio, o ninguno en SOURCE_STALE_S
  ok_sin_nuevos  rondas con lecturas pero sin anuncios nuevos: NORMAL, no es un fallo
  ok             rondas con lecturas y anuncios nuevos
"""
import json
import sqlite3
import time

SERVICE_HEALTH_SQL = """CREATE TABLE IF NOT EXISTS service_health (
    service TEXT PRIMARY KEY,
    platform TEXT,
    started_at REAL,
    starts_24h TEXT,
    updated_at REAL,
    last_round_at REAL,
    last_round_items INTEGER,
    last_round_new INTEGER,
    last_round_evaluated INTEGER,
    last_round_s REAL,
    last_items_at REAL,
    last_new_at REAL,
    rounds_ok INTEGER NOT NULL DEFAULT 0,
    rounds_empty INTEGER NOT NULL DEFAULT 0,
    consecutive_empty INTEGER NOT NULL DEFAULT 0,
    cooldown_until REAL,
    note TEXT
)"""

BEAT_EVERY_S = 60.0
STOPPED_S = 10 * 60.0
SOURCE_STALE_S = 60 * 60.0
CONSECUTIVE_EMPTY_ALERT = 3
SERVICES = ("wallapop-sniper", "vinted-sniper", "relister-bot", "outcome-tracker")
_last_beat = {}


def ensure_schema(conn):
    conn.execute(SERVICE_HEALTH_SQL)
    conn.commit()


def _safe(fn):
    """La observación nunca rompe el servicio: cualquier error de BD se ignora (se verá como latido viejo)."""
    def wrap(*a, **k):
        try:
            return fn(*a, **k)
        except Exception:  # noqa: BLE001 (observación: nunca tumba el servicio)
            return None
    return wrap


@_safe
def record_start(conn, service, platform=None, now=None):
    """Arranque del servicio: cuenta los arranques de las últimas 24 h (reinicios repetidos = problema)."""
    now = time.time() if now is None else float(now)
    ensure_schema(conn)
    row = conn.execute("SELECT starts_24h FROM service_health WHERE service = ?", (service,)).fetchone()
    try:
        starts = [t for t in json.loads(row[0] or "[]") if now - t < 86400.0] if row else []
    except ValueError:
        starts = []
    starts.append(round(now))
    conn.execute("INSERT INTO service_health (service, platform, started_at, starts_24h, updated_at, "
                 "consecutive_empty, cooldown_until) VALUES (?, ?, ?, ?, ?, 0, NULL) "
                 "ON CONFLICT(service) DO UPDATE SET platform = excluded.platform, started_at = excluded.started_at, "
                 "starts_24h = excluded.starts_24h, updated_at = excluded.updated_at, cooldown_until = NULL",
                 (service, platform, now, json.dumps(starts[-50:]), now))
    conn.commit()
    _last_beat[service] = now


@_safe
def beat(conn, service, *, cooldown_s=None, note=None, now=None, force=False):
    """Latido funcional (como mucho cada BEAT_EVERY_S): el bucle del servicio avanza. cooldown_s: pausa activa."""
    now = time.time() if now is None else float(now)
    if not force and cooldown_s is None and now - _last_beat.get(service, 0.0) < BEAT_EVERY_S:
        return
    _last_beat[service] = now
    conn.execute("INSERT INTO service_health (service, updated_at) VALUES (?, ?) ON CONFLICT(service) DO UPDATE SET "
                 "updated_at = excluded.updated_at, "
                 "cooldown_until = CASE WHEN ? IS NOT NULL THEN ? ELSE cooldown_until END, "
                 "note = COALESCE(?, note)",
                 (service, now, cooldown_s, now + float(cooldown_s or 0), note))
    conn.commit()


@_safe
def record_round(conn, service, *, items, new, evaluated=0, duration_s=None, now=None):
    """Fin de una ronda de un escáner (todas sus consultas). Una ronda sin nuevos es correcta."""
    now = time.time() if now is None else float(now)
    items, new = int(items or 0), int(new or 0)
    conn.execute(
        "INSERT INTO service_health (service, updated_at) VALUES (?, ?) ON CONFLICT(service) DO NOTHING",
        (service, now))
    conn.execute(
        "UPDATE service_health SET updated_at = ?, last_round_at = ?, last_round_items = ?, last_round_new = ?, "
        "last_round_evaluated = ?, last_round_s = ?, "
        "last_items_at = CASE WHEN ? > 0 THEN ? ELSE last_items_at END, "
        "last_new_at = CASE WHEN ? > 0 THEN ? ELSE last_new_at END, "
        "rounds_ok = rounds_ok + (? > 0), rounds_empty = rounds_empty + (? = 0), "
        "consecutive_empty = CASE WHEN ? > 0 THEN 0 ELSE consecutive_empty + 1 END, "
        "cooldown_until = CASE WHEN cooldown_until < ? THEN NULL ELSE cooldown_until END WHERE service = ?",
        (now, now, items, new, int(evaluated or 0), duration_s, items, now, new, now, items, items, items, now,
         service))
    conn.commit()
    _last_beat[service] = now


def classify(row, now):
    """Estado funcional de un servicio (ver la cabecera)."""
    if not row or not row.get("updated_at") or now - row["updated_at"] > STOPPED_S:
        return "detenido"
    if row.get("platform") is None:  # bot y seguimiento: basta con el latido
        return "ok"
    if row.get("cooldown_until") and row["cooldown_until"] > now:
        return "en_pausa"
    if (row.get("consecutive_empty") or 0) >= CONSECUTIVE_EMPTY_ALERT:
        return "sin_lecturas"
    ref = row.get("last_items_at") or row.get("started_at") or now
    if now - ref > SOURCE_STALE_S:
        return "sin_lecturas"
    if row.get("last_round_at") is None:
        return "arrancando"
    return "ok" if (row.get("last_round_new") or 0) > 0 else "ok_sin_nuevos"


def services(conn, now=None):
    now = time.time() if now is None else float(now)
    try:
        cur = conn.execute("SELECT * FROM service_health")
        rows = {r[0]: dict(zip([d[0] for d in cur.description], r)) for r in cur.fetchall()}
    except sqlite3.OperationalError:
        rows = {}
    out = {}
    for name in sorted(set(SERVICES) | set(rows)):
        r = rows.get(name) or {}
        try:
            starts = [t for t in json.loads(r.get("starts_24h") or "[]") if now - t < 86400.0]
        except ValueError:
            starts = []
        out[name] = {
            "state": classify(r, now),
            "beat_age_s": round(now - r["updated_at"]) if r.get("updated_at") else None,
            "starts_24h": len(starts),
            "last_round_age_s": round(now - r["last_round_at"]) if r.get("last_round_at") else None,
            "last_round_items": r.get("last_round_items"), "last_round_new": r.get("last_round_new"),
            "last_items_age_s": round(now - r["last_items_at"]) if r.get("last_items_at") else None,
            "last_new_age_s": round(now - r["last_new_at"]) if r.get("last_new_at") else None,
            "consecutive_empty": r.get("consecutive_empty") or 0,
            "cooldown_s": max(0, round(r["cooldown_until"] - now)) if r.get("cooldown_until") else 0,
        }
    return out


def evaluations(conn, now=None, window_s=86400.0):
    """Aplazados actuales por motivo, recuperados y caducados en la ventana, reclamaciones colgadas."""
    now = time.time() if now is None else float(now)
    try:
        deferred = dict(conn.execute("SELECT defer_reason, COUNT(*) FROM radar_evaluations WHERE status = 'deferred'"
                                     " GROUP BY defer_reason").fetchall())
        expired = conn.execute("SELECT COUNT(*) FROM radar_evaluations WHERE status = 'expired' AND decided_at >= ?",
                               (now - window_s,)).fetchone()[0]
        recovered = conn.execute("SELECT COUNT(*) FROM radar_evaluations WHERE recovered = 1 AND decided_at >= ?",
                                 (now - window_s,)).fetchone()[0]
        stuck = conn.execute("SELECT COUNT(*) FROM radar_evaluations WHERE status = 'evaluating' AND claim_until < ?",
                             (now,)).fetchone()[0]
    except sqlite3.OperationalError:
        return {}
    return {"deferred": deferred, "recovered_24h": recovered, "expired_24h": expired, "stuck_claims": stuck}


def report(conn, *, outbox=None, cex=None, now=None):
    """Informe único (dict) para /estado y health_report.py. outbox y cex: resúmenes ya calculados."""
    now = time.time() if now is None else float(now)
    rep = {"services": services(conn, now), "evaluations": evaluations(conn, now),
           "outbox": outbox or {}, "cex": cex or {}}
    problems = []
    for name, s in rep["services"].items():
        if s["state"] in ("detenido", "sin_lecturas"):
            problems.append(f"{name}: {s['state']}")
        if s["starts_24h"] >= 4:
            problems.append(f"{name}: {s['starts_24h']} arranques en 24 h")
    ob = rep["outbox"]
    if ob.get("uncertain") or ob.get("failed"):
        problems.append(f"avisos: {ob.get('uncertain', 0)} inciertos, {ob.get('failed', 0)} fallidos (24 h)")
    if (ob.get("oldest_open_s") or 0) > 900:
        problems.append(f"avisos: pendiente desde hace {ob['oldest_open_s'] // 60} min")
    cx = rep["cex"]
    if cx.get("last_ok_age_h") is None or cx.get("last_ok_age_h", 0) > 36:
        problems.append(f"CeX: última sincronización correcta hace {cx.get('last_ok_age_h')} h")
    if (cx.get("consecutive_failures") or 0) >= 2:
        problems.append(f"CeX: {cx['consecutive_failures']} sincronizaciones fallidas seguidas")
    if rep["evaluations"].get("stuck_claims"):
        problems.append(f"evaluaciones: {rep['evaluations']['stuck_claims']} reclamaciones caducadas")
    rep["problems"] = problems
    return rep


_STATE_ICON = {"ok": "🟢", "ok_sin_nuevos": "🟢", "arrancando": "🟡", "en_pausa": "🟡", "sin_lecturas": "🔴",
               "detenido": "🔴"}


def _age(s):
    if s is None:
        return "—"
    return f"{s // 3600} h" if s >= 7200 else (f"{s // 60} min" if s >= 120 else f"{s} s")


def render(rep):
    """Texto compacto (Discord / consola)."""
    lines = ["**Salud funcional**"]
    for name, s in rep.get("services", {}).items():
        extra = ""
        if s.get("last_round_age_s") is not None:
            extra = (f" · ronda hace {_age(s['last_round_age_s'])}: {s['last_round_items']} leídos, "
                     f"{s['last_round_new']} nuevos")
        if s.get("cooldown_s"):
            extra += f" · pausa {_age(s['cooldown_s'])}"
        lines.append(f"{_STATE_ICON.get(s['state'], '⚪')} {name}: {s['state']} (latido {_age(s['beat_age_s'])}, "
                     f"{s['starts_24h']} arranques/24 h){extra}")
    ob = rep.get("outbox") or {}
    if ob:
        lines.append(f"📨 Avisos: {ob.get('pending', 0)} pendientes, {ob.get('sending', 0)} en envío, "
                     f"{ob.get('deferred', 0)} aplazados · 24 h: {ob.get('delivered', 0)} entregados, "
                     f"{ob.get('uncertain', 0)} inciertos, {ob.get('failed', 0)} fallidos "
                     f"({ob.get('expired', 0)} caducados)")
    cx = rep.get("cex") or {}
    if cx:
        lines.append(f"🏪 CeX: última correcta hace {cx.get('last_ok_age_h')} h · {cx.get('mirror_fresh_rows')}/"
                     f"{cx.get('mirror_rows')} fichas vigentes · último {cx.get('last_status', '—')} "
                     f"({cx.get('last_queries', '—')} consultas) · fallos seguidos {cx.get('consecutive_failures', 0)}")
    ev = rep.get("evaluations") or {}
    if ev:
        d = ev.get("deferred") or {}
        lines.append(f"⏳ Aplazados: {sum(d.values())} ({', '.join(f'{k}: {v}' for k, v in d.items()) or '—'}) · "
                     f"24 h: {ev.get('recovered_24h', 0)} recuperados, {ev.get('expired_24h', 0)} caducados")
    if rep.get("problems"):
        lines.append("⚠️ " + " · ".join(rep["problems"]))
    return "\n".join(lines)
