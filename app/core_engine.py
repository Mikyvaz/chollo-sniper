# -*- coding: utf-8 -*-
"""
Motor Central Unificado (Core Engine v4.3 - Multimodal Vision, Offer Sniping, 2nd Push Verdict & Direct Checkout)
Compartido por todos los snipers (Wallapop, Vinted, Multi-Market) y el bot de Discord.
"""

import os
import io
import re
import copy
import html
import json
import time
import threading
import random
import math
import struct
import base64
import shutil
import hashlib
import sqlite3
import uuid
import socket
import urllib.parse
import concurrent.futures
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from email.utils import parsedate_to_datetime
import requests as std_requests
from requests.adapters import HTTPAdapter
from curl_cffi import requests, CurlMime
from PIL import Image, ImageEnhance, ImageOps

HTTP_SESSION = std_requests.Session()
_adapter = HTTPAdapter(pool_connections=10, pool_maxsize=20, max_retries=1)
HTTP_SESSION.mount("https://", _adapter)
HTTP_SESSION.mount("http://", _adapter)

from text_rules import norm as _norm_text, has_token as _has_token, first_token as _first_token, classify_console_listing, redact_secrets as _redact_secrets
from text_rules import ACCESSORY_TITLE_PREFIXES, GAME_TITLE_PREFIXES, is_game_radar, excluded_title_prefixes
from text_rules import PC_COMPONENT_WORDS, is_pc_component_radar
from text_rules import blacklist_reason as _blacklist_reason, prefix_reason as _prefix_reason, ai_mode_off
from listing_classifier import radar_kind as _radar_kind
from text_rules import CONSOLE_RADAR_IDS, VIDEO_GAME_TITLES_AND_TOKENS  # noqa: F401  (reexportados)
from text_rules import (anonymize_listing_text as _anonymize_text, learning_features as _learning_features,
                        reason_class as _reason_class, LEARNING_FEATURES_VERSION)
from fraud_signals import (
    evaluate_fraud_risk, log_fraud_event, detect_phone_number,
    calculate_dhash, check_and_record_image_hash,
    enrich_seller_profile, evaluate_seller_risk, migrate_seller_reputation,
    EXTERNAL_PAYMENT_TOKENS, CONTACT_EXTERNAL_PATTERNS,
    URGENCY_SCAM_TOKENS, DEFECT_TOKENS
)
from http_client import cex_client, image_client
import ai_accounting as _acct
import evaluation_state as _evs
import notification_outbox as _outbox
import service_health as _svc

_ORIG_REQUESTS_GET = requests.get


WEBHOOK_URL = os.getenv("DISCORD_WEBHOOK_URL", "").strip()
BOT_TOKEN = os.getenv("DISCORD_BOT_TOKEN", "").strip()
ALERTS_CHANNEL_ID = os.getenv("ALERTS_CHANNEL_ID", "1564559740434911366").strip()
ALERT_USER_ID = os.getenv("ALERT_USER_ID", "").strip()
NTFY_TOPIC_URL = os.getenv("NTFY_TOPIC_URL", "").strip()
NTFY_TOKEN = os.getenv("NTFY_TOKEN", "").strip()
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY", "").strip()
AI_MODEL = os.getenv("AI_MODEL", "gemini-3.5-flash-lite").strip()
AI_ANALYST_MODEL = os.getenv("AI_ANALYST_MODEL", AI_MODEL).strip()
AI_PRESCREEN_MODEL = os.getenv("AI_PRESCREEN_MODEL", "gemini-3.5-flash-lite").strip()

if GEMINI_API_KEY and len(GEMINI_API_KEY) < 8:
    print("[WARN] GEMINI_API_KEY sospechosamente corta. Verifique el archivo .env.")
PROXY_URL = os.getenv("PROXY_URL", "").strip()

DB_PATH = os.getenv("DB_PATH", "/app/data/sniper.db" if os.path.exists("/app") else "./data/sniper.db")
CONFIG_PATH = os.getenv("CONFIG_PATH", "/app/config.json" if os.path.exists("/app/config.json") else "./config.json")
KITS_DIR = os.getenv("KITS_DIR", "/app/kits" if os.path.exists("/app") else "./kits")

# Marca de versión del pipeline: se guarda en cada alerta (alert_context_json). Incrementar en cada despliegue.
PIPELINE_VERSION = "2026.12.17-iter6c1"
# 4B: versión de los prompts de IA. Súbela al cambiar el texto del prompt de la Puerta 1 o de la visión: las entradas de
# caché guardadas con otra versión dejan de reutilizarse (test_cache_versions vigila el texto del prompt).
PRESCREEN_PROMPT_VERSION = "p1-2026.12.11"
VISION_PROMPT_VERSION = "vis-v48-2026.12.11"
PRESCREEN_GEMINI_CHAIN = ("gemini-3.5-flash-lite",)
PRESCREEN_OPENROUTER_CHAIN = ("google/gemini-2.5-flash-lite", "openai/gpt-4o-mini")

AI_DAILY_BUDGET_USD, AI_MONTHLY_BUDGET_USD = _acct.budget_limits_from_env()
AI_PRESCREEN_SHADOW_MODE = os.getenv("AI_PRESCREEN_SHADOW_MODE", "false").strip().lower() in ("true", "1", "yes")

_budget_notified_80 = False
_budget_notified_100 = False
_budget_notified_120 = False
_last_budget_check_day = ""

LOCAL_KEYWORDS = [
    "sevilla", "mairena", "alcala", "alcalá", "viso", "carmona",
    "dos hermanas", "utrera", "camas", "tomares", "bormujos", "rinconada",
    "san juan de aznalfarache", "coria del rio", "gines", "castilleja"
]


class LandedCost(float):
    fees: float = 0.0

    def __new__(cls, landed_cost, fees=0.0):
        obj = super().__new__(cls, round(float(landed_cost), 2))
        obj.fees = round(float(fees), 2)
        return obj

    def __iter__(self):
        yield float(self)
        yield self.fees


def estimate_landed_cost(price, *args, is_local=False, is_foreign=False, is_italy=False, shipping_tier="standard", **kwargs):
    """
    Calcula el coste puesto en casa (landed cost) con Wallapop Envíos y comisión de protección.
    Soporta firmas flexibles:
      - estimate_landed_cost(price, is_local, is_foreign, shipping_tier="standard")
      - estimate_landed_cost(price, is_italy, shipping_tier="standard")
    Devuelve LandedCost(float) que es numéricamente igual al coste total y a la vez iterable (landed_cost, fees).
    """
    if len(args) == 1:
        if isinstance(args[0], str):
            shipping_tier = args[0]
        else:
            is_foreign = bool(args[0])
            is_italy = is_foreign
    elif len(args) == 2:
        if isinstance(args[1], str):
            is_foreign = bool(args[0])
            is_italy = is_foreign
            shipping_tier = args[1]
        else:
            is_local = bool(args[0])
            is_foreign = bool(args[1])
            is_italy = is_foreign
    elif len(args) >= 3:
        is_local = bool(args[0])
        is_foreign = bool(args[1])
        is_italy = is_foreign
        shipping_tier = str(args[2])

    if is_local:
        return LandedCost(price, 0.0)

    is_foreign_dest = is_foreign or is_italy
    tier = str(shipping_tier or "standard").lower()

    if tier == "heavy":
        shipping = 9.95 if is_foreign_dest else 6.95
    else:
        shipping = 6.95 if is_foreign_dest else 3.49

    insurance = max(1.50, float(price) * 0.05)
    total_fees = round(shipping + insurance, 2)
    total_cost = round(float(price) + total_fees, 2)

    return LandedCost(total_cost, total_fees)

PLATFORM_COLORS = {
    "WALLAPOP": 0x13C1AC,
    "VINTED": 0x09B1BA,
    "MILANUNCIOS": 0x2ECC71,
    "CASHCONVERTERS": 0xE67E22,
    "EBAY": 0x3498DB,
    "TODOCOLECCION": 0x9B59B6,
    "PERSONAL": 0xF1C40F,
    "OFFER_OPPORTUNITY": 0x9B59B6
}


# ==================== HEALTHCHECK & HEARTBEAT ====================

def touch_heartbeat(path="/tmp/heartbeat"):
    """Actualiza el fichero de heartbeat para que el healthcheck de Docker sepa que el proceso está vivo."""
    try:
        with open(path, "w") as f:
            f.write(str(time.time()))
    except Exception:
        pass


def sleep_with_heartbeat(seconds, heartbeat_path="/tmp/heartbeat", interval=15):
    """Pausa la ejecución manteniendo actualizado el heartbeat periódicamente."""
    start = time.time()
    while time.time() - start < seconds:
        touch_heartbeat(heartbeat_path)
        remaining = seconds - (time.time() - start)
        if remaining <= 0:
            break
        time.sleep(min(interval, remaining))
    touch_heartbeat(heartbeat_path)


# ==================== BASE DE DATOS Y CACHÉ ====================

def get_db_connection(db_path=None, timeout=15.0):
    """Conexión SQLite ultraligera en modo WAL con timeout y busy_timeout configurados."""
    target_path = db_path or DB_PATH
    conn = sqlite3.connect(target_path, timeout=float(timeout))
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute(f"PRAGMA busy_timeout={int(timeout * 1000)};")
    return conn


def get_db(db_path=None, timeout=30.0):
    return get_db_connection(db_path=db_path, timeout=timeout)


# ==================== CONSERVACIÓN ANTES DE LAS PURGAS (F0.2) ====================
# Las purgas de run_db_maintenance borran a los 7, 30 y 60 días datos que hacen falta para evaluar y
# entrenar más adelante. Antes de purgar se conserva, en tablas sin purga y solo aditivas:
#   - ai_cost_daily: coste de IA agregado por día (UTC), plataforma, radar, modelo y tipo de llamada. Cada
#     fila de ai_cost_log se suma una sola vez (columna rolled_up) y solo se purgan las ya sumadas:
#     repetir el mantenimiento no duplica importes y una fila que llegue tarde no se pierde.
#   - vision_verdicts: veredicto de visión resumido + título anonimizado + características versionadas.
#   - prescreen_decisions: decisión de la Puerta 1 + título anonimizado + características (se escribe al
#     decidir, porque ai_prescreen_cache no guarda el texto).
# No se guardan fotos, vendedores ni la respuesta completa de la IA.

LEARNING_TABLES_SQL = (
    """CREATE TABLE IF NOT EXISTS ai_cost_daily (
        day TEXT NOT NULL,
        platform TEXT NOT NULL DEFAULT '',
        radar_id TEXT NOT NULL DEFAULT '',
        model TEXT NOT NULL DEFAULT '',
        call_type TEXT NOT NULL DEFAULT '',
        calls INTEGER NOT NULL DEFAULT 0,
        tokens_in INTEGER NOT NULL DEFAULT 0,
        tokens_out INTEGER NOT NULL DEFAULT 0,
        tokens_img INTEGER NOT NULL DEFAULT 0,
        usd REAL NOT NULL DEFAULT 0,
        PRIMARY KEY (day, platform, radar_id, model, call_type)
    )""",
    """CREATE TABLE IF NOT EXISTS vision_verdicts (
        item_key TEXT NOT NULL,
        created_at TIMESTAMP NOT NULL,
        stage TEXT,
        platform TEXT,
        radar_id TEXT,
        is_valid INTEGER,
        reject_class TEXT,
        reject_reason TEXT,
        identified_model TEXT,
        visual_confidence TEXT,
        has_defect INTEGER,
        includes_box INTEGER,
        fraud_risk INTEGER,
        deal_type TEXT,
        deal_tier TEXT,
        deal_score REAL,
        cex_cash_net REAL,
        p2p_net_profit REAL,
        bundled_queries_json TEXT,
        bundled_matches_json TEXT,
        bundled_skipped_json TEXT,
        title_anon TEXT,
        price REAL,
        features_json TEXT,
        features_version INTEGER,
        PRIMARY KEY (item_key, created_at, stage)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_vision_verdicts_radar ON vision_verdicts(radar_id, created_at)",
    """CREATE TABLE IF NOT EXISTS prescreen_decisions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        cache_key TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        platform TEXT,
        radar_id TEXT,
        model TEXT,
        decision TEXT,
        confidence TEXT,
        reason_class TEXT,
        reject_reason TEXT,
        title_anon TEXT,
        price REAL,
        features_json TEXT,
        features_version INTEGER
    )""",
    "CREATE INDEX IF NOT EXISTS idx_prescreen_decisions_radar ON prescreen_decisions(radar_id, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_prescreen_decisions_key ON prescreen_decisions(cache_key, created_at)",
)


def ensure_learning_tables(conn):
    """Migración aditiva: crea las tablas de F0.2 y la columna ai_cost_log.rolled_up si faltan (idempotente)."""
    c = conn.cursor()
    for sql in LEARNING_TABLES_SQL:
        c.execute(sql)
    cols = {r[1] for r in c.execute("PRAGMA table_info(ai_cost_log)")}
    if cols and "rolled_up" not in cols:
        c.execute("ALTER TABLE ai_cost_log ADD COLUMN rolled_up INTEGER DEFAULT 0")
    if cols:
        c.execute("CREATE INDEX IF NOT EXISTS idx_ai_cost_log_rolled ON ai_cost_log(rolled_up, created_at)")
    _acct.ensure_accounting_schema(c)  # F0.3: columnas de contabilidad verificable y tabla ai_tariffs
    conn.commit()


def _rollup_ai_cost_daily(c):
    """Suma a ai_cost_daily las filas de ai_cost_log aún no sumadas y las marca. Devuelve cuántas filas sumó.
    F0.3: además de los totales, suma aparte las filas con contabilidad verificable (columnas *_v2) para poder
    separar siempre el histórico legacy del nuevo."""
    cols = {r[1] for r in c.execute("PRAGMA table_info(ai_cost_log)")}
    # Tope fijado al principio: una fila que otro hilo escriba por esta misma conexión entre el INSERT y el
    # UPDATE no se marca como sumada sin haberse sumado.
    max_id, n = c.execute("SELECT MAX(id), COUNT(*) FROM ai_cost_log WHERE COALESCE(rolled_up, 0) = 0").fetchone()
    if not n:
        return 0
    c.execute(_acct.rollup_insert_sql(cols), (max_id,))
    c.execute("UPDATE ai_cost_log SET rolled_up = 1 WHERE COALESCE(rolled_up, 0) = 0 AND id <= ?", (max_id,))
    return n


def _vision_verdict_row(item_key, radar_id, verdict, title, price, created_at):
    """Fila resumida de vision_verdicts a partir del veredicto (dict o JSON). None si no hay veredicto."""
    if isinstance(verdict, str):
        try:
            verdict = json.loads(verdict) if verdict.strip() else None
        except Exception:
            verdict = None
    if not isinstance(verdict, dict) or not verdict:
        return None

    def _num(key):
        try:
            v = verdict.get(key)
            return None if v in (None, "") else float(v)
        except (TypeError, ValueError):
            return None

    def _flag(key):
        v = verdict.get(key)
        return None if v is None else int(bool(v))

    matches = [{k: m.get(k) for k in ("box_name", "category", "cash", "voucher", "qty") if k in m}
               for m in (verdict.get("bundled_matches") or []) if isinstance(m, dict)]
    skipped = [{"query": str(x.get("query", ""))[:80], "reason": x.get("reason")}
               for x in (verdict.get("bundled_skipped") or []) if isinstance(x, dict)]
    queries = [str(q)[:80] for q in (verdict.get("bundled_games_queries") or [])][:BUNDLE_MAX_EXTRAS]
    reason = str(verdict.get("reject_reason") or "")
    stage = "alert" if ("deal_type" in verdict or "cex_cash_net" in verdict) else "vision"
    return (
        str(item_key), str(created_at), stage, str(item_key).split(":", 1)[0], str(radar_id or ""),
        _flag("is_valid_deal"), _reason_class(reason), _anonymize_text(reason, 160),
        str(verdict.get("identified_model") or "")[:80], str(verdict.get("visual_confidence") or "") or None,
        _flag("has_defect_or_missing_parts"), _flag("includes_original_box"),
        int(_num("fraud_risk_score")) if _num("fraud_risk_score") is not None else None,
        verdict.get("deal_type"), str(verdict.get("deal_tier") or "") or None, _num("deal_score"),
        _num("cex_cash_net"), _num("p2p_net_profit"),
        json.dumps(queries, ensure_ascii=False) if queries else None,
        json.dumps(matches, ensure_ascii=False) if matches else None,
        json.dumps(skipped, ensure_ascii=False) if skipped else None,
        _anonymize_text(title), float(price) if price not in (None, "") else None,
        json.dumps(_learning_features(title, price, radar_id), ensure_ascii=False, separators=(",", ":")),
        LEARNING_FEATURES_VERSION,
    )


_VISION_VERDICT_INSERT = (
    "INSERT OR IGNORE INTO vision_verdicts (item_key, created_at, stage, platform, radar_id, is_valid, reject_class,"
    " reject_reason, identified_model, visual_confidence, has_defect, includes_box, fraud_risk, deal_type, deal_tier,"
    " deal_score, cex_cash_net, p2p_net_profit, bundled_queries_json, bundled_matches_json, bundled_skipped_json,"
    " title_anon, price, features_json, features_version)"
    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)


def record_vision_verdict(c, item_key, radar_id, verdict, title, price, created_at):
    """Conserva un veredicto de visión (idempotente por item_key + created_at + stage). No hace commit."""
    row = _vision_verdict_row(item_key, radar_id, verdict, title, price, created_at)
    if row is None:
        return False
    c.execute(_VISION_VERDICT_INSERT, row)
    return c.rowcount > 0


def _preserve_vision_verdicts(c):
    """Copia a vision_verdicts los veredictos de item_embeddings que aún no estén (respaldo del guardado en vivo)."""
    rows = c.execute(
        """SELECT e.item_key, e.radar_id, e.verdict_json, e.title, e.price, e.created_at
           FROM item_embeddings e
           LEFT JOIN vision_verdicts v ON v.item_key = e.item_key AND v.created_at = e.created_at
           WHERE v.item_key IS NULL AND COALESCE(e.verdict_json, '') != ''"""
    ).fetchall()
    copied = 0
    for item_key, radar_id, vj, title, price, created_at in rows:
        if record_vision_verdict(c, item_key, radar_id, vj, title, price, created_at):
            copied += 1
    return copied


def _preserve_prescreen_cache(c):
    """Copia a prescreen_decisions las decisiones de ai_prescreen_cache que no estén (las anteriores a F0.2).

    La caché solo guarda un hash del texto: estas filas no tienen título, radar ni características y se
    reconocen por features_version NULL. Las decisiones nuevas se escriben completas al decidir."""
    rows = c.execute(
        """SELECT p.cache_key, p.decision, p.reject_reason, p.confidence, p.evaluated_at
           FROM ai_prescreen_cache p
           WHERE NOT EXISTS (SELECT 1 FROM prescreen_decisions d
                             WHERE d.cache_key = p.cache_key AND d.created_at = p.evaluated_at)"""
    ).fetchall()
    for cache_key, decision, reason, confidence, evaluated_at in rows:
        c.execute(
            """INSERT INTO prescreen_decisions (cache_key, created_at, decision, confidence, reason_class, reject_reason)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (cache_key, evaluated_at, decision, confidence,
             _reason_class(reason) if decision != "proceed" else "", _anonymize_text(reason, 160)),
        )
    return len(rows)


def preserve_learning_data(conn):
    """Agrega y copia lo que las purgas borrarían. No hace commit: va en la transacción de quien llama."""
    c = conn.cursor()
    return {"ai_cost_rows": _rollup_ai_cost_daily(c), "vision_verdicts": _preserve_vision_verdicts(c),
            "prescreen_backfill": _preserve_prescreen_cache(c)}


def _purge_expired(c):
    """Purgas por antigüedad. De ai_cost_log solo las filas ya sumadas a ai_cost_daily."""
    statements = (
        ("DELETE FROM market_seen_items WHERE seen_at < datetime('now', '-45 days')", ()),
        ("DELETE FROM seen_items WHERE seen_at < datetime('now', '-45 days')", ()),
        ("DELETE FROM vinted_seen_items WHERE seen_at < datetime('now', '-45 days')", ()),
        ("DELETE FROM cex_cache WHERE updated_at < datetime('now', '-3 days')", ()),
        ("DELETE FROM cex_query_hits WHERE fetched_at < datetime('now', '-2 days')", ()),
        ("DELETE FROM ai_eval_cache WHERE evaluated_at < datetime('now', '-7 days')", ()),
        ("DELETE FROM ai_prescreen_cache WHERE evaluated_at < datetime('now', '-7 days')", ()),
        ("DELETE FROM ai_prompt_cache WHERE created_at < datetime('now', '-7 days')", ()),
        ("DELETE FROM ai_cost_log WHERE created_at < datetime('now', '-60 days') AND rolled_up = 1", ()),
        ("DELETE FROM seen_image_hashes WHERE seen_at < datetime('now', '-30 days')", ()),
        ("DELETE FROM item_embeddings WHERE created_at < datetime('now', '-30 days')", ()),
        ("DELETE FROM fraud_log WHERE created_at < datetime('now', '-60 days')", ()),
        ("DELETE FROM seller_profile_cache WHERE fetched_at < datetime('now', '-7 days')", ()),
        ("DELETE FROM price_history WHERE recorded_at < datetime('now', '-90 days')", ()),
    )
    deleted = {}
    for sql, params in statements:
        table = sql.split()[2]
        try:
            c.execute(sql, params)
            deleted[table] = c.rowcount
        except sqlite3.OperationalError as e:
            if "no such table" not in str(e):
                raise
    return deleted


def run_db_maintenance(conn=None):
    """Conserva lo útil y purga lo caducado en UNA transacción: si algo falla, no se agrega ni se borra nada."""
    close_after = False
    if conn is None:
        conn = get_db()
        close_after = True
    try:
        ensure_learning_tables(conn)
        if conn.in_transaction:
            conn.commit()
        conn.execute("BEGIN IMMEDIATE")
        # 4A.1: reservas abandonadas -> fila 'unknown' por su cota (antes de agregar, para que entren en el día)
        swept = _acct.sweep_expired_reservations(conn, time.time())
        preserved = preserve_learning_data(conn)
        deleted = _purge_expired(conn.cursor())
        deleted["ai_budget_reservations"] = _acct.purge_old_reservations(conn.cursor())
        deleted.update(_evs.run_maintenance(conn.cursor()))  # 4A.1: aplazados caducados y purga a 45 días
        deleted.update(_outbox.run_maintenance(conn.cursor()))  # 4A.2: avisos caducados y purga a 30 días
        deleted.update(purge_shadow_evaluations(conn.cursor()))  # 6C.1: lotes en sombra a 60 días
        preserved["reservations_swept"] = swept
        conn.commit()
        return {"preserved": preserved, "deleted": deleted}
    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        print(f"[WARN] Mantenimiento de BD (sin cambios, se reintentará): {e}")
        return None
    finally:
        if close_after:
            conn.close()


def init_db(conn=None):
    if conn is None:
        db_dir = os.path.dirname(DB_PATH)
        if db_dir:
            os.makedirs(db_dir, exist_ok=True)
        os.makedirs(KITS_DIR, exist_ok=True)
        conn = get_db()
    else:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA busy_timeout=30000;")
    c = conn.cursor()

    c.execute("""
        CREATE TABLE IF NOT EXISTS seen_items (
            item_id TEXT PRIMARY KEY,
            title TEXT,
            price REAL,
            seen_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS vinted_seen_items (
            item_id TEXT PRIMARY KEY,
            title TEXT,
            price REAL,
            seen_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS market_seen_items (
            platform TEXT,
            item_id TEXT,
            title TEXT,
            price REAL,
            state TEXT DEFAULT 'seen',
            seen_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (platform, item_id)
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS cex_cache (
            search_query TEXT PRIMARY KEY,
            box_name TEXT,
            cash_price REAL,
            voucher_price REAL,
            sell_price REAL,
            box_id TEXT DEFAULT '',
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS cex_query_hits (
            query TEXT PRIMARY KEY,
            hits_json TEXT NOT NULL,
            fetched_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS cex_catalog_mirror (
            box_id TEXT PRIMARY KEY,
            box_name TEXT,
            category_name TEXT,
            cash_price REAL,
            voucher_price REAL,
            sell_price REAL,
            last_synced DATETIME DEFAULT CURRENT_TIMESTAMP
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS ai_eval_cache (
            cache_key TEXT PRIMARY KEY,
            result_json TEXT,
            evaluated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS ai_prescreen_cache (
            cache_key TEXT PRIMARY KEY,
            decision TEXT,
            reject_reason TEXT,
            confidence TEXT,
            evaluated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS ai_prompt_cache (
            prompt_hash TEXT PRIMARY KEY,
            result_json TEXT,
            model TEXT,
            call_type TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS ai_cost_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            platform TEXT,
            radar_id TEXT,
            model TEXT,
            call_type TEXT,
            tokens_in INTEGER,
            tokens_out INTEGER,
            usd REAL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS seen_image_hashes (
            hash TEXT,
            platform TEXT,
            item_id TEXT,
            radar_id TEXT,
            seen_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS fraud_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            platform TEXT,
            item_id TEXT,
            title TEXT,
            price REAL,
            risk INTEGER,
            reasons_json TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS seller_profile_cache (
            platform TEXT,
            seller_id TEXT,
            profile_json TEXT,
            fetched_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (platform, seller_id)
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS fraud_samples (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            platform TEXT,
            item_id TEXT,
            seller_id TEXT DEFAULT '',
            item_url TEXT DEFAULT '',
            risk INTEGER DEFAULT 0,
            codes TEXT DEFAULT '',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            item_status TEXT,
            seller_status TEXT,
            checked_at TIMESTAMP,
            UNIQUE(platform, item_id)
        )
    """)
    c.execute("CREATE INDEX IF NOT EXISTS idx_fraud_samples_pending ON fraud_samples(checked_at, created_at)")
    c.execute("""
        CREATE TABLE IF NOT EXISTS item_embeddings (
            item_key TEXT PRIMARY KEY,
            radar_id TEXT,
            embedding BLOB,
            model TEXT,
            verdict_json TEXT DEFAULT '',
            title TEXT DEFAULT '',
            price REAL DEFAULT 0.0,
            seller_id TEXT DEFAULT '',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS deals (
            deal_id TEXT PRIMARY KEY,
            platform TEXT,
            item_id TEXT,
            radar_id TEXT,
            radar_name TEXT,
            mode TEXT DEFAULT 'resale',
            title TEXT,
            description TEXT,
            price REAL,
            landed_cost REAL,
            fees REAL,
            optimal_price REAL,
            net_profit REAL,
            deal_score INTEGER,
            identified_model TEXT,
            cex_search_query TEXT,
            cex_box_name TEXT,
            cex_cash REAL,
            cex_voucher REAL,
            cex_sell REAL,
            item_url TEXT,
            checkout_url TEXT,
            image_url TEXT,
            kit_folder TEXT,
            seller_city TEXT,
            is_local INTEGER DEFAULT 0,
            fast_msg TEXT,
            haggle_msg TEXT,
            seo_title TEXT,
            seo_description TEXT,
            value_add_tip TEXT,
            image_urls_json TEXT DEFAULT '[]',
            visual_notes TEXT DEFAULT '',
            deal_type TEXT DEFAULT 'direct_chollo',
            recommended_offer REAL DEFAULT 0,
            status TEXT DEFAULT 'alerted',
            bought_price REAL DEFAULT 0,
            sold_price REAL DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    try:
        cols = [col[1] for col in c.execute("PRAGMA table_info(cex_cache)").fetchall()]
        if "box_id" not in cols:
            c.execute("ALTER TABLE cex_cache ADD COLUMN box_id TEXT DEFAULT '';")

        deal_cols = [col[1] for col in c.execute("PRAGMA table_info(deals)").fetchall()]
        if "image_urls_json" not in deal_cols:
            c.execute("ALTER TABLE deals ADD COLUMN image_urls_json TEXT DEFAULT '[]';")
        if "visual_notes" not in deal_cols:
            c.execute("ALTER TABLE deals ADD COLUMN visual_notes TEXT DEFAULT '';")
        if "deal_type" not in deal_cols:
            c.execute("ALTER TABLE deals ADD COLUMN deal_type TEXT DEFAULT 'direct_chollo';")
        if "recommended_offer" not in deal_cols:
            c.execute("ALTER TABLE deals ADD COLUMN recommended_offer REAL DEFAULT 0;")
        # Cartera: fechas, notas, comisiones de venta y último cambio de estado
        for col_name, col_def in (
            ("bought_at", "DATETIME"), ("sold_at", "DATETIME"), ("notes", "TEXT DEFAULT ''"),
            ("sale_fees", "REAL DEFAULT 0"), ("status_changed_at", "DATETIME"),
            ("alert_context_json", "TEXT DEFAULT ''"),
        ):
            if col_name not in deal_cols:
                try:
                    c.execute(f"ALTER TABLE deals ADD COLUMN {col_name} {col_def};")
                except sqlite3.OperationalError:
                    pass  # Otro contenedor la añadió a la vez
        ensure_deal_events_table(conn)
        ensure_alert_feedback_table(conn)

        # T1.6: motivo de fin y tokens de razonamiento por llamada (detecta MAX_TOKENS)
        for col_name, col_def in (("finish_reason", "TEXT"), ("tokens_thoughts", "INTEGER DEFAULT 0")):
            try:
                c.execute(f"ALTER TABLE ai_cost_log ADD COLUMN {col_name} {col_def};")
            except sqlite3.OperationalError:
                pass  # columna ya existente (o añadida a la vez por otro contenedor)

        # T1.13: tokens de entrada por modalidad (imagen/texto) para decidir la resolución de imagen
        for col_name, col_def in (("tokens_img", "INTEGER DEFAULT 0"), ("tokens_text", "INTEGER DEFAULT 0")):
            try:
                c.execute(f"ALTER TABLE ai_cost_log ADD COLUMN {col_name} {col_def};")
            except sqlite3.OperationalError:
                pass

        # 4B: versión de la respuesta de IA guardada (NULL = anterior a 4B, se sigue sirviendo hasta caducar)
        for tbl, col_name in (("ai_prescreen_cache", "cache_version"), ("ai_eval_cache", "cache_version"),
                              ("ai_eval_cache", "ident_key"), ("ai_eval_cache", "radar_id")):
            try:
                c.execute(f"ALTER TABLE {tbl} ADD COLUMN {col_name} TEXT;")
            except sqlite3.OperationalError:
                pass
        try:
            c.execute("CREATE INDEX IF NOT EXISTS idx_ai_eval_cache_ident ON ai_eval_cache(ident_key)")
        except sqlite3.OperationalError:
            pass

        embed_cols = [col[1] for col in c.execute("PRAGMA table_info(item_embeddings)").fetchall()]
        if "seller_id" not in embed_cols:
            c.execute("ALTER TABLE item_embeddings ADD COLUMN seller_id TEXT DEFAULT '';")

        # T3.5: estado de visto vs reservado en market_seen_items para re-chequeo al caer la reserva
        try:
            c.execute("ALTER TABLE market_seen_items ADD COLUMN state TEXT DEFAULT 'seen';")
        except sqlite3.OperationalError:
            pass  # columna ya existente (o añadida a la vez por otro contenedor)

        ensure_cex_price_sources(conn)  # 6C.3

        # 4A.1: observación global + evaluación por radar + reclamación de avisos (aditivo, sin reevaluar el histórico)
        _evs.ensure_schema(conn)
        # 4A.2: bandeja de salida de avisos (vacía al migrar: el histórico no se reenvía)
        _outbox.ensure_schema(conn)
        _svc.ensure_schema(conn)

        run_db_maintenance(conn)

        c.execute("CREATE INDEX IF NOT EXISTS idx_market_seen_at ON market_seen_items(seen_at)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_deals_status ON deals(status)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_deals_created ON deals(created_at)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_ai_cost_created ON ai_cost_log(created_at)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_ai_cost_radar ON ai_cost_log(radar_id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_prescreen_eval_at ON ai_prescreen_cache(evaluated_at)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_prompt_cache_created ON ai_prompt_cache(created_at)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_seen_image_hashes ON seen_image_hashes(hash)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_seen_image_hashes_time ON seen_image_hashes(seen_at)")
        try:
            c.execute("""
                DELETE FROM seen_image_hashes
                WHERE rowid NOT IN (
                    SELECT MIN(rowid)
                    FROM seen_image_hashes
                    GROUP BY item_id, hash
                )
            """)
        except Exception:
            pass
        c.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_seen_img_item_hash ON seen_image_hashes(item_id, hash)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_seen_image_hashes_radar_seen ON seen_image_hashes(radar_id, seen_at DESC)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_fraud_log_created ON fraud_log(created_at)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_item_embeddings_radar ON item_embeddings(radar_id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_item_embeddings_time ON item_embeddings(created_at)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_embeddings_radar_price_date ON item_embeddings(radar_id, price, created_at)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_cex_mirror_synced ON cex_catalog_mirror(last_synced)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_cex_mirror_box_name ON cex_catalog_mirror(box_name)")

        c.execute("""
            CREATE TABLE IF NOT EXISTS price_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                radar_name TEXT,
                platform TEXT,
                price REAL,
                recorded_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        """)
        c.execute("CREATE INDEX IF NOT EXISTS idx_price_history_radar ON price_history(radar_name, recorded_at)")

        c.execute("""
            CREATE TABLE IF NOT EXISTS seller_reputation (
                seller_id TEXT PRIMARY KEY,
                platform TEXT,
                total_seen INTEGER DEFAULT 1,
                fraud_flags INTEGER DEFAULT 0,
                avg_risk_score REAL DEFAULT 0.0,
                last_seen DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.commit()
        migrate_seller_reputation(conn)
    except Exception as e:
        print(f"[WARN] Mantenimiento de BD: {e}")

    conn.commit()
    try:
        ensure_learning_tables(conn)
    except Exception as e:
        print(f"[WARN] Tablas de histórico de aprendizaje: {e}")

    # 4A.2: el espejo CeX ya no se sincroniza al arrancar; lo programa maybe_sync_cex_mirror (wallapop-sniper)
    # según la última sincronización correcta guardada en cex_sync_runs
    try:
        ensure_cex_sync_table(conn)
    except sqlite3.OperationalError as e:
        print(f"[WARN] cex_sync_runs: {e}")

    return conn


# ==================== CONTABILIDAD DE COSTE IA & PRESUPUESTO ====================

def calculate_ai_cost_usd(model, tokens_in, tokens_out, thoughts_tokens=0, pricing=None):
    """Importe que se carga al presupuesto por una llamada (F0.3, tarifas verificadas en ai_accounting).

    tokens_out es la salida visible y thoughts_tokens el razonamiento (ambos a precio de salida). Un modelo sin
    tarifa verificada no recibe una tarifa por subcadena: se carga la cota conservadora (máximo de la tabla) y
    la fila queda como «no verificada». Con pricing (ya calculado por log_ai_cost) devuelve su importe."""
    if pricing is None:
        usage = _acct.Usage(input_tokens=max(0, int(tokens_in or 0)), output_tokens=max(0, int(tokens_out or 0)),
                            reasoning_tokens=max(0, int(thoughts_tokens or 0)))
        pricing = _acct.price_call(_acct.provider_of(model), model, usage)
    return round(float(pricing.usd), 9)


_warned_unverified_models = set()


def _prompt_tokens_by_modality(usage):
    """T1.13: (tokens_img, tokens_text) de usageMetadata.promptTokensDetails ([{modality, tokenCount}])."""
    img = text = 0
    try:
        for d in (usage or {}).get("promptTokensDetails") or []:
            mod = str(d.get("modality", "")).upper()
            n = int(d.get("tokenCount") or 0)
            if mod == "IMAGE":
                img += n
            elif mod == "TEXT":
                text += n
    except Exception:
        return 0, 0
    return img, text


def _limit_ai_db_wait(conn, deadline):
    """Acota cada espera SQLite del gateway; el llamador restaura el PRAGMA al salir."""
    if conn is not None and deadline is not None:
        current_ms = conn.execute("PRAGMA busy_timeout").fetchone()[0]
        remaining_ms = max(0, int((deadline - time.monotonic()) * 1000))
        conn.execute(f"PRAGMA busy_timeout={min(current_ms, remaining_ms)}")


def log_ai_cost(conn, platform, radar_id, model, call_type, tokens_in, tokens_out, thoughts_tokens=0, finish_reason=None,
                tokens_img=0, tokens_text=0, deadline=None, *, usage=None, provider=None, model_resolved=None,
                provider_cost=None, price=None, item_key=None, request_id=None, attempt=None, outcome=None,
                http_status=None, latency_ms=None, reservation_id=None):
    """Registra una llamada (o un intento fallido) en ai_cost_log. F0.3: tarifa exacta conservada (tariff_id),
    estado del coste, importe estimado y el del proveedor por separado, y atribución por anuncio e intento.
    Devuelve el CallPrice aplicado (None si no hay conexión)."""
    if not conn:
        return None
    original_busy_timeout = None
    price_obj = None
    try:
        if deadline is not None:
            original_busy_timeout = conn.execute("PRAGMA busy_timeout").fetchone()[0]
        provider = provider or _acct.provider_of(model)
        if usage is None:
            usage = _acct.Usage(input_tokens=max(0, int(tokens_in or 0)), output_tokens=max(0, int(tokens_out or 0)),
                                reasoning_tokens=max(0, int(thoughts_tokens or 0)),
                                image_tokens=max(0, int(tokens_img or 0)), text_tokens=max(0, int(tokens_text or 0)))
        price_obj = price or _acct.price_call(provider, model, usage, resolved=model_resolved,
                                              provider_cost=provider_cost)
        usd = calculate_ai_cost_usd(model, usage.input_tokens, usage.output_tokens, usage.reasoning_tokens,
                                    pricing=price_obj)
        if price_obj.cost_status == _acct.COST_UNVERIFIED and model not in _warned_unverified_models:
            _warned_unverified_models.add(model)
            print(f"[AI_COST] AVISO: sin tarifa verificada para {_redact(model)} ({price_obj.reason}); "
                  f"se carga al presupuesto la cota máxima y la fila queda como no verificada.")
        c = conn.cursor()
        row_reservation = None
        if reservation_id:
            # 4A.1: la fila del intento y la liquidación de su reserva van en la MISMA transacción
            _limit_ai_db_wait(conn, deadline)
            if not conn.in_transaction:
                conn.execute("BEGIN IMMEDIATE")  # leer y liquidar la reserva sin que otro proceso la caduque entre medias
            usd, row_reservation = _acct.settle_reservation(c, reservation_id, usd)
            if usd is None:  # ya liquidada (reintento de anotación): no se carga otra vez
                conn.commit()
                return price_obj
        tokens_in_v, total_out = usage.input_tokens, usage.billed_output_tokens
        base = (platform, radar_id or "", model or "", call_type or "unknown", tokens_in_v, total_out, usd)
        statements = (
            ("""INSERT INTO ai_cost_log (platform, radar_id, model, call_type, tokens_in, tokens_out, usd,
                                        finish_reason, tokens_thoughts, tokens_img, tokens_text, created_at,
                                        item_key, provider, model_resolved, request_id, attempt, outcome, http_status,
                                        latency_ms, tokens_cached, cost_status, usd_estimated, usd_provider, tariff_id,
                                        reservation_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
             base + (finish_reason, usage.reasoning_tokens, usage.image_tokens, usage.text_tokens,
                     item_key or None, provider, (str(model_resolved)[:80] if model_resolved else None),
                     request_id, attempt, outcome, http_status, latency_ms, usage.cached_tokens,
                     price_obj.cost_status, price_obj.usd_estimated, price_obj.usd_provider,
                     price_obj.tariff.tariff_id if price_obj.tariff else None, row_reservation)),
            # BD con F0.3 pero sin la columna de reservas (4A.1)
            ("""INSERT INTO ai_cost_log (platform, radar_id, model, call_type, tokens_in, tokens_out, usd,
                                        finish_reason, tokens_thoughts, tokens_img, tokens_text, created_at,
                                        item_key, provider, model_resolved, request_id, attempt, outcome, http_status,
                                        latency_ms, tokens_cached, cost_status, usd_estimated, usd_provider, tariff_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
             base + (finish_reason, usage.reasoning_tokens, usage.image_tokens, usage.text_tokens,
                     item_key or None, provider, (str(model_resolved)[:80] if model_resolved else None),
                     request_id, attempt, outcome, http_status, latency_ms, usage.cached_tokens,
                     price_obj.cost_status, price_obj.usd_estimated, price_obj.usd_provider,
                     price_obj.tariff.tariff_id if price_obj.tariff else None)),
            # BD sin migrar a F0.3
            ("""INSERT INTO ai_cost_log (platform, radar_id, model, call_type, tokens_in, tokens_out, usd,
                                        finish_reason, tokens_thoughts, tokens_img, tokens_text, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)""",
             base + (finish_reason, usage.reasoning_tokens, usage.image_tokens, usage.text_tokens)),
            # BD sin columnas nuevas: registrar al menos el coste
            ("""INSERT INTO ai_cost_log (platform, radar_id, model, call_type, tokens_in, tokens_out, usd, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)""", base),
        )
        last_error = None
        for sql, params in statements:
            try:
                # Un bloqueo también llega aquí: cada espera se acota al plazo restante, nunca se repite entera.
                _limit_ai_db_wait(conn, deadline)
                c.execute(sql, params)
                last_error = None
                break
            except sqlite3.OperationalError as e:
                last_error = e
                if "locked" in str(e).lower() or "busy" in str(e).lower():
                    break
        if last_error is not None:
            raise last_error
        if price_obj.tariff is not None:
            try:
                _acct.record_tariff(c, price_obj.tariff)
            except sqlite3.OperationalError:
                pass  # BD sin migrar: la tarifa queda identificada por tariff_id en código
        _limit_ai_db_wait(conn, deadline)
        conn.commit()
        try:  # mantiene al día el gasto memorizado de este proceso
            key = _cost_cache_key(conn)
            day, _bounds = _ai_budget_day()
            with _today_cost_lock:
                hit = _today_cost_cache.get(key)
                if hit and hit[1] == day:
                    _today_cost_cache[key] = (hit[0], day, hit[2] + float(usd or 0.0))
                elif hit:  # memorizado de otro día: se descarta y la próxima lectura hace el SUM
                    del _today_cost_cache[key]
                for month_key in [k for k in _month_cost_cache if k[0] == key]:
                    del _month_cost_cache[month_key]
        except Exception:
            pass
    except Exception as e:
        if reservation_id:
            # Sin anotar no puede quedar liquidada: la reserva sigue pendiente y caduca cargando su cota.
            try:
                conn.rollback()
            except Exception:
                pass
        # Un intento sin consumo (unbilled) que no se pudo anotar no pausa la IA; uno facturable, sí, salvo que
        # tenga reserva (4A.1): la reserva pendiente ya cuenta y caduca cargando su cota, no se pierde el gasto.
        if not reservation_id and (price_obj is None or float(price_obj.usd or 0) > 0):
            with _today_cost_lock:
                failed_key = _cost_cache_key(conn)
                _ai_accounting_failed.add(conn if isinstance(failed_key, int) else failed_key)
        print(f"[WARN] Error registrando coste IA: {_redact(e)}; "
              f"no persistido model={_redact(model)} tokens_in={tokens_in} "
              f"tokens_out={tokens_out} thoughts={thoughts_tokens}")
    finally:
        if original_busy_timeout is not None:
            conn.execute(f"PRAGMA busy_timeout={original_busy_timeout}")
    return price_obj


_TODAY_COST_TTL_S = 60.0
_today_cost_cache = {}  # clave de BD -> (monotonic, día de Madrid, gasto de ese día)
_today_cost_lock = threading.Lock()
_month_cost_cache = {}
_ai_accounting_failed = set()  # detener gasto si una llamada facturada no pudo contabilizarse


def _cost_cache_key(conn):
    """Ruta del fichero de la BD (las conexiones son por hilo); en memoria, la propia conexión."""
    try:
        for _seq, name, path in conn.execute("PRAGMA database_list").fetchall():
            if name == "main" and path:
                return path
    except Exception:
        pass
    return id(conn)


def _ai_budget_day():
    """Día civil de Madrid y sus límites en UTC (formato de created_at), con el mismo reloj que el tope mensual."""
    return _acct.local_day_bounds_utc(_ai_budget_now().astimezone(ZoneInfo("Europe/Madrid")))


def get_today_ai_cost(conn):
    """Gasto de IA del día LOCAL (T1.8), memorizado 60 s para no ejecutar un SUM en cada llamada.
    S1.1: la caché es del día en que se leyó; pasada la medianoche se descarta. Si no se puede leer, pausa (inf)."""
    if not conn:
        return 0.0
    key = _cost_cache_key(conn)
    day, bounds = _ai_budget_day()
    now = time.monotonic()
    with _today_cost_lock:
        hit = _today_cost_cache.get(key)
        if hit and hit[1] == day and now - hit[0] < _TODAY_COST_TTL_S:
            return hit[2]
    try:
        total = _acct.budget_spend(conn, bounds)
    except Exception as exc:
        print(f"[BUDGET] No se puede consultar el gasto diario: {_redact(exc)}. IA pausada.")
        return math.inf
    with _today_cost_lock:
        _today_cost_cache[key] = (now, day, total)
    return total


def _ai_budget_now():
    return datetime.now(ZoneInfo("Europe/Madrid"))


def get_month_ai_cost(conn, refresh=False):
    """Mes civil de Madrid; refresh evita cachés obsoletas de otros procesos antes de pagar."""
    if conn is None:
        return 0.0
    local_now = _ai_budget_now().astimezone(ZoneInfo("Europe/Madrid"))
    bounds = _acct.local_month_bounds_utc(local_now)
    db_key = _cost_cache_key(conn)
    cache_key = (db_key, local_now.strftime("%Y-%m"))
    now = time.monotonic()
    with _today_cost_lock:
        if (conn if isinstance(db_key, int) else db_key) in _ai_accounting_failed:
            return math.inf
        hit = _month_cost_cache.get(cache_key)
        if not refresh and isinstance(db_key, str) and hit and now - hit[0] < 60:
            return hit[1]
    try:
        total = _acct.budget_spend(conn, bounds)
    except Exception as exc:
        print(f"[BUDGET] No se puede consultar el gasto mensual: {_redact(exc)}. IA pausada.")
        return math.inf
    with _today_cost_lock:
        # Solo conservar un mes por BD; no arrastrar una caché de noviembre a diciembre.
        for old in [k for k in _month_cost_cache if k[0] == db_key]:
            del _month_cost_cache[old]
        _month_cost_cache[cache_key] = (now, total)
    return total


def ai_budget_snapshot(conn):
    """Cifras del cortafuegos para los informes (/costes, /estado, tools/cost_report.py): mismas funciones y
    ventanas (día y mes de Madrid) que _assert_ai_budget_available."""
    local_now = _ai_budget_now().astimezone(ZoneInfo("Europe/Madrid"))
    month_bounds = _acct.local_month_bounds_utc(local_now)
    return {"today": get_today_ai_cost(conn), "month": get_month_ai_cost(conn, refresh=True),
            "month_logged": _acct.logged_spend(conn, month_bounds),
            "reserved_pending": _acct.pending_reserved(conn, month_bounds),
            "daily_limit": AI_DAILY_BUDGET_USD, "monthly_limit": AI_MONTHLY_BUDGET_USD,
            "day": _ai_budget_day()[0], "month_bounds_utc": month_bounds}


def _assert_ai_budget_available(conn, deadline=None):
    if conn is None:
        raise BudgetExceededError("IA pausada: no hay conexión para contabilizar el gasto.")
    _limit_ai_db_wait(conn, deadline)
    month_cost = get_month_ai_cost(conn, refresh=True)
    if month_cost >= AI_MONTHLY_BUDGET_USD or not math.isfinite(AI_MONTHLY_BUDGET_USD):
        raise BudgetExceededError(f"Presupuesto IA mensual alcanzado ({month_cost:.6f}$ / {AI_MONTHLY_BUDGET_USD:.2f}$).")
    _limit_ai_db_wait(conn, deadline)
    if get_today_ai_cost(conn) >= AI_DAILY_BUDGET_USD:
        raise BudgetExceededError("Presupuesto IA diario alcanzado.")


_RESERVATION_OWNER = f"{socket.gethostname()}:{os.getpid()}"


def _reserve_ai_attempt(conn, deadline, reservation_id, usd_bound, meta):
    """4A.1: reserva atómica (entre procesos) del presupuesto de UN intento antes de la llamada de red.
    Con BD en fichero usa una conexión propia y corta: la del escáner puede tener una transacción implícita abierta
    que no se debe confirmar ni deshacer desde aquí. En memoria (tests) usa la recibida. Lanza BudgetExceededError."""
    if conn is None:
        raise BudgetExceededError("IA pausada: no hay conexión para contabilizar el gasto.")
    db_key = _cost_cache_key(conn)
    with _today_cost_lock:
        if (conn if isinstance(db_key, int) else db_key) in _ai_accounting_failed:
            raise BudgetExceededError("IA pausada: una llamada facturada no pudo contabilizarse.")
    remaining = max(0.0, (deadline - time.monotonic()) if deadline is not None else 30.0)
    own = isinstance(db_key, str)
    rconn = get_db_connection(db_key, timeout=min(30.0, remaining)) if own else conn
    try:
        if not own and rconn.in_transaction:
            rconn.commit()
        _limit_ai_db_wait(rconn, deadline)
        ok, reason = _acct.reserve_budget(rconn, reservation_id, usd_bound, AI_DAILY_BUDGET_USD,
                                          AI_MONTHLY_BUDGET_USD, _ai_budget_now(),
                                          meta=dict(meta, owner=_RESERVATION_OWNER))
    except sqlite3.OperationalError as exc:
        raise BudgetExceededError(f"IA pausada: no se pudo reservar presupuesto ({_redact(exc)}).")
    finally:
        if own:
            rconn.close()
    if not ok:
        raise BudgetExceededError(reason)


AI_MAX_CONCURRENCY = int(os.getenv("AI_MAX_CONCURRENCY", "3"))
_AI_GATEWAY_SEMAPHORE = threading.Semaphore(AI_MAX_CONCURRENCY)
# T1.6: presupuesto de salida de los modelos Gemini no lite (incluye el thinking, que no se puede desactivar)
GEMINI_NON_LITE_MAX_OUTPUT_TOKENS = 2048
# 5B.2, solo evaluaciones (call_type «vision_eval»): un inventario por artículo no cabe en los límites de producción.
VISION_EVAL_MAX_OUTPUT_TOKENS = 2000
VISION_EVAL_THINKING_OUTPUT_TOKENS = 4096
VISION_EVAL_ATTEMPT_TIMEOUT_S = 45
# 6C.1, solo la sombra de lotes (bundle_shadow): salida para un inventario (máximo del piloto con flash-lite: 747)
LOT_SHADOW_CALL_TYPE = "lot_shadow"
LOT_SHADOW_MAX_OUTPUT_TOKENS = 1500


class ModelBreaker:
    """Fallos consecutivos por modelo, compartidos entre los hilos del proceso."""

    def __init__(self):
        self._lock = threading.Lock()
        self._failures = {}
        self._open_until = {}

    def allow(self, model):
        with self._lock:
            return time.monotonic() >= self._open_until.get(model, 0)

    def record_success(self, model):
        with self._lock:
            self._failures.pop(model, None)
            self._open_until.pop(model, None)

    def record_failure(self, model, retry_after=None):
        cooldown = 300.0
        if retry_after is not None:
            try:
                seconds = float(retry_after)
            except (TypeError, ValueError):
                try:
                    seconds = parsedate_to_datetime(retry_after).timestamp() - time.time()
                except (TypeError, ValueError, AttributeError, OverflowError):
                    seconds = 0
            if math.isfinite(seconds) and seconds > 0:
                cooldown = seconds
        with self._lock:
            failures = self._failures.get(model, 0) + 1
            self._failures[model] = failures
            if failures >= 3:
                self._open_until[model] = max(
                    self._open_until.get(model, 0), time.monotonic() + cooldown)


class _AIHTTPClient:
    """curl tiene timeout total de transferencia; una sesión por hilo, sin reintentos."""

    def __init__(self):
        self._local = threading.local()

    def post(self, url, **kwargs):
        session = getattr(self._local, "session", None)
        if session is None:
            session = self._local.session = requests.Session()
        return session.post(url, **kwargs)


_MODEL_BREAKER = ModelBreaker()


class _ReadOnlyBreaker:
    """6C.1: la sombra respeta el cortacircuitos de producción, pero ni sus fallos lo abren ni sus aciertos lo cierran."""

    def __init__(self, breaker):
        self.allow = breaker.allow

    def record_success(self, model):
        pass

    def record_failure(self, model, retry_after=None):
        pass


_AI_HTTP_SESSION = _AIHTTPClient()


class BudgetExceededError(RuntimeError):
    """Lanzada al alcanzar el límite mensual/diario o perder la contabilidad del gasto."""
    pass


def repair_and_parse_json(raw_text: str, schema_defaults: dict = None):
    """
    Limpiador y reparador determinista de JSON local (CORRECION_FALLOS.md 3.2).
    1. Recorta bloques Markdown (```json ... ```) y texto conversacional exterior.
    2. Convierte literales Python (True, False, None) a JSON (true, false, null).
    3. Repara comas finales en objetos y listas (trailing commas).
    4. Repara saltos de línea y caracteres de control no escapados dentro de cadenas.
    5. Soporta objetos envueltos en listas (e.g. [ {...} ]).
    6. Valida y rellena valores por defecto según schema_defaults (cero caídas por campos faltantes).
    """
    if not raw_text or not isinstance(raw_text, str):
        return dict(schema_defaults) if schema_defaults else None

    text = raw_text.strip()
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.MULTILINE)
    text = re.sub(r"\s*```$", "", text, flags=re.MULTILINE)
    text = text.strip()

    start_brace = text.find("{")
    end_brace = text.rfind("}")
    start_bracket = text.find("[")
    end_bracket = text.rfind("]")

    target_text = text
    if start_brace != -1 and end_brace != -1 and end_brace > start_brace:
        if start_bracket == -1 or start_brace < start_bracket:
            target_text = text[start_brace:end_brace + 1]
        elif start_bracket != -1 and end_bracket != -1 and end_bracket > start_bracket:
            target_text = text[start_bracket:end_bracket + 1]
    elif start_bracket != -1 and end_bracket != -1 and end_bracket > start_bracket:
        target_text = text[start_bracket:end_bracket + 1]

    parsed = None
    try:
        parsed = json.loads(target_text)
    except Exception:
        pass

    if parsed is None:
        cand = target_text
        cand = re.sub(r'\bTrue\b', 'true', cand)
        cand = re.sub(r'\bFalse\b', 'false', cand)
        cand = re.sub(r'\bNone\b', 'null', cand)
        cand = re.sub(r',\s*([}\]])', r'\1', cand)
        try:
            parsed = json.loads(cand)
        except Exception:
            try:
                cand_lines = re.sub(r'(?<!\\)\n', r'\\n', cand)
                parsed = json.loads(cand_lines)
            except Exception:
                try:
                    cand_quotes = re.sub(r"(?<=[{\[,:\s])'([^']+?)'(?=[}\],:\s])", r'"\1"', cand)
                    parsed = json.loads(cand_quotes)
                except Exception:
                    pass

    if isinstance(parsed, list) and len(parsed) > 0 and isinstance(parsed[0], dict):
        parsed = parsed[0]

    if not isinstance(parsed, dict):
        if schema_defaults:
            return dict(schema_defaults)
        return None

    if schema_defaults:
        result = dict(schema_defaults)
        for k, default_val in schema_defaults.items():
            if k in parsed and parsed[k] is not None:
                if isinstance(default_val, (int, float)) and not isinstance(default_val, bool):
                    try:
                        result[k] = type(default_val)(parsed[k])
                    except (ValueError, TypeError):
                        result[k] = default_val
                elif isinstance(default_val, bool):
                    if isinstance(parsed[k], bool):
                        result[k] = parsed[k]
                    elif isinstance(parsed[k], str):
                        result[k] = parsed[k].lower() in ("true", "1", "yes", "si", "sí")
                    else:
                        result[k] = bool(parsed[k])
                elif isinstance(default_val, str):
                    result[k] = str(parsed[k])
                elif isinstance(default_val, list):
                    if isinstance(parsed[k], list):
                        result[k] = parsed[k]
                    else:
                        result[k] = [parsed[k]]
                else:
                    result[k] = parsed[k]
            else:
                result[k] = default_val
        for k, v in parsed.items():
            if k not in result:
                result[k] = v
        return result

    return parsed


PROMPT_CACHE_KEY_VERSION = 2


def _sha256_text(s):
    return hashlib.sha256((s or "").encode("utf-8")).hexdigest()


def prompt_cache_key(call_type, prompt, images_b64=None, gemini_models=(), openrouter_models=(),
                     schema_defaults=None, max_tokens=None, temperature=None, namespace="", context=""):
    """5A: clave de `ai_prompt_cache` (v2). Antes: tipo + prompt + 128 caracteres de cabeza y cola de cada foto, sin
    modelo ni proveedor: una respuesta de un modelo podía servirse a otro. Ahora entran la cadena SOLICITADA con su
    proveedor y en orden (`gemini:<id>`, `openrouter:<id>`), la huella SHA-256 del base64 COMPLETO de cada foto (la
    resolución, el recorte y la calidad cambian los bytes), el esquema, `max_tokens`, la temperatura, el espacio de
    nombres (evaluaciones) y un contexto libre (p. ej. la configuración de imagen). El modelo que respondió de verdad
    se guarda en la fila (`model`) y en `ai_cost_log` (`model_resolved`)."""
    spec = {
        "v": PROMPT_CACHE_KEY_VERSION, "ns": namespace or "", "ctx": context or "", "call_type": call_type or "general",
        "prompt": _sha256_text(prompt),
        "images": [hashlib.sha256(img.encode("ascii", errors="ignore")).hexdigest()
                   for img in (images_b64 or []) if isinstance(img, str)],
        "models": [f"gemini:{m}" for m in (gemini_models or [])] + [f"openrouter:{m}" for m in (openrouter_models or [])],
        "schema": _sha256_text(json.dumps(schema_defaults, sort_keys=True, ensure_ascii=False)) if schema_defaults else None,
        "max_tokens": int(max_tokens) if max_tokens is not None else None,
        "temperature": round(float(temperature), 4) if temperature is not None else None,
    }
    return "v2:" + _sha256_text(json.dumps(spec, sort_keys=True))


def _legacy_prompt_cache_key(call_type, prompt, images_b64):
    """Clave anterior a 5A (sin modelo; foto por cabeza, cola y longitud). Solo se LEE, y solo si la fila la respondió
    un modelo de la cadena pedida: así no se invalida de golpe el histórico (caduca a los 7 días)."""
    hasher = hashlib.sha256()
    hasher.update((call_type or "general").encode("utf-8"))
    hasher.update(b"::")
    hasher.update(prompt.encode("utf-8"))
    for img in (images_b64 or []):
        if isinstance(img, str):
            hasher.update(img[:128].encode("ascii", errors="ignore"))
            hasher.update(img[-128:].encode("ascii", errors="ignore"))
            hasher.update(str(len(img)).encode("ascii"))
    return hasher.hexdigest()


def ai_gateway_call(
    prompt: str,
    images_b64: list = None,
    candidate_models: list = None,
    openrouter_models: list = None,
    max_tokens: int = 300,
    temperature: float = 0.1,
    conn=None,
    platform: str = "SYSTEM",
    radar_id: str = "",
    call_type: str = "general",
    timeout: int = 15,
    enforce_budget: bool = True,
    schema_defaults: dict = None,
    deadline_s: float = None,
    item_key: str = None,
    cache_mode: str = "default",
    cache_namespace: str = "",
    cache_context: str = "",
    strict_models: bool = False,
    request_id: str = None,
    meta: dict = None,
    openrouter_provider: dict = None,
    openrouter_reasoning: dict = None,
):
    """
    AI Gateway Centralizado con Cortafuegos de Presupuesto (CORRECION_FALLOS.md 3.1 & 2.4 & 3.2):
    1. Límites mensual y diario: valida el gasto acumulado (0.10 USD/mes por defecto). Si se supera,
       lanza BudgetExceededError bloqueando cualquier llamada adicional de inmediato.
    2. Control de Concurrencia y Abort Timeout: Limita llamadas concurrentes a AI_MAX_CONCURRENCY con timeout estricto.
    3. Parámetro max_tokens estricto: Todo llamado fuerza un maxOutputTokens acotado (150-450) para evitar
       respuestas kilométricas de alto coste.
    4. Telemetría centralizada: Registra automáticamente cada llamada en ai_cost_log con desglose de tokens y coste.
    5. Reparación local determinista: Parsea las respuestas mediante repair_and_parse_json para 0 reintentos por API.
    6. Caché Local SHA-256 (Tier 2): Si un prompt idéntico ya fue evaluado, devuelve el resultado cacheado con 0 coste y 0 tokens.
    7. Schema Validation con Fallback: Asegura esquema completo con valores por defecto ante respuestas parciales.
    8. F0.3: cada intento (éxito, truncado, error HTTP, timeout) queda en ai_cost_log con request_id, número de
       intento, latencia, modelo resuelto por el proveedor, estado del coste y anuncio (item_key).
    9. 5A, solo para evaluaciones (producción no los pasa y se comporta igual):
       - cache_mode="off": ni lee ni escribe `ai_prompt_cache`. `cache_namespace` aísla las claves y exige que la fila
         la respondiera el modelo pedido; `cache_context` añade la configuración (resolución, recorte…).
       - strict_models=True: solo los modelos pasados, en ese orden, sin cadena por defecto, sin respaldos implícitos
         y sin saltar los «3.8»; un modelo con el cortacircuitos abierto no se sustituye: queda en `meta["errors"]`.
       - request_id: identificador propio de los intentos en ai_cost_log; `meta` (dict) recibe request_id, estado de
         la caché, modelo y proveedor que respondieron, modelo resuelto y errores.
    10. 5B.2: `openrouter_provider` (p. ej. `only`, `zdr`, `data_collection`, `allow_fallbacks`) y
        `openrouter_reasoning` se envían tal cual a OpenRouter y solo si se pasan. Con call_type «vision_eval» la
        salida y el plazo por intento admiten un inventario completo (VISION_EVAL_*).
    11. 6C.1: call_type «lot_shadow» (bundle_shadow) tiene su propio límite de salida y no altera el cortacircuitos.
    """
    meta = meta if isinstance(meta, dict) else {}
    if cache_mode not in ("default", "off"):
        raise ValueError(f"cache_mode desconocido: {cache_mode!r}")
    if not prompt:
        return dict(schema_defaults) if schema_defaults else None
    # Cadena solicitada (antes se resolvía dentro del semáforo; ahora forma parte de la clave de la caché)
    if strict_models:
        candidate_models = list(candidate_models or [])
        openrouter_models = list(openrouter_models or [])
        if not (candidate_models or openrouter_models):
            raise ValueError("strict_models exige al menos un modelo explícito")
    elif not candidate_models:
        candidate_models = ["gemini-3.5-flash-lite"]
        if openrouter_models is None:
            openrouter_models = ["google/gemini-2.5-flash-lite", "openai/gpt-4o-mini"]
    elif openrouter_models is None:
        openrouter_models = []
    requested_chain = list(candidate_models) + list(openrouter_models)
    request_id = str(request_id) if request_id else uuid.uuid4().hex[:12]
    meta.update(request_id=request_id, cache="off" if cache_mode == "off" else "miss", requested=requested_chain,
                model_used=None, provider_used=None, model_resolved=None, upstream_provider=None, errors=[])

    # Un único reloj incluye la espera de concurrencia y todos los proveedores.
    deadline = time.monotonic() + float(deadline_s if deadline_s is not None else
                                       (10 if call_type == "prescreen" else 20))
    attempt_cap = {"prescreen": 6, "vision_eval": VISION_EVAL_ATTEMPT_TIMEOUT_S}.get(call_type, 12)
    attempt_limit = min(float(timeout or 15), attempt_cap)
    breaker = _ReadOnlyBreaker(_MODEL_BREAKER) if call_type == LOT_SHADOW_CALL_TYPE else _MODEL_BREAKER
    non_lite_output = (VISION_EVAL_THINKING_OUTPUT_TOKENS if call_type == "vision_eval"
                       else GEMINI_NON_LITE_MAX_OUTPUT_TOKENS)

    def remaining_timeout():
        remaining = deadline - time.monotonic()
        return min(attempt_limit, remaining) if remaining >= 3 else None

    close_conn_after = False
    active_conn = conn
    original_busy_timeout = None
    if active_conn is None:
        try:
            active_conn = get_db(timeout=max(0, min(30, deadline - time.monotonic())))
            close_conn_after = True
        except Exception:
            active_conn = None

    try:
        if active_conn is not None:
            original_busy_timeout = (30000 if close_conn_after else
                                     active_conn.execute("PRAGMA busy_timeout").fetchone()[0])
            _limit_ai_db_wait(active_conn, deadline)
        # 1. Caché local (Tier 2 - prompt exacto). 5A: clave v2 con la cadena de modelos y la huella completa de las
        # fotos; las filas antiguas solo se leen si las respondió un modelo de la cadena pedida.
        prompt_hash = prompt_cache_key(call_type, prompt, images_b64, candidate_models, openrouter_models,
                                       schema_defaults, max_tokens, temperature, cache_namespace, cache_context)
        lookups = [(prompt_hash, bool(cache_namespace) or strict_models)]
        if not cache_namespace and not strict_models:
            lookups.append((_legacy_prompt_cache_key(call_type, prompt, images_b64), True))

        if active_conn and cache_mode != "off":
            try:
                _limit_ai_db_wait(active_conn, deadline)
                c = active_conn.cursor()
                for key, must_match_model in lookups:
                    c.execute("SELECT result_json, model FROM ai_prompt_cache WHERE prompt_hash = ?", (key,))
                    cached_row = c.fetchone()
                    if not (cached_row and cached_row[0]):
                        continue
                    if must_match_model and cached_row[1] not in requested_chain:
                        continue  # una respuesta de otro modelo nunca cuenta como de este
                    cached_data = repair_and_parse_json(cached_row[0], schema_defaults=schema_defaults)
                    if cached_data is not None:
                        meta.update(cache="hit" if key == prompt_hash else "hit_legacy", model_used=cached_row[1])
                        return cached_data
            except Exception:
                pass

        # 2. Cortafuegos de Presupuesto Diario (Hard Limit)
        if enforce_budget:
            _limit_ai_db_wait(active_conn, deadline)
            _assert_ai_budget_available(active_conn, deadline=deadline)

        # 3. Control de Concurrencia y Abort Timeout (Punto 6)
        slot_acquired = _AI_GATEWAY_SEMAPHORE.acquire(
            timeout=max(0, min(attempt_limit, deadline - time.monotonic())))
        if not slot_acquired:
            print(f"[WARN AI_GATEWAY] Concurrencia máxima ({AI_MAX_CONCURRENCY}) ocupada. Timeout esperando slot en {call_type}.")
            return dict(schema_defaults) if schema_defaults else None

        try:
            # El gasto puede haber cambiado mientras este hilo esperaba el semáforo.
            _limit_ai_db_wait(active_conn, deadline)
            if enforce_budget:
                _assert_ai_budget_available(active_conn, deadline=deadline)
            # 4. Control de max_tokens duro
            max_tokens = int(max_tokens or 300)
            if max_tokens <= 0:
                max_tokens = 300
            if call_type == "prescreen":
                max_tokens = min(max_tokens, 200)
            elif call_type == "bot_description":
                # Anuncio completo en JSON (~400-700 tokens): con 500 el JSON llegaba truncado
                max_tokens = min(max_tokens, 1500)
            elif call_type == "vision_eval":
                max_tokens = min(max_tokens, VISION_EVAL_MAX_OUTPUT_TOKENS)
            elif call_type == LOT_SHADOW_CALL_TYPE:
                max_tokens = min(max_tokens, LOT_SHADOW_MAX_OUTPUT_TOKENS)
            else:
                max_tokens = min(max_tokens, 500)

            # 5. Modelos: la cadena ya está resuelta arriba (forma parte de la clave de la caché)
            parsed_result = None
            used_model = None
            used_provider = None
            last_resolved = [None]
            attempt_no = [0]
            n_images = len(images_b64 or [])

            current_reservation = [None]

            def _attempt_bound(model, provider):
                """Cota de consumo de un intento (prompt, fotos y salida máxima): lo que se reserva antes de la
                llamada y lo que se carga si el intento no devuelve uso."""
                out_cap = (max_tokens if (provider == "openrouter" or "lite" in model.lower())
                           else non_lite_output)
                return _acct.unknown_usage_bound(provider, model, len(prompt), n_images, out_cap)

            def _reserve(model, provider):
                """4A.1: reserva atómica antes de cada intento facturable (BudgetExceededError si no cabe)."""
                current_reservation[0] = None
                if not enforce_budget:
                    return
                rid = f"{request_id}:{attempt_no[0] + 1}"
                _reserve_ai_attempt(active_conn, deadline, rid, _attempt_bound(model, provider).usd,
                                    {"provider": provider, "model": model, "call_type": call_type,
                                     "platform": platform, "radar_id": radar_id, "item_key": item_key,
                                     "request_id": request_id, "attempt": attempt_no[0] + 1})
                current_reservation[0] = rid

            def _account(model, provider, outcome, http_status=None, started=None, **kw):
                """Anota un intento y liquida su reserva. Sin uso conocido: rechazo documentado sin consumo, o
                cota de consumo (5xx, otros 4xx, excepción y respuestas 200 sin uso ni coste del proveedor)."""
                attempt_no[0] += 1
                latency = int((time.monotonic() - started) * 1000) if started is not None else None
                if "price" not in kw and "usage" not in kw:
                    kind = _acct.COST_UNKNOWN if http_status is None else _acct.classify_http_failure(http_status)
                    if kind == _acct.COST_UNBILLED:
                        kw["price"] = _acct.unbilled_price(f"HTTP {http_status}")
                    else:
                        kw["price"] = _attempt_bound(model, provider)
                elif ("price" not in kw and kw.get("provider_cost") is None
                      and _acct.usage_missing(kw.get("usage"))):
                    kw["price"] = _attempt_bound(model, provider)
                usage = kw.get("usage")
                last_resolved[0] = kw.get("model_resolved")
                if outcome != "ok":
                    meta["errors"].append(f"{provider}:{model}:{outcome}")
                rid, current_reservation[0] = current_reservation[0], None
                log_ai_cost(active_conn, platform, radar_id, model, call_type,
                            usage.input_tokens if usage else 0, usage.output_tokens if usage else 0,
                            usage.reasoning_tokens if usage else 0, finish_reason=kw.pop("finish_reason", None),
                            tokens_img=usage.image_tokens if usage else 0,
                            tokens_text=usage.text_tokens if usage else 0, deadline=deadline, provider=provider,
                            item_key=item_key, request_id=request_id, attempt=attempt_no[0], outcome=outcome,
                            http_status=http_status, latency_ms=latency, reservation_id=rid, **kw)

            if strict_models:  # sin clave no hay sustituto: se anota y el intento no existe
                if candidate_models and not GEMINI_API_KEY:
                    meta["errors"].append("gemini:sin_clave")
                if openrouter_models and not OPENROUTER_API_KEY:
                    meta["errors"].append("openrouter:sin_clave")
            # 6. Intento con Google Gemini Direct API
            if GEMINI_API_KEY:
                parts = [{"text": prompt}]
                if images_b64:
                    for b64_img in images_b64:
                        parts.append({
                            "inlineData": {
                                "mimeType": "image/jpeg",
                                "data": b64_img
                            }
                        })

                for model in candidate_models:
                    if "3.8" in model and not strict_models:
                        continue  # producción no enruta a 3.8; las evaluaciones explícitas sí pueden pedirlo
                    if not breaker.allow(model):
                        if strict_models:
                            meta["errors"].append(f"gemini:{model}:breaker_open")
                        continue
                    # T1.6: en modelos no lite el límite incluye el thinking; 2048 para que quepan thinking + JSON
                    model_max_tokens = max_tokens if "lite" in model.lower() else non_lite_output
                    payload = {
                        "contents": [{"parts": parts}],
                        "generationConfig": {
                            "responseMimeType": "application/json",
                            "temperature": temperature,
                            "maxOutputTokens": model_max_tokens
                        }
                    }
                    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
                    gemini_headers = {"x-goog-api-key": GEMINI_API_KEY, "Content-Type": "application/json"}
                    attempt_timeout = remaining_timeout()
                    if attempt_timeout is None:
                        break
                    _reserve(model, "gemini")
                    started = time.monotonic()
                    accounted = False
                    try:
                        resp = _AI_HTTP_SESSION.post(url, json=payload, headers=gemini_headers, timeout=attempt_timeout)
                        if resp.status_code == 200:
                            resp_json = resp.json()
                            usage_meta = resp_json.get("usageMetadata", {})
                            usage = _acct.gemini_usage(usage_meta)
                            candidates = resp_json.get("candidates", [])
                            finish = (candidates[0].get("finishReason") if candidates else None)

                            if finish == "MAX_TOKENS":
                                # Respuesta truncada: no se parsea la parte parcial, se pasa al siguiente modelo
                                accounted = True
                                _account(model, "gemini", "max_tokens", 200, started, usage=usage,
                                         finish_reason=finish, model_resolved=resp_json.get("modelVersion"))
                                print(f"[AI_GATEWAY] MAX_TOKENS {model} out={usage.output_tokens} "
                                      f"thoughts={usage.reasoning_tokens}")
                                breaker.record_failure(model)
                                continue

                            if candidates:
                                for p in candidates[0].get("content", {}).get("parts", []):
                                    if "text" in p and not p.get("thought", False):
                                        raw_parsed = repair_and_parse_json(p["text"], schema_defaults=None)
                                        if raw_parsed is not None:
                                            parsed_result = repair_and_parse_json(p["text"], schema_defaults=schema_defaults)
                                            used_model, used_provider = model, "gemini"
                                            break
                            accounted = True
                            _account(model, "gemini", "ok" if parsed_result is not None else "unparsable", 200,
                                     started, usage=usage, finish_reason=finish,
                                     model_resolved=resp_json.get("modelVersion"))
                            if parsed_result is not None:
                                breaker.record_success(model)
                                break
                        elif resp.status_code == 404:
                            accounted = True
                            _account(model, "gemini", "http_404", 404, started)
                            continue
                        else:
                            accounted = True
                            _account(model, "gemini", f"http_{resp.status_code}", resp.status_code, started)
                            if resp.status_code == 429 or 500 <= resp.status_code < 600:
                                retry_after = resp.headers.get("Retry-After") if resp.status_code == 429 else None
                                breaker.record_failure(model, retry_after=retry_after)
                            print(f"[WARN AI_GATEWAY] HTTP {resp.status_code} en {model}: {_redact(resp.text[:120])}")
                    except Exception as e:
                        is_timeout = isinstance(e, (TimeoutError, std_requests.Timeout, requests.exceptions.Timeout))
                        if not accounted:
                            _account(model, "gemini", "timeout" if is_timeout else "exception", None, started)
                        if is_timeout:
                            breaker.record_failure(model)
                        print(f"[WARN AI_GATEWAY] Excepción Gemini ({model}): {_redact(e)}")
                        continue

            # 7. Intento con OpenRouter Fallback
            if parsed_result is None and OPENROUTER_API_KEY:
                for fallback_model in openrouter_models:
                    if not breaker.allow(fallback_model):
                        if strict_models:
                            meta["errors"].append(f"openrouter:{fallback_model}:breaker_open")
                        continue
                    user_content = [{"type": "text", "text": prompt}]
                    if images_b64:
                        for b64_img in images_b64:
                            user_content.append({
                                "type": "image_url",
                                "image_url": {"url": f"data:image/jpeg;base64,{b64_img}"}
                            })
                    payload = {
                        "model": fallback_model,
                        "messages": [{"role": "user", "content": user_content}],
                        "temperature": temperature,
                        "response_format": {"type": "json_object"},
                        "max_tokens": max_tokens
                    }
                    if openrouter_provider:
                        payload["provider"] = dict(openrouter_provider)
                    if openrouter_reasoning is not None:
                        payload["reasoning"] = dict(openrouter_reasoning)
                    headers = {
                        "Authorization": f"Bearer {OPENROUTER_API_KEY}",
                        "Content-Type": "application/json",
                        "HTTP-Referer": "https://homelab.local",
                        "X-Title": "Boti Sniper Gateway"
                    }
                    attempt_timeout = remaining_timeout()
                    if attempt_timeout is None:
                        break
                    _reserve(fallback_model, "openrouter")
                    started = time.monotonic()
                    accounted = False
                    try:
                        resp = _AI_HTTP_SESSION.post("https://openrouter.ai/api/v1/chat/completions", json=payload, headers=headers, timeout=attempt_timeout)
                        if resp.status_code == 200:
                            resp_json = resp.json()
                            if "error" in resp_json:
                                error = resp_json["error"]
                                message = error.get("message", "") if isinstance(error, dict) else str(error)
                                accounted = True
                                _account(fallback_model, "openrouter", "provider_error", 200, started,
                                         price=_acct.unbilled_price("error de OpenRouter en el cuerpo"))
                                print(f"[WARN AI_GATEWAY] OpenRouter error ({fallback_model}): {_redact(str(message)[:200])}")
                                breaker.record_failure(fallback_model, retry_after=resp.headers.get("Retry-After"))
                                continue
                            # Quién sirvió de verdad la petición dentro de OpenRouter (evaluaciones)
                            meta["upstream_provider"] = str(resp_json.get("provider") or "")[:60] or None
                            usage_raw = resp_json.get("usage", {})
                            usage = _acct.openrouter_usage(usage_raw)
                            or_kw = dict(usage=usage, provider_cost=_acct.openrouter_reported_cost(usage_raw),
                                         model_resolved=resp_json.get("model"))

                            finish = resp_json["choices"][0].get("finish_reason")
                            if finish in ("length", "MAX_TOKENS"):
                                accounted = True
                                _account(fallback_model, "openrouter", "max_tokens", 200, started,
                                         finish_reason=finish, **or_kw)
                                print(f"[AI_GATEWAY] MAX_TOKENS {fallback_model} out={usage.billed_output_tokens}")
                                breaker.record_failure(fallback_model)
                                continue
                            raw_text = resp_json["choices"][0]["message"].get("content", "")
                            raw_parsed = repair_and_parse_json(raw_text, schema_defaults=None)
                            accounted = True
                            _account(fallback_model, "openrouter", "ok" if raw_parsed is not None else "unparsable",
                                     200, started, finish_reason=finish, **or_kw)
                            if raw_parsed is not None:
                                parsed_result = repair_and_parse_json(raw_text, schema_defaults=schema_defaults)
                                used_model, used_provider = fallback_model, "openrouter"
                                breaker.record_success(fallback_model)
                                break
                        else:
                            accounted = True
                            _account(fallback_model, "openrouter", f"http_{resp.status_code}", resp.status_code, started)
                            if resp.status_code == 429 or 500 <= resp.status_code < 600:
                                retry_after = resp.headers.get("Retry-After") if resp.status_code == 429 else None
                                breaker.record_failure(fallback_model, retry_after=retry_after)
                            print(f"[WARN AI_GATEWAY] HTTP {resp.status_code} en {fallback_model}: {_redact(resp.text[:120])}")
                    except Exception as e:
                        is_timeout = isinstance(e, (TimeoutError, std_requests.Timeout, requests.exceptions.Timeout))
                        if not accounted:
                            _account(fallback_model, "openrouter", "timeout" if is_timeout else "exception", None, started)
                        if is_timeout:
                            breaker.record_failure(fallback_model)
                        print(f"[WARN AI_GATEWAY] Excepción OpenRouter ({fallback_model}): {_redact(e)}")
                        continue

            if used_model is not None:
                meta.update(model_used=used_model, provider_used=used_provider, model_resolved=last_resolved[0])
            # 8. Si obtuvimos resultado válido de una API real, guardar en ai_prompt_cache (clave v2)
            if parsed_result is not None and used_model is not None and active_conn and cache_mode != "off":
                try:
                    _limit_ai_db_wait(active_conn, deadline)
                    c = active_conn.cursor()
                    c.execute(
                        """INSERT OR REPLACE INTO ai_prompt_cache (prompt_hash, result_json, model, call_type, created_at)
                           VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)""",
                        (prompt_hash, json.dumps(parsed_result, ensure_ascii=False), used_model, call_type)
                    )
                    _limit_ai_db_wait(active_conn, deadline)
                    active_conn.commit()
                except Exception:
                    pass

            if parsed_result is None and schema_defaults is not None:
                return dict(schema_defaults)

            return parsed_result
        finally:
            _AI_GATEWAY_SEMAPHORE.release()
    finally:
        if active_conn is not None and original_busy_timeout is not None:
            active_conn.execute(f"PRAGMA busy_timeout={original_busy_timeout}")
        if close_conn_after and active_conn:
            try:
                active_conn.close()
            except Exception:
                pass


def check_ai_budget_status(conn, health_monitor=None):
    global _budget_notified_80, _budget_notified_100, _budget_notified_120, _last_budget_check_day
    cost_today = get_today_ai_cost(conn)
    cost_month = get_month_ai_cost(conn)
    day_ratio = cost_today / AI_DAILY_BUDGET_USD if AI_DAILY_BUDGET_USD > 0 else math.inf
    month_ratio = cost_month / AI_MONTHLY_BUDGET_USD if AI_MONTHLY_BUDGET_USD > 0 else math.inf
    if month_ratio >= day_ratio:
        ratio, cost, limit, period = month_ratio, cost_month, AI_MONTHLY_BUDGET_USD, "mes"
        today_str = "mes:" + _ai_budget_now().strftime("%Y-%m")
    else:
        ratio, cost, limit, period = day_ratio, cost_today, AI_DAILY_BUDGET_USD, "día"
        today_str = "día:" + _ai_budget_now().strftime("%Y-%m-%d")
    if _last_budget_check_day != today_str:
        _last_budget_check_day = today_str
        _budget_notified_80 = False
        _budget_notified_100 = False
        _budget_notified_120 = False

    if ratio >= 1.0:
        if not _budget_notified_100:
            _budget_notified_100 = True
            msg = f"🚨 **CORTAFUEGOS IA ACTIVO (100% Presupuesto)**: Gastado este {period} {cost:.4f}$ / {limit:.4f}$. IA pausada preventivamente."
            print(f"[BUDGET ALERTA] {msg}")
            if health_monitor and hasattr(health_monitor, "send_health_embed"):
                health_monitor.send_health_embed("🚨 Cortafuegos Presupuesto IA", msg, 0xE74C3C)
        return "PAUSED", ratio
    elif ratio >= 0.80:
        if not _budget_notified_80:
            _budget_notified_80 = True
            msg = f"🟡 **PRESUPUESTO IA AL 80%**: Gastado este {period} {cost:.4f}$ / {limit:.4f}$."
            print(f"[BUDGET AVISO] {msg}")
            if health_monitor and hasattr(health_monitor, "send_health_embed"):
                health_monitor.send_health_embed("🟡 Aviso de Presupuesto IA", msg, 0xF1C40F)
        return "NORMAL", ratio
    return "NORMAL", ratio


def is_ai_budget_paused(conn):
    """True mientras el cortafuegos mensual o diario está activo. Los escáneres lo usan
    para aplazar anuncios en vez de rechazarlos (A-001)."""
    try:
        status, _ = check_ai_budget_status(conn)
        return status == "PAUSED"
    except Exception:
        return False


def _budget_pause_verdict(title):
    """Veredicto temporal de pausa por presupuesto. Lleva _api_error para que nadie lo
    cachee, lo guarde como embedding ni marque el anuncio como visto (A-001)."""
    return {
        "_api_error": True,
        "_budget_paused": True,
        "is_valid_deal": False,
        "is_pro_seller": False,
        "has_defect_or_missing_parts": False,
        "visual_confidence": "baja",
        "identified_model": title,
        "cex_search_query": title,
        "bundled_games_queries": [],
        "visual_notes": "⚠️ Presupuesto IA mensual o diario alcanzado. Pausado preventivamente.",
        "reject_reason": "Presupuesto IA alcanzado (pausa preventiva)",
        "estimated_resale_price": 0,
        "value_add_tip": "Presupuesto IA en pausa",
        "fast_buy_message": ""
    }


# ==================== GENERACIÓN DE CLAVE DE CACHÉ ROBUSTA ====================

# A12-02: «no», «sin», «ni» y «con» ya no están: deciden si el producto está completo o existe
# («No incluye consola» frente a «Incluye consola», «sin caja» frente a «con caja»).
STOP_WORDS_CACHE = {
    "de", "la", "el", "en", "y", "a", "los", "se", "del", "las", "un", "por", "una",
    "su", "para", "es", "al", "lo", "como", "mas", "más", "pero", "sus", "le", "ya", "o", "fue",
    "este", "ha", "si", "porque", "esta", "son", "entre", "cuando", "muy", "sobre",
    "ser", "tiene", "tambien", "también", "me", "hasta", "hay", "donde", "quien", "desde", "todo",
    "nos", "durante", "todos", "uno", "les", "contra", "otros", "ese", "eso", "ante", "ellos",
    "e", "esto", "mi", "antes", "algunos", "que", "qué"
}

def normalize_text_for_cache(text):
    if not text:
        return ""
    t = html.unescape(text).lower()
    t = re.sub(r"https?://\S+", "", t)
    t = re.sub(r"[^\w\s]", " ", t)
    tokens = [w for w in t.split() if len(w) > 1 and w not in STOP_WORDS_CACHE]
    return " ".join(tokens)


def build_robust_cache_key(radar_id, title, desc, price, img_sig=None, prefix="v44"):
    price_bucket = int(round(float(price or 0) / 5.0) * 5)
    # A12-02: la clave cubre al menos lo que ven los prompts (título 90 y descripción 250 caracteres en la Puerta 1)
    norm_title = normalize_text_for_cache(title)[:120]
    norm_desc = normalize_text_for_cache(desc)[:400]
    sig = img_sig or "nosig"
    seed = f"{prefix}_{radar_id}_{norm_title}_{price_bucket}_{norm_desc}_{sig}"
    return hashlib.sha256(seed.encode("utf-8", errors="ignore")).hexdigest()


# 4B: qué hace válida una respuesta de IA guardada, separado del anuncio (la clave) y de la economía del radar.
# Identificación (A): versión del prompt, modelos configurados y lo que el radar le dice a la IA (nombre, tipo, guía,
# tokens). Los topes, costes y reglas económicas (B) se aplican después y NO entran: cambiar un tope no tira la caché.
_AI_IDENTITY_FIELDS = ("name", "product_kind", "ai_valuation_guide", "must_contain_any", "exclude_words")


def ai_cache_version(kind, target, models=(), extra=""):
    """Huella corta guardada con cada entrada nueva de ai_prescreen_cache / ai_eval_cache. Una entrada con otra huella
    no se reutiliza; las anteriores a 4B (NULL) siguen sirviendo hasta caducar a los 7 días: sin invalidación masiva."""
    t = target if isinstance(target, dict) else {}
    blob = json.dumps([PRESCREEN_PROMPT_VERSION if kind == "prescreen" else VISION_PROMPT_VERSION,
                       [str(m) for m in models], {k: t.get(k) for k in _AI_IDENTITY_FIELDS}, str(extra)],
                      sort_keys=True, ensure_ascii=False, default=str)
    return kind[:3] + ":" + hashlib.sha1(blob.encode("utf-8")).hexdigest()[:12]


def identification_key(title, desc, img_sig, kind=""):
    """Huella del anuncio SIN radar ni precio (título y descripción normalizados + fotos enviadas) dentro de un tipo
    de radar (consola, juego, componente, otro): mide cuántas visiones repiten la misma evidencia tras una rebaja o
    en otro radar COMPATIBLE (mismo tipo: un radar de juegos nunca cuenta para uno de consolas). 4B, en sombra."""
    seed = (f"ident1_{kind}_{normalize_text_for_cache(title)[:120]}_{normalize_text_for_cache(desc)[:400]}_"
            f"{img_sig or 'nosig'}")
    return hashlib.sha256(seed.encode("utf-8", errors="ignore")).hexdigest()


def _vision_reuse_shadow(conn, ident_key, radar_id, cache_version):
    """4B, en sombra: ¿había ya una visión de la MISMA evidencia (título, descripción y fotos) cuya clave solo difiere
    por el precio o por la referencia CeX («price_change»), o una de otro radar («cross_radar:<id>»)? No reutiliza nada:
    solo mide si compensaría separar identificación y decisión. None si no hay o no se puede saber."""
    if not conn or not ident_key:
        return None
    try:
        rows = conn.execute("SELECT radar_id, cache_version FROM ai_eval_cache WHERE ident_key = ? "
                            "AND evaluated_at >= datetime('now', '-7 days') LIMIT 10", (ident_key,)).fetchall()
    except sqlite3.Error:
        return None
    if any(r[0] == radar_id and r[1] == cache_version for r in rows):
        return "price_change"
    other = sorted({r[0] for r in rows if r[0] and r[0] != radar_id})
    return ("cross_radar:" + other[0]) if other else None


def _cache_row(conn, sql_new, sql_old, params):
    """Lee con las columnas de 4B; si la BD aún no las tiene (contenedor sin init_db), cae a la consulta antigua."""
    c = conn.cursor()
    try:
        c.execute(sql_new, params)
        return c.fetchone(), True
    except sqlite3.OperationalError:
        c.execute(sql_old, params)
        row = c.fetchone()
        return ((tuple(row) + (None,)) if row else None), False



def check_item_seen_or_dropped(conn, platform, item_id, current_price, min_drop_pct=15, min_drop_eur=10, is_reserved_now=False):
    plat = platform.upper()
    sid = str(item_id)
    c = conn.cursor()
    try:
        c.execute("SELECT price, state FROM market_seen_items WHERE platform = ? AND item_id = ?", (plat, sid))
        row = c.fetchone()
    except sqlite3.OperationalError:
        c.execute("SELECT price, 'seen' FROM market_seen_items WHERE platform = ? AND item_id = ?", (plat, sid))
        row = c.fetchone()

    if row is None:
        return False, None

    row_state = str(row[1] or "seen").strip().lower()
    if row_state == "reserved" and is_reserved_now:
        # Mientras siga reservado se omite
        return True, None

    old_price = float(row[0] or 0)
    cur_price = float(current_price or 0)
    price_drop_info = None
    if old_price > 0 and cur_price > 0 and cur_price < old_price:
        diff = old_price - cur_price
        pct = (diff / old_price) * 100.0
        if diff >= min_drop_eur and pct >= min_drop_pct:
            price_drop_info = {
                "old_price": old_price,
                "new_price": cur_price,
                "drop_eur": diff,
                "drop_pct": round(pct)
            }

    if row_state == "reserved":
        # Al caer la reserva re-entra en el embudo conservando price_drop_info si además bajó
        return False, price_drop_info

    if price_drop_info is not None:
        return False, price_drop_info

    return True, None


# ==================== DEDUPLICACIÓN SEMÁNTICA (EMBEDDINGS) ====================

def pack_embedding(vec):
    """Empaqueta una lista/tupla de floats en BLOB binario (float32)."""
    if not vec:
        return b""
    return struct.pack(f"{len(vec)}f", *vec)


def unpack_embedding(blob):
    """Desempaqueta un BLOB binario en tupla de floats."""
    if not blob or len(blob) % 4 != 0:
        return ()
    return struct.unpack(f"{len(blob) // 4}f", blob)


def cosine_similarity(v1, v2):
    """
    Calcula similitud coseno entre dos vectores en Python puro (sin dependencias externas ni numpy).
    Devuelve float entre -1.0 y 1.0 (0.0 si dimensiones difieren o norma es 0).
    """
    if not v1 or not v2 or len(v1) != len(v2):
        return 0.0
    dot = 0.0
    norm1 = 0.0
    norm2 = 0.0
    for a, b in zip(v1, v2):
        dot += a * b
        norm1 += a * a
        norm2 += b * b
    if norm1 <= 0.0 or norm2 <= 0.0:
        return 0.0
    return dot / (math.sqrt(norm1) * math.sqrt(norm2))


_EMBED_STOPWORDS = {
    "de", "la", "el", "en", "y", "a", "los", "las", "con", "por", "para", "un", "una",
    "unos", "unas", "del", "al", "su", "sus", "se", "es", "di", "da", "in", "il", "lo",
    "per", "the", "and", "or", "in", "with", "of", "to", "for", "on", "at", "by", "is"
}

_EMBED_KEY_TOKENS = {
    "switch", "oled", "lite", "playstation", "ps5", "ps4", "ps3", "xbox", "series",
    "nintendo", "ds", "gba", "gameboy", "vita", "deck", "steam", "iphone", "ipad",
    "macbook", "air", "pro", "mini", "pokemon", "pokémon", "zelda", "mario", "dualsense",
    "dualshock", "joycon", "disco", "digital", "slim", "rtx", "gtx", "gpu", "ssd", "nvme"
}


# A12-04: versión de los vectores locales. Con crc32 & 1 por dimensión, dos palabras de igual longitud que difieren
# en un bit (m4/m5) daban el mismo signo en las 64 dimensiones (el CRC es lineal). Ahora cada palabra aporta los 64
# bits de un blake2b. Los vectores antiguos se guardaron con el modelo «models/gemini-embedding-2» y no se comparan.
EMBEDDING_VERSION = "local-blake2b-v2"


def _embedding_token_bits(token, person):
    """64 bits deterministas e independientes por token (un solo hash en vez de 64 crc32)."""
    return int.from_bytes(hashlib.blake2b(token.encode("utf-8"), digest_size=8, person=person).digest(), "little")


def generate_text_embedding(text, *args, **kwargs):
    """
    Generador determinista local de embeddings semánticos (TASK-02).
    0 llamadas HTTP, 0€ coste, <0.2ms de latencia.
    Devuelve: list[float] de exactamente 64 dimensiones L2-normalizadas.
    """
    if not text or len(str(text).strip()) < 2:
        return None

    clean_text = html.unescape(str(text)).lower()
    words = re.findall(r"[a-z0-9áéíóúüñ]+", clean_text)
    if not words:
        return None

    vec = [0.0] * 64

    for w in words:
        if w in _EMBED_STOPWORDS:
            continue
        is_key = (w in _EMBED_KEY_TOKENS) or any(c.isdigit() for c in w)
        weight = 2.5 if is_key else 1.0

        bits = _embedding_token_bits(w, b"emb-word-v2")
        for dim in range(64):
            vec[dim] += weight if (bits >> dim) & 1 else -weight

        if len(w) >= 4:
            for i in range(len(w) - 2):
                bits_t = _embedding_token_bits(w[i:i+3], b"emb-tri-v2")
                for dim in range(64):
                    vec[dim] += (0.5 * weight) if (bits_t >> dim) & 1 else -(0.5 * weight)

    norm = math.sqrt(sum(x * x for x in vec))
    if norm <= 0.0:
        return [0.0] * 64
    return [round(x / norm, 6) for x in vec]


def save_item_embedding(conn, item_key, radar_id, vector_or_text=None, model="models/gemini-embedding-2", verdict_json="", title="", price=0.0, seller_id="", precomputed_vec=None, **kwargs):
    """
    Guarda o actualiza un embedding en la tabla item_embeddings.
    Acepta 'vector_or_text' como bytes (BLOB), lista/tupla de floats, o string de texto.
    Si se proporciona 'precomputed_vec', se utiliza directamente ahorrando llamadas extra a la API de embeddings.
    """
    if not conn or not item_key:
        return False
    try:
        blob = None
        vec = precomputed_vec

        if vec is not None:
            if isinstance(vec, (bytes, bytearray)):
                blob = vec
            elif isinstance(vec, (list, tuple)):
                blob = pack_embedding(vec)
        elif isinstance(vector_or_text, (bytes, bytearray)):
            blob = vector_or_text
        elif isinstance(vector_or_text, (list, tuple)):
            blob = pack_embedding(vector_or_text)
        elif isinstance(vector_or_text, (int, float)):
            # Soporte de llamada alternativa: save_item_embedding(conn, item_id, radar_id, price, text, verdict_dict, seller_id="", precomputed_vec=None)
            price = float(vector_or_text)
            text_val = model if isinstance(model, str) else ""
            if isinstance(verdict_json, dict):
                verdict_json = json.dumps(verdict_json, ensure_ascii=False)
            if precomputed_vec:
                blob = pack_embedding(precomputed_vec) if isinstance(precomputed_vec, (list, tuple)) else precomputed_vec
            elif text_val:
                gen_vec = generate_text_embedding(text_val, model="models/gemini-embedding-2", radar_id=radar_id, conn=conn)
                if gen_vec:
                    blob = pack_embedding(gen_vec)
        elif isinstance(vector_or_text, str) and vector_or_text.strip():
            gen_vec = generate_text_embedding(vector_or_text, model=model, radar_id=radar_id, conn=conn)
            if gen_vec:
                blob = pack_embedding(gen_vec)

        if not blob:
            return False

        if isinstance(verdict_json, dict):
            verdict_json = json.dumps(verdict_json, ensure_ascii=False)

        c = conn.cursor()
        # Misma marca de tiempo (UTC, formato de CURRENT_TIMESTAMP) en item_embeddings y vision_verdicts:
        # el barrido del mantenimiento reconoce así el veredicto ya conservado (F0.2).
        created_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        c.execute(
            """INSERT OR REPLACE INTO item_embeddings
               (item_key, radar_id, embedding, model, verdict_json, title, price, seller_id, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                str(item_key),
                str(radar_id or ""),
                blob,
                EMBEDDING_VERSION,  # A12-04: todos los vectores son locales; el modelo indica la versión del hash
                str(verdict_json or ""),
                str(title or "")[:200],
                float(price or 0.0),
                str(seller_id or ""),
                created_at,
            )
        )
        try:
            record_vision_verdict(c, item_key, radar_id, verdict_json, title, price, created_at)
        except Exception as e:  # el histórico nunca debe impedir guardar el embedding
            print(f"[WARN] vision_verdicts ({item_key}): {e}")
        conn.commit()
        return True
    except Exception as e:
        print(f"[WARN] Error guardando embedding en BD ({item_key}): {e}")
        return False


def find_semantic_duplicate(conn, text, radar_id="", threshold=0.92, hours=720, model="models/gemini-embedding-2", vector=None, price=None, exclude_item_key=None):
    """
    Busca si existe un anuncio previo semánticamente duplicado (similitud coseno >= threshold).
    Compara contra los embeddings del mismo radar (o todos si radar_id está vacío) en las últimas 'hours' horas (por defecto 30 días).
    exclude_item_key ("PLATAFORMA:id") excluye el propio anuncio: tras una rebaja no debe
    heredar su veredicto anterior (A-002).
    Devuelve tupla (dup_match_dict_or_None, vector_utilizado).
    dup_match_dict contiene: {item_key, radar_id, score, similarity, verdict_json, title, price, seller_id, created_at}
    """
    if not conn:
        return None, vector

    target_vec = vector
    if target_vec is None and text:
        target_vec = generate_text_embedding(text, model=model, radar_id=radar_id, conn=conn)

    if not target_vec:
        return None, None

    try:
        c = conn.cursor()
        query = ("SELECT item_key, radar_id, embedding, verdict_json, title, price, seller_id, created_at FROM item_embeddings "
                 "WHERE created_at >= datetime('now', ?) AND model = ?")  # A12-04: solo vectores de la misma versión
        params = [f"-{int(hours)} hours", EMBEDDING_VERSION]
        if radar_id:
            query += " AND radar_id = ?"
            params.append(str(radar_id))

        if exclude_item_key:
            query += " AND UPPER(item_key) != UPPER(?)"
            params.append(str(exclude_item_key))

        # Ignora veredictos temporales de pausa por presupuesto guardados antes de A-001
        query += " AND COALESCE(verdict_json, '') NOT LIKE '%Presupuesto IA diario alcanzado%'"
        # Ignora rechazos antiguos anclados a la mediana de compra de price_history (A-003)
        query += " AND NOT (COALESCE(verdict_json, '') LIKE '%\"is_valid_deal\": false%' AND LOWER(COALESCE(verdict_json, '')) LIKE '%mediana%')"

        if price is not None and float(price) > 0:
            p_val = float(price)
            min_p = round(p_val * 0.65, 2)
            max_p = round(p_val * 1.35, 2)
            query += " AND price BETWEEN ? AND ?"
            params.extend([min_p, max_p])

        query += " ORDER BY created_at DESC LIMIT 300"

        c.execute(query, tuple(params))
        rows = c.fetchall()

        best_score = 0.0
        best_match = None

        for r_key, r_radar, r_blob, r_verdict, r_title, r_price, r_seller, r_time in rows:
            if not r_blob:
                continue
            r_vec = unpack_embedding(r_blob)
            if not r_vec or len(r_vec) != len(target_vec):
                continue
            sim = cosine_similarity(target_vec, r_vec)
            if sim > best_score:
                best_score = sim
                best_match = {
                    "item_key": r_key,
                    "radar_id": r_radar,
                    "score": round(sim, 4),
                    "similarity": round(sim, 4),
                    "verdict_json": r_verdict or "",
                    "title": r_title or "",
                    "price": float(r_price or 0.0),
                    "seller_id": str(r_seller or ""),
                    "created_at": str(r_time)
                }

        if best_match and best_score >= threshold:
            return best_match, target_vec

    except Exception as e:
        print(f"[WARN] Error buscando duplicado semántico: {e}")

    return None, target_vec


SEMANTIC_REJECT_PRICE_RE = re.compile(r"(precio|margen|caro|barato|irreal|estafa|anzuelo)", re.IGNORECASE)


def _parse_item_key(item_key: str) -> tuple:
    raw = str(item_key or "").strip()
    if ":" in raw:
        plat, sid = raw.split(":", 1)
        return plat.strip().upper(), sid.strip()
    return "", raw


def get_item_seen_image_hashes(conn, item_key: str) -> set:
    """Devuelve el conjunto de dHash registrados en seen_image_hashes para un item_key."""
    if not conn or not item_key:
        return set()
    plat, sid = _parse_item_key(item_key)
    if not sid:
        return set()
    try:
        c = conn.cursor()
        if plat:
            c.execute(
                "SELECT hash FROM seen_image_hashes WHERE item_id = ? AND UPPER(platform) = ?",
                (sid, plat),
            )
        else:
            c.execute("SELECT hash FROM seen_image_hashes WHERE item_id = ?", (sid,))
        return {str(r[0]).strip() for r in c.fetchall() if r and r[0]}
    except Exception:
        return set()


def should_inherit_semantic_rejection(
    conn,
    sem_dup: dict,
    cached_verdict: dict,
    current_seller_id: str = "",
    current_image_hashes=None,
    image_hash_provider=None,
    current_item_key: str = "",
) -> tuple:
    """
    Decide si un rechazo previo (sim >= 0.96) puede heredarse.
    Solo hereda si el motivo NO depende del precio y además:
      - coincide el seller_id (no vacío), o
      - alguna foto actual coincide exactamente (dHash) con seen_image_hashes del anuncio previo.
    """
    if not isinstance(sem_dup, dict) or not isinstance(cached_verdict, dict):
        return False, "invalid_match"

    sim_score = float(sem_dup.get("similarity", sem_dup.get("score", 0.0)))
    if sim_score < 0.96:
        return False, "sim_below_096"

    rej_reason = str(cached_verdict.get("reject_reason") or "").strip()
    if rej_reason and SEMANTIC_REJECT_PRICE_RE.search(rej_reason):
        return False, "price_dependent_reason"

    cur_seller = str(current_seller_id or "").strip()
    prev_seller = str(sem_dup.get("seller_id") or "").strip()
    if cur_seller and prev_seller and cur_seller == prev_seller:
        return True, "same_seller"

    prev_hashes = get_item_seen_image_hashes(conn, sem_dup.get("item_key", ""))
    if prev_hashes:
        cur_hashes = current_image_hashes
        if cur_hashes is None and current_item_key:
            existing = get_item_seen_image_hashes(conn, current_item_key)
            if existing:
                cur_hashes = existing
        if (cur_hashes is None or len(cur_hashes) == 0) and callable(image_hash_provider):
            cur_hashes = image_hash_provider()
        cur_set = {str(h).strip() for h in (cur_hashes or []) if h}
        if prev_hashes & cur_set:
            return True, "same_image_hash"

    return False, "different_seller_and_photo"


_IMG_PREFETCH_POOL = ThreadPoolExecutor(max_workers=3, thread_name_prefix="img-prefetch")


def make_image_hash_prefetcher(img_urls, rotator=None, force_safari=False, timings=None, eager=False, http_client=None):
    """Descarga 1 foto para comprobar dHash en dedup y reutilizarla en Puerta 2.

    Por defecto la descarga es bajo demanda (primera llamada al proveedor). Con `eager=True` arranca
    ya en un hilo aparte, para solaparla con la Puerta 1 de texto; el proveedor recoge el resultado.
    La descarga y el dHash se hacen una sola vez en ambos modos.
    """
    state = {"photos": None, "dhash": None}
    pending = {"future": None}

    def _download():
        if http_client is not None:
            return download_item_images(img_urls, max_images=1, http_client=http_client)
        return download_item_images(img_urls, rotator=rotator, max_images=1, force_safari=force_safari)

    if eager and img_urls:
        try:
            pending["future"] = _IMG_PREFETCH_POOL.submit(_download)
        except Exception:
            pending["future"] = None

    def _provide():
        if state["dhash"] is not None:
            return [state["dhash"]] if state["dhash"] else []
        if img_urls:
            fut = pending["future"]
            if fut is not None:
                try:
                    photos = fut.result(timeout=12.0)
                except Exception:
                    photos = []
            else:
                if isinstance(timings, dict):
                    timings["image"] = time.perf_counter()
                photos = _download()
            state["photos"] = photos
            if photos and photos[0]:
                state["dhash"] = calculate_dhash(photos[0]) or ""
                return [state["dhash"]] if state["dhash"] else []
        state["dhash"] = ""
        return []

    return _provide, state


def evaluate_semantic_duplicate(
    conn,
    platform: str,
    item_id,
    title: str,
    desc: str,
    price: float,
    radar_id: str = "",
    current_seller_id: str = "",
    filter_pro_seller: bool = False,
    current_image_hashes=None,
    image_hash_provider=None,
    vector=None,
) -> tuple:
    """
    Evalúa la deduplicación semántica completa para un candidato.
    Devuelve (action, ai_data, reject_reason, item_vec, sem_dup):
      - 'reject': rechazo previo heredado (mismo vendedor no vacío o misma foto dHash, nunca motivo de precio).
      - 'reuse': kit aprobado reutilizado (mismo vendedor no vacío y price <= cached_price).
      - 'vision': requiere inspección visual (ai_data=None).
    """
    plat = str(platform or "").upper()
    item_key = f"{plat}:{item_id}"
    text_for_embed = f"{title}\n{desc}".strip()
    sem_dup, item_vec = find_semantic_duplicate(
        conn, text_for_embed, radar_id=radar_id, threshold=0.92, hours=720,
        vector=vector, price=price, exclude_item_key=item_key
    )
    if not sem_dup or not sem_dup.get("verdict_json"):
        return "vision", None, "", item_vec, sem_dup

    try:
        cached_verdict = json.loads(sem_dup["verdict_json"])
        if not isinstance(cached_verdict, dict):
            return "vision", None, "", item_vec, sem_dup
    except Exception as e:
        print(f"[WARN] Error parseando veredicto de dedup: {e}")
        return "vision", None, "", item_vec, sem_dup

    sim_score = float(sem_dup.get("similarity", sem_dup.get("score", 0.0)))
    cached_seller_id = str(sem_dup.get("seller_id") or "").strip()
    cur_seller = str(current_seller_id or "").strip()
    cached_price = float(sem_dup.get("price", 999999.0))
    is_pro = bool(cached_verdict.get("is_pro_seller", False)) if filter_pro_seller else False
    is_cached_reject = (
        (not cached_verdict.get("is_valid_deal", False))
        or is_pro
        or bool(cached_verdict.get("has_defect_or_missing_parts", False))
    )

    if is_cached_reject:
        inherit, why = should_inherit_semantic_rejection(
            conn,
            sem_dup,
            cached_verdict,
            current_seller_id=cur_seller,
            current_image_hashes=current_image_hashes,
            image_hash_provider=image_hash_provider,
            current_item_key=item_key,
        )
        rej = cached_verdict.get("reject_reason") or "Descartado previamente por IA"
        if inherit:
            print(
                f"[{plat} DEDUP SEMÁNTICA RECHAZO] '{title}' duplicado de '{sem_dup['title']}' "
                f"(sim={sim_score:.2f} >= 0.96, vendedor={cur_seller or 'N/A'} vs previo={cached_seller_id or 'N/A'}, {why}) -> {rej}"
            )
            return "reject", None, rej, item_vec, sem_dup
        print(
            f"[{plat} DEDUP SEMÁNTICA] Match rechazado previo no heredado "
            f"(sim={sim_score:.2f}, vendedor={cur_seller or 'N/A'} vs previo={cached_seller_id or 'N/A'}, motivo={why}) -> Inspección visual obligatoria"
        )
        return "vision", None, "", item_vec, sem_dup

    if cur_seller and cur_seller == cached_seller_id and float(price) <= cached_price:
        print(
            f"[{plat} DEDUP SEMÁNTICA REUTILIZADO] '{title}' duplicado aprobado de '{sem_dup['title']}' "
            f"(mismo vendedor {cur_seller}, {float(price):.0f}€ <= {cached_price:.0f}€, sim={sim_score:.2f}) -> Reutilizando kit sin visión"
        )
        return "reuse", copy.deepcopy(cached_verdict), "", item_vec, sem_dup

    print(
        f"[{plat} DEDUP SEMÁNTICA] Match aprobado pero vendedor ({cur_seller or 'N/A'} vs {cached_seller_id or 'N/A'}) "
        f"o precio ({float(price):.0f}€ vs {cached_price:.0f}€) no apto para bypass -> Forzando visión"
    )
    return "vision", None, "", item_vec, sem_dup


def listing_seller_id(item):
    """Id del vendedor que trae el anuncio al capturarlo (Wallapop `seller.id`/`user_id`, Vinted `seller.id`), o ''."""
    if not isinstance(item, dict):
        return ""
    seller = item.get("seller") if isinstance(item.get("seller"), dict) else {}
    return str(seller.get("id") or item.get("user_id") or "").strip()


def is_duplicate_recent_deal(conn, platform, title, price, hours=48, radar_id="", semantic_check=False, vector=None,
                             item_id=None, seller_id=None):
    """¿Ya se alertó este anuncio (o el mismo vendedor lo ha republicado) en las últimas `hours` horas?

    A12-05: un título igual y un precio a ±10 € no bastan; en un mercado hay muchos anuncios así de vendedores
    distintos. Es duplicado si coincide el id del anuncio o si el MISMO vendedor repite título y precio.
    Sin vendedor conocido, solo vale el id. La deduplicación por id ya la hace market_seen_items."""
    if not conn or not title:
        return False
    norm_t = re.sub(r"[^a-z0-9]", "", html.unescape(title).lower())
    if len(norm_t) < 4:
        return False
    item_id = str(item_id or "").strip()
    seller_id = str(seller_id or "").strip()
    try:
        c = conn.cursor()
        c.execute(
            "SELECT title, price, item_id, json_extract(alert_context_json, '$.seller_id') FROM deals "
            "WHERE platform = ? AND created_at >= datetime('now', ?)",
            (platform.upper(), f"-{int(hours)} hours")
        )
        recent_deals = c.fetchall()
        same_seller = []
        for r_title, r_price, r_item, r_seller in recent_deals:
            if item_id and str(r_item or "").strip() == item_id:
                return True
            if seller_id and str(r_seller or "").strip() == seller_id:
                same_seller.append((r_title, r_price))
        for r_title, r_price in same_seller:
            r_norm = re.sub(r"[^a-z0-9]", "", html.unescape(r_title or "").lower())
            if r_norm == norm_t and abs(float(r_price or 0) - float(price or 0)) <= 10.0:
                return True

        if semantic_check and same_seller:
            price_matches = [r for r in same_seller if abs(float(r[1] or 0) - float(price or 0)) <= 10.0]
            if price_matches:
                dup_match, _ = find_semantic_duplicate(
                    conn, title, radar_id=radar_id, threshold=0.92, hours=hours, vector=vector
                )
                if dup_match:
                    return True
    except Exception:
        pass
    return False


def mark_item_seen(conn, platform, item_id, title, price, state="seen"):
    plat = platform.upper()
    sid = str(item_id)
    p = float(price or 0)
    st = str(state or "seen").strip().lower() or "seen"
    c = conn.cursor()
    try:
        # UPSERT: conserva las columnas de 4A.1 (first_seen_at, huella, veredicto) de la fila existente
        c.execute(
            "INSERT INTO market_seen_items (platform, item_id, title, price, state, seen_at) VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP) "
            "ON CONFLICT(platform, item_id) DO UPDATE SET title = excluded.title, price = excluded.price, "
            "state = excluded.state, seen_at = excluded.seen_at",
            (plat, sid, title, p, st)
        )
    except sqlite3.OperationalError:
        c.execute(
            "INSERT OR REPLACE INTO market_seen_items (platform, item_id, title, price, seen_at) VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)",
            (plat, sid, title, p)
        )
    conn.commit()


def count_platform_seen(conn, platform):
    c = conn.cursor()
    c.execute("SELECT COUNT(*) FROM market_seen_items WHERE platform = ?", (platform.upper(),))
    return c.fetchone()[0]


def purge_old_kits(max_days=30):
    now = time.time()
    cutoff = now - (max_days * 86400)
    if not os.path.exists(KITS_DIR):
        return
    for folder in os.listdir(KITS_DIR):
        fpath = os.path.join(KITS_DIR, folder)
        if os.path.isdir(fpath):
            try:
                if os.path.getmtime(fpath) < cutoff:
                    shutil.rmtree(fpath)
            except Exception:
                pass


_config_lock = threading.Lock()

def load_raw_config(config_path=CONFIG_PATH):
    """Carga config.json crudo sin expandir ofertas, con reintentos breves (20ms-50ms) en caso de concurrencia."""
    cfg = None
    last_err = None
    for attempt in range(8):
        try:
            with _config_lock:
                with open(config_path, "r", encoding="utf-8") as f:
                    content = f.read()
            if content.strip():
                cfg = json.loads(content)
                break
            else:
                last_err = json.JSONDecodeError("Config file temporarily empty", "", 0)
        except (json.JSONDecodeError, OSError) as e:
            last_err = e
        time.sleep(0.025)
    if cfg is None:
        raise last_err if last_err else json.JSONDecodeError("Config file empty or invalid", "", 0)
    return cfg


def save_config(cfg, config_path=CONFIG_PATH):
    """Guarda config.json de manera atómica usando un archivo temporal y os.replace (con fallback para bind mounts en Docker)."""
    clean_cfg = dict(cfg)
    clean_targets = []
    for t in cfg.get("targets", []):
        tc = dict(t)
        if "direct_buy_max_price" in tc:
            tc["max_price"] = int(tc.pop("direct_buy_max_price"))
        clean_targets.append(tc)
    clean_cfg["targets"] = clean_targets

    data_str = json.dumps(clean_cfg, ensure_ascii=False, indent=2)

    with _config_lock:
        tmp_path = f"{config_path}.tmp.{os.getpid()}.{threading.get_ident()}"
        with open(tmp_path, "w", encoding="utf-8") as f:
            f.write(data_str)
        try:
            os.replace(tmp_path, config_path)
        except OSError:
            # Fallback para cuando config_path es un bind mount directo en Docker (Errno 16 EBUSY)
            with open(config_path, "r+", encoding="utf-8") as f:
                f.seek(0)
                f.write(data_str)
                f.truncate()
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except OSError:
                pass
        _archive_config_version(data_str)


# S0.1: cada guardado de la configuración en vivo (bot /radares) deja una versión con fecha y hash.
# Vacío = desactivado (desarrollo y tests). En producción, compose fija CONFIG_HISTORY_DIR=/app/data/config_history.
CONFIG_HISTORY_DIR = os.getenv("CONFIG_HISTORY_DIR", "").strip()
CONFIG_HISTORY_KEEP = 300


def _archive_config_version(data_str):
    """Guarda data_str como config_<UTC>_<sha256[:12]>.json y poda las más antiguas. Nunca impide el guardado."""
    hist = CONFIG_HISTORY_DIR
    if not hist:
        return None
    try:
        os.makedirs(hist, exist_ok=True)
        digest = hashlib.sha256(data_str.encode("utf-8")).hexdigest()[:12]
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        path = os.path.join(hist, f"config_{stamp}_{digest}.json")
        tmp = f"{path}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(data_str)
        os.replace(tmp, path)
        names = sorted(n for n in os.listdir(hist) if n.startswith("config_") and n.endswith(".json"))
        for old in names[:-CONFIG_HISTORY_KEEP] if CONFIG_HISTORY_KEEP > 0 else []:
            os.remove(os.path.join(hist, old))
        return path
    except OSError as e:
        print(f"[WARN] No se pudo guardar la versión de la configuración en {hist}: {e}")
        return None


def load_config(expand_for_offers=True):
    """
    Carga config.json y amplía automáticamente el techo de escaneo un +30% (offer_scan_multiplier)
    para que los snipers capten también anuncios candidatos a 'Oportunidad de Chollo (Hacer Oferta)'
    conservando `direct_buy_max_price` como el tope estricto de compra directa y Flash Alerts.
    Fusiona y unifica todas las listas de palabras prohibidas globales (global_blacklist, global_blacklisted_words, discard_keywords).
    Incluye reintentos breves en caso de colisión con save_config.
    """
    cfg = load_raw_config(CONFIG_PATH)

    words = []
    words.extend(cfg.get("global_blacklist", []))
    words.extend(cfg.get("global_settings", {}).get("global_blacklisted_words", []))
    words.extend(cfg.get("discard_keywords", []))
    seen_w = set()
    unified_blacklist = []
    for w in words:
        w_clean = str(w).strip().lower()
        if w_clean and w_clean not in seen_w:
            seen_w.add(w_clean)
            unified_blacklist.append(w_clean)
    cfg["global_blacklist"] = unified_blacklist

    mult = float(cfg.get("offer_scan_multiplier", 1.30))
    for t in cfg.get("targets", []):
        base_max = int(t.get("direct_buy_max_price") or t.get("max_price", 100))
        t["direct_buy_max_price"] = base_max
        t["offer_scan_multiplier"] = mult if (expand_for_offers and t.get("offer_sniping", True)) else 1.0
        if expand_for_offers and t.get("offer_sniping", True):
            t["max_price"] = int(round(base_max * mult))
        else:
            t["max_price"] = base_max
    return cfg


# ==================== NORMALIZACIÓN DE ENLACES Y CHECKOUT 1-TAP ====================

def sanitize_item_url(url: str, platform: str = "") -> str:
    """
    Limpia parámetros basura (?utm_..., &promulgated...) y garantiza una URL canónica limpia.
    """
    if not url:
        return ""
    url_str = str(url).strip()
    plat = str(platform or "").upper()

    parsed = urllib.parse.urlparse(url_str)
    path = parsed.path

    if "WALLAPOP" in plat or "wallapop.com" in parsed.netloc:
        m = re.search(r"(/item/[a-zA-Z0-9_\-]+)", path)
        if m:
            return f"https://es.wallapop.com{m.group(1)}"
        return f"https://es.wallapop.com{path}".split("?")[0]

    elif "VINTED" in plat or "vinted." in parsed.netloc:
        m = re.search(r"(/items/\d+[a-zA-Z0-9_\-]*)", path)
        if m:
            return f"https://www.vinted.es{m.group(1)}"
        return f"https://www.vinted.es{path}".split("?")[0]

    elif "EBAY" in plat or "ebay." in parsed.netloc:
        m = re.search(r"(/itm/\d+)", path)
        if m:
            domain = parsed.netloc if "ebay." in parsed.netloc else "www.ebay.es"
            return f"https://{domain}{m.group(1)}"
        return f"https://www.ebay.es{path}".split("?")[0]

    elif "CASHCONVERTERS" in plat or "cashconverters.es" in parsed.netloc:
        return f"https://cashconverters.es{path}" if path else url_str.split("?")[0]

    # Para otras plataformas, limpiar parámetros conocidos de tracking
    query_params = urllib.parse.parse_qs(parsed.query)
    blacklist_params = {
        "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
        "promulgated", "tracking", "_trkparms", "_trksid", "hash", "amdata",
        "epid", "referrer", "ref", "source", "session_id"
    }
    clean_params = {k: v for k, v in query_params.items() if k.lower() not in blacklist_params and not k.lower().startswith("utm_")}
    new_query = urllib.parse.urlencode(clean_params, doseq=True)

    return urllib.parse.urlunparse((
        parsed.scheme or "https",
        parsed.netloc,
        parsed.path,
        "",
        new_query,
        ""
    ))


def _compact_text(text, max_len: int) -> str:
    """Normaliza espacios y trunca limpiamente con elipsis sin superar max_len."""
    cleaned = re.sub(r"\s+", " ", str(text or "")).strip()
    if max_len <= 0:
        return ""
    if len(cleaned) <= max_len:
        return cleaned
    if max_len == 1:
        return "…"
    return cleaned[: max_len - 1].rstrip() + "…"


def format_alert_headline(
    model: str,
    price: float,
    net_profit: float,
    platform: str = "",
    location: str = "",
    deal_type: str = "direct_chollo",
    recommended_offer: float = 0.0,
    score: int = 8,
    mode: str = "resale",
    max_len: int = 110,
) -> str:
    """Construye la primera línea compacta (<=110 chars) compartida entre Discord y ntfy."""
    plat = (platform or "").upper()
    clean_model = re.sub(r"\s+", " ", str(model or "Producto")).strip() or "Producto"
    price_f = float(price or 0.0)
    profit_f = float(net_profit or 0.0)
    profit_str = f"+{profit_f:.0f} €" if profit_f >= 0 else f"{profit_f:.0f} €"

    if deal_type == "offer_opportunity":
        offer_f = float(recommended_offer or 0.0) or max(1.0, price_f)
        prefix = "🤝 "
        suffix = f" · ofertar {offer_f:.0f} € (pide {price_f:.0f} €) → {profit_str}"
    else:
        if deal_type == "high_risk_opportunity":
            emoji = "⚠️"
        elif mode == "personal":
            emoji = "💾"
        elif int(score or 0) == 10:
            emoji = "🚨"
        else:
            emoji = {
                "WALLAPOP": "🔥",
                "VINTED": "💎",
                "MILANUNCIOS": "🟢",
                "CASHCONVERTERS": "🏪",
                "EBAY": "🌐",
                "TODOCOLECCION": "🏺",
            }.get(plat, "🔥")
        prefix = f"{emoji} "
        loc = _compact_text(location, 20)
        place = f"{plat} {loc}".strip() if plat else loc
        tail = f" · {place}" if place else ""
        suffix = f" · {price_f:.0f} € → {profit_str}{tail}"
        if max_len - len(prefix) - len(suffix) < 18 and loc and plat:
            suffix = f" · {price_f:.0f} € → {profit_str} · {plat}"

    budget = max(8, max_len - len(prefix) - len(suffix))
    short_model = _compact_text(clean_model, budget)
    return _compact_text(f"{prefix}{short_model}{suffix}", max_len)


def build_ntfy_analysis_payload(ai_data, cex_data, net_profit, target=None, score=None):
    """Construye el diccionario completo de análisis requerido por send_one_tap_ntfy_alert."""
    ai = ai_data or {}
    tgt = target or {}
    raw_score = score if score is not None else ai.get("deal_score", 8)
    try:
        resolved_score = int(raw_score if raw_score is not None else 8)
    except (ValueError, TypeError):
        resolved_score = 8
    return {
        "identified_model": ai.get("identified_model", ""),
        "deal_type": ai.get("deal_type", "direct_chollo"),
        "recommended_offer": float(ai.get("recommended_offer", 0.0) or 0.0),
        "deal_score": resolved_score,
        "mode": tgt.get("mode") or ai.get("mode") or "resale",
        "cex_cash": float((cex_data or {}).get("cash", 0.0) or 0.0),
        "p2p_net_profit": float(net_profit or 0.0),
        "deal_tier": ai.get("deal_tier", 1),
        "push": ai.get("_alert_push", True),
        # send_discord_alert ya lanzó el push en paralelo con Discord: el escáner no debe repetirlo
        "already_sent": bool(ai.get("_ntfy_dispatched", False)),
    }


def send_one_tap_ntfy_alert(item_data, analysis_result=None, is_flash=False):
    """
    Envía notificación push 1-Tap mediante ntfy.sh con cabeceras Click y Actions
    para que al pulsar la notificación en el móvil se abra directamente la app nativa / anuncio.
    La alerta final ya no pasa por aquí: va por la bandeja de salida (4A.2) desde send_discord_alert.
    """
    if not NTFY_TOPIC_URL:
        return False
    # Mismo criterio que Discord: el flash solo suena en modo "on" y la alerta final solo si decide_alert_push lo aprobó
    if is_flash and str(get_notification_policy().get("flash_mode", "off")).lower() != "on":
        return False
    if not is_flash and (analysis_result or {}).get("push") is False:
        return False
    if not is_flash and (analysis_result or {}).get("already_sent"):
        return True
    payload = build_ntfy_publish(item_data, analysis_result, is_flash=is_flash)
    if payload is None:
        return False
    try:
        resp = HTTP_SESSION.post(_ntfy_base(), json=payload, headers=_ntfy_headers(), timeout=3)
        return resp.status_code in (200, 201)
    except Exception as e:
        print(f"[WARN] Error enviando ntfy alert: {_redact(e)}")
        return False


def _ntfy_base():
    return NTFY_TOPIC_URL.rstrip("/").rsplit("/", 1)[0]


def _ntfy_headers():
    """El token sale del entorno en cada envío: nunca se guarda en la bandeja de salida."""
    return {"Authorization": f"Bearer {NTFY_TOKEN}"} if NTFY_TOKEN else {}


def build_ntfy_publish(item_data, analysis_result=None, is_flash=False):
    """JSON de publicación de ntfy (sin red ni secretos). None si no se puede construir."""
    if not NTFY_TOPIC_URL:
        return None
    try:
        title = item_data.get("title", "")
        raw_price = item_data.get("price", 0.0)
        if isinstance(raw_price, dict):
            raw_price = raw_price.get("amount") or 0.0
        try:
            price = float(raw_price or 0.0)
        except (ValueError, TypeError):
            price = 0.0
        platform = item_data.get("platform", "")
        raw_url = item_data.get("url") or item_data.get("item_url", "")
        clean_url = sanitize_item_url(raw_url, platform)

        analysis = analysis_result or {}
        p2p_profit = float(analysis.get("p2p_net_profit", 0.0) or 0.0)
        cex_cash = float(analysis.get("cex_cash", 0.0) or 0.0)
        deal_tier = analysis.get("deal_tier")
        model_name = analysis.get("identified_model") or title
        location = item_data.get("seller_city") or item_data.get("country_tag") or ""

        top = (not is_flash) and is_top_deal(analysis.get("deal_type", "direct_chollo"),
                                             analysis.get("deal_score"), analysis.get("mode", "resale"))
        if is_flash:
            priority = "5"
            plat_u = str(platform or "").upper()
            flash_suffix = f" · {price:.0f} €" + (f" · {plat_u}" if plat_u else "")
            flash_model = _compact_text(model_name, max(12, 110 - 2 - len(flash_suffix)))
            title_header = _compact_text(f"⚡ {flash_model}{flash_suffix}", 110)
        else:
            priority = "5" if (deal_tier == 1 or top) else "4"
            if analysis.get("alert_title"):
                title_header = _compact_text(analysis["alert_title"], 110)
            else:
                title_header = format_alert_headline(
                    model=model_name,
                    price=price,
                    net_profit=p2p_profit,
                    platform=platform,
                    location=location,
                    deal_type=analysis.get("deal_type", "direct_chollo"),
                    recommended_offer=float(analysis.get("recommended_offer", 0.0) or 0.0),
                    score=int(analysis.get("deal_score", 8) or 8),
                    mode=analysis.get("mode", "resale"),
                )

        seller = item_data.get("seller") or {}
        seller_badge = item_data.get("seller_trust_badge") or seller.get("seller_trust_badge", "👤 Vendedor particular")

        body_lines = [
            f"{seller_badge}",
            f"💵 CeX: {cex_cash:.0f}€ | 📈 P2P: +{p2p_profit:.0f}€"
        ]
        body = "\n".join(body_lines)

        topic = NTFY_TOPIC_URL.rstrip("/").rsplit("/", 1)[1]
        # Compra asistida: en un nivel 1 el botón dice lo que hay que hacer (abre el anuncio en la app)
        action_label = f"⚡ Comprar ya ({price:.0f} €)" if top else "Abrir anuncio"
        actions = [{"action": "view", "label": action_label, "url": clean_url, "clear": True}] if _valid_http(clean_url) else []
        payload = {
            "topic": topic,
            "title": title_header[:110],
            "message": body[:4000],
            "click": clean_url,
            "priority": int(priority),
            "tags": ["rotating_light", "moneybag"] if top else ["moneybag"],
            "actions": actions,
        }
        return payload
    except Exception as e:
        print(f"[WARN] No se pudo construir el push ntfy: {_redact(e)}")
        return None


def build_telegram_inline_keyboard(clean_url, price, item_id, cex_cash=0.0, cex_link=None):
    """
    Genera teclado Inline con botones gigantes de 1 toque para Telegram:
    - Botón 1 (Fila 1 completa): ⚡ ABRIR ANUNCIO DIRECTO ({price}€)
    - Botón 2 (Fila 2): 📊 Ver en CeX ({cex_cash}€) | 🚫 Descartar
    """
    buttons = [
        [{"text": f"⚡ ABRIR ANUNCIO DIRECTO ({price:.0f}€)", "url": clean_url}]
    ]
    row2 = []
    if cex_cash and cex_cash > 0 and cex_link:
        row2.append({"text": f"📊 Ver en CeX ({cex_cash:.0f}€)", "url": cex_link})
    row2.append({"text": "🚫 Descartar", "callback_data": f"discard_{item_id}"})
    buttons.append(row2)
    return {"inline_keyboard": buttons}


def normalize_and_build_links(platform, item_id, item_url, checkout_url=None):
    """
    Corrige y unifica los enlaces de todas las plataformas asegurando que
    apunten SIEMPRE a la ficha real y específica del anuncio:
    - En Vinted convierte dominios extranjeros (.fr, .it, .pt, .be) a vinted.es para abrir la App
      española directamente en la ficha del producto (/items/{id} o /items/{id}-{slug}).
      Se elimina la ruta /transaction/buy/new porque devuelve HTTP 404 y desorienta la app móvil
      dejándola atascada en el anuncio anterior.
    - En Wallapop, eBay, Milanuncios y CashConverters asegura URLs limpias y directas.
    """
    plat = (platform or "").upper()
    sid = str(item_id or "").strip()
    clean_item_url = (item_url or "").strip()

    if plat == "VINTED":
        if not sid and clean_item_url:
            m_id = re.search(r"/items/(\d+)", clean_item_url)
            if m_id:
                sid = m_id.group(1)
        if clean_item_url:
            clean_item_url = re.sub(r"https?://(?:www\.)?vinted\.[a-z.]+/", "https://www.vinted.es/", clean_item_url)
            clean_item_url = clean_item_url.split("?")[0]
        elif sid:
            clean_item_url = f"https://www.vinted.es/items/{sid}"

        # En Vinted la URL canónica del anuncio es el destino único y fiable tanto en web como en app nativa.
        clean_checkout_url = clean_item_url

    elif plat == "WALLAPOP":
        if not clean_item_url and sid:
            clean_item_url = f"https://es.wallapop.com/item/{sid}"
        clean_checkout_url = clean_item_url

    else:
        clean_checkout_url = (checkout_url or clean_item_url).strip()

    return clean_item_url, clean_checkout_url


def build_native_deeplink(platform_name: str, url: str = "", item_id: str = "") -> str:
    """
    Genera el esquema URI nativo (deeplink) para abrir la app oficial instalada
    en iOS o Android directamente en la ficha del anuncio sin pasar por el navegador web:
    - Wallapop: wallapop://item/{item_id}
    - Vinted: vinted://items/{item_id_numerico}
    """
    plat = (platform_name or "").upper()
    sid = str(item_id or "").strip()
    u = str(url or "").strip()

    if "WALLAPOP" in plat:
        clean_id = re.sub(r"^(?:wallapop|wal)_", "", sid, flags=re.IGNORECASE)
        if not clean_id and u:
            m = re.search(r"/(?:item/|items/)?(?:[a-zA-Z0-9_\u00C0-\u017F-]+-)?([a-zA-Z0-9]+)(?:$|[?/#])", u)
            if m:
                clean_id = m.group(1)
        if clean_id:
            return f"wallapop://item/{clean_id}"
        return ""

    if "VINTED" in plat:
        num_id = re.sub(r"^vinted_", "", sid, flags=re.IGNORECASE)
        if not num_id or not num_id.isdigit():
            if u:
                m = re.search(r"/items/(\d+)", u)
                if m:
                    num_id = m.group(1)
            if (not num_id or not num_id.isdigit()) and sid:
                m2 = re.search(r"(\d+)", sid)
                if m2:
                    num_id = m2.group(1)
        if num_id and num_id.isdigit():
            return f"vinted://items/{num_id}"
        return ""

    return ""


def generate_multilingual_haggle_msg(title, description_or_price="", country_tag="", offer_price=None, model_name=""):
    """
    Detecta el idioma del vendedor (FR / BE / IT / PT / NL / ES) y genera el mensaje de oferta
    persuasivo por `offer_price`€ listo para copiar y pegar en 1 clic.
    Soporta dos firmas:
      1. Clásica: (title, description, country_tag, offer_price, model_name="")
      2. Directa: (title, offer_price, country_tag)
    """
    if isinstance(description_or_price, (int, float)) or (isinstance(description_or_price, str) and description_or_price.replace(".", "", 1).isdigit() and not offer_price):
        offer_val = float(description_or_price)
        ctag = str(country_tag or "ES").upper().strip()
        desc_text = ""
    else:
        desc_text = str(description_or_price or "")
        ctag = str(country_tag or "ES").upper().strip()
        offer_val = float(offer_price if offer_price is not None else 0.0)

    offer_int = int(round(offer_val))
    text_l = f"{title or ''} {desc_text}".lower()

    # Prioridad 1: Código de país explícito (country_tag)
    if ctag in ("FR", "BE"):
        return (
            f"Bonjour ! Je suis très intéressé. Si vous acceptez une offre à {offer_int}€, "
            f"je vous l'achète immédiatement via Vinted (paiement instantané). Merci beaucoup !"
        )
    if ctag == "IT":
        return (
            f"Ciao! Sono molto interessato. Se accetti un'offerta di {offer_int}€, "
            f"procedo subito con l'acquisto immediato tramite l'app. Grazie mille!"
        )
    if ctag == "PT":
        return (
            f"Olá! Tenho muito interesse. Se aceitar uma proposta de {offer_int}€, "
            f"compro imediatamente através da aplicação com pagamento direto. Muito obrigado!"
        )
    if ctag == "NL":
        return (
            f"Hallo! Ik heb veel interesse. Als u akkoord gaat met een bod van {offer_int}€, "
            f"koop ik het meteen via de app met directe betaling. Alvast hartelijk dank!"
        )

    # Prioridad 2: Heurística por texto en el anuncio si country_tag es genérico ("EU", "ES", "")
    words = set(re.findall(r"\b\w+\b", text_l))
    is_fr = bool(words & {"bonjour", "vends", "vend", "état", "etat", "avec", "boite", "boîte", "manette", "envoi", "envoie", "très", "tres"})
    if is_fr:
        return (
            f"Bonjour ! Je suis très intéressé. Si vous acceptez une offre à {offer_int}€, "
            f"je vous l'achète immédiatement via Vinted (paiement instantané). Merci beaucoup !"
        )

    is_it = bool(words & {"ottimo", "scatola", "perfettamente", "spedizione", "funzionante", "grazie", "trattabile", "ritiro"})
    if is_it:
        return (
            f"Ciao! Sono molto interessato. Se accetti un'offerta di {offer_int}€, "
            f"procedo subito con l'acquisto immediato tramite l'app. Grazie mille!"
        )

    is_pt = bool(words & {"olá", "ola", "ótimo", "otimo", "caixa", "comandos", "obrigado"})
    if is_pt:
        return (
            f"Olá! Tenho muito interesse. Se aceitar uma proposta de {offer_int}€, "
            f"compro imediatamente através da aplicação com pagamento direto. Muito obrigado!"
        )

    is_nl = bool(words & {"hallo", "goede", "staat", "doos", "verzending", "bedankt", "alsjeblieft"})
    if is_nl:
        return (
            f"Hallo! Ik heb veel interesse. Als u akkoord gaat met een bod van {offer_int}€, "
            f"koop ik het meteen via de app met directe betaling. Alvast hartelijk dank!"
        )

    # Predeterminado: Español
    return (
        f"¡Hola! Me interesa mucho. Si te cuadran {offer_int}€ te hago la oferta y te lo compro "
        f"ahora mismo con pago inmediato por la aplicación, sin mareos. ¡Gracias!"
    )


# ==================== FILTRADO ALGORÍTMICO PREVIO A LA IA (0 TOKENS) ====================

# ACCESSORY_TITLE_PREFIXES: definición única en text_rules.py (A12-09)

SPARE_PARTS_AND_COMPONENTS = (
    # Placas base y circuitería
    "placa base", "placa madre", "motherboard", "carte mere", "carte mère", "scheda madre",
    "mainboard", "placa logica", "placa lógica", "logic board",
    # Pantallas y recambios sueltos
    "pantalla repuesto", "pantalla de repuesto",
    "pantalla recambio", "pantalla de recambio", "display repuesto", "repuesto de pantalla",
    "ecran de remplacement", "schermo di ricambio", "replacement screen", "flex de pantalla",
    # Módulos, despiece y lectores
    "despiece", "para piezas", "para repuestos", "para repuesto", "pour pieces", "pour pièces",
    "per parti", "per pezzi", "for parts", "piezas o reparar", "lector blu-ray", "lecteur blu-ray",
    "modulo wifi", "módulo wifi", "flex de encendido", "ventilador interno", "disipador",
    "fuente de alimentacion", "fuente de alimentación", "chasis interno"
)
# En radares de componentes de PC la placa, el disipador o la fuente son el producto; el despiece no.
SPARE_PARTS_FOR_PC_COMPONENTS = tuple(t for t in SPARE_PARTS_AND_COMPONENTS if t not in PC_COMPONENT_WORDS)

CONSOLE_STANDALONE_ACCESSORIES = (
    r"(?:^|[^\w\+\&])(?:mando|controller|manette|gamepad)\s+(?:rematch|pro|wireless|inalambrico|inalámbrico|bluetooth|usb|cable|para|pour|for|sans fil|sans-fil)\b",
    r"\b(?:solo|seul|only)\s+(?:el\s+)?(?:mando|controller|manette|joycon|joy-con|dock|cargador|pantalla|tablet)\b",
    r"\b(?:dualsense|joycon|joy-con)\s+(?:suelto|suelta|seul|alone)\b",
    r"\b(?:dock\s+station|base\s+dock|dock\s+original)\b"
)

PRE_AI_DEFECT_TOKENS = DEFECT_TOKENS


CONSOLE_HARDWARE_WORDS = (
    "consola", "console", "nintendo switch", "switch oled", "switch lite", "switch v1", "switch v2", "switch 2019", "consola switch",
    "3ds xl", "3ds ll", "2ds xl", "2ds ll", "new 3ds", "new 2ds", "new nintendo 3ds", "nintendo 3ds", "nintendo 2ds",
    "ps vita", "playstation vita", "ps vita 1000", "ps vita 2000", "psvita", "psvita 1000", "psvita 2000", "pch-100", "pch-200",
    "gba sp", "advance sp", "ags-001", "ags-101", "game boy micro", "gameboy micro",
    "steam deck", "steamdeck", "rog ally", "legion go", "ps5", "playstation 5", "consola ps5",
    "con cargador", "avec chargeur", "con caricatore", "con dock", "avec station"
)

# VIDEO_GAME_TITLES_AND_TOKENS y CONSOLE_RADAR_IDS: definición única en text_rules.py (4B)

GAME_OR_ACC_STRONG_MARKERS = (
    "para nintendo switch", "pour nintendo switch", "per nintendo switch", "for nintendo switch",
    "para nintendo 3ds", "pour nintendo 3ds", "per nintendo 3ds",
    "videojuego", "jeu switch", "jeu 3ds", "jeu nintendo", "gioco switch", "gioco 3ds", "gioco nintendo",
    "sous blister", "sotto blister", "en blister", "remastered", "casque ", "mochila ", "konix",
    "funda nintendo", "housse nintendo", "custodia nintendo", "sacoche nintendo"
)


_ACC_STRONG_MARKERS = {"casque", "mochila", "konix", "funda nintendo", "housse nintendo", "custodia nintendo",
                       "sacoche nintendo"}


def _token_in_text(token, text, negatable=False, prefix=False):
    """Coincidencia con límites de palabra (text_rules). `text` puede venir ya normalizado (norm) o no.
    prefix=True: identificación de modelo ("ipad 9" en "ipad 9th gen"), como en passes_filters."""
    if not (token or "").strip():
        return False
    return _has_token(_norm_text(text), token, negatable=negatable, prefix=prefix)


def passes_filters(title, description, price, target, global_blacklist, extra_text="", seller=None, why=None):
    """True si el anuncio pasa los filtros deterministas del radar. 4B: con `why` (dict) se rellena el motivo del
    descarte: {"code": código estable de text_rules.REJECT_REASONS, "detail": token o regla}. Solo etiqueta: el
    resultado booleano es el de siempre."""
    def _no(code, detail=""):
        if isinstance(why, dict):
            why["code"], why["detail"] = code, str(detail or "")[:120]
        return False

    if not target.get("enabled", True):
        return _no("radar_disabled")

    effective_max = float(target.get("max_price") or target.get("direct_buy_max_price", 9999))
    if not target.get("offer_sniping", True) and target.get("direct_buy_max_price"):
        effective_max = min(effective_max, float(target["direct_buy_max_price"]))
    if target.get("offer_sniping", True):
        if "offer_scan_multiplier" in target:
            offer_mult = float(target["offer_scan_multiplier"])
        elif target.get("direct_buy_max_price") and effective_max > float(target["direct_buy_max_price"]):
            offer_mult = effective_max / float(target["direct_buy_max_price"])
        else:
            offer_mult = 1.0
    else:
        offer_mult = 1.0

    if price < target["min_price"] or price > effective_max:
        return _no("price_out_of_range", "min" if price < target["min_price"] else "max")

    clean_title = html.unescape(title or "").strip()
    clean_desc = html.unescape(description or "").strip()
    title_l = clean_title.lower()
    if title_l.startswith(excluded_title_prefixes(target)):
        return _no(_prefix_reason(title_l), "prefijo")

    text = f"{clean_title} {clean_desc} {extra_text}".lower()
    text_n = _norm_text(text)  # una sola vez; los matchers con límites de palabra trabajan sobre él
    radar_id = target.get("id", "")

    # Descarte de componentes internos, placas base y despiece (P7-1)
    is_pc_component = is_pc_component_radar(target)
    spare_tokens = SPARE_PARTS_FOR_PC_COMPONENTS if is_pc_component else SPARE_PARTS_AND_COMPONENTS
    spare_hit = _first_token(text_n, spare_tokens, negatable=False)
    if spare_hit:
        return _no("defective", spare_hit)

    # Descarte de mandos o docks sueltos en radares de consolas (P7-1)
    if radar_id in CONSOLE_RADAR_IDS:
        if any(re.search(pat, title_l) for pat in CONSOLE_STANDALONE_ACCESSORIES):
            if not any(cw in title_l for cw in ("consola", "console", "pack consola", "consola con", "consola +")):
                return _no("accessory", "accesorio suelto")

    # Motor determinista de detección de fraude en capas (Capa 1: reglas de contacto/pago, Capa 2: vendedor)
    f_res = evaluate_fraud_risk(clean_title, f"{clean_desc} {extra_text}", price, radar_id=radar_id, seller=seller,
                                product_kind=target.get("product_kind", ""))
    if f_res["is_fraud"]:
        return _no("fraud_risk", ",".join(str(h.get("code", "")) for h in (f_res.get("hits") or []))[:120])

    if radar_id in CONSOLE_RADAR_IDS:
        strong = next((gm for gm in GAME_OR_ACC_STRONG_MARKERS if gm in text), None)
        if strong:
            if not any(cw in title_l for cw in ("consola", "console")):
                return _no("accessory" if strong.strip() in _ACC_STRONG_MARKERS else "loose_game", strong.strip())

        if radar_id == "new_3ds_family" and any(k in title_l for k in ("dsi", "ds lite", "dslite", "nintendo ds ")):
            if not any(k in title_l for k in ("new 3ds", "3ds xl", "2ds xl", "new 2ds")):
                return _no("category_mismatch", "ds/dsi")

        # T1.2: juego suelto / accesorio suelto / Switch 2 según el TÍTULO (sustituye a la lista de
        # «hardware», que dejaba pasar cualquier juego que llevara la plataforma en el título).
        cls_title = classify_console_listing(clean_title, radar_id)
        if cls_title in ("game_only", "accessory_only", "out_of_scope"):
            return _no({"game_only": "loose_game", "accessory_only": "accessory"}.get(cls_title, "category_mismatch"),
                       cls_title)

    if radar_id == "apple_high_liquidity":
        if "mac mini" in text:
            intel_mac_tokens = (
                "250gb", "250 gb", "500gb", "500 gb", "320gb", "120gb", "ddr3",
                "4gb", "4 gb", "catalina", "mojave", "high sierra", "sierra", "el capitan",
                "yosemite", "firewire", "hd 4000", "hd graphics", "core 2", "core i",
                "i3", "i5", "i7", "2009", "2010", "2011", "2012", "2014", "2018", "a1347", "a1993"
            )
            if any(imt in text for imt in intel_mac_tokens):
                return _no("category_mismatch", "mac intel")
            apple_silicon_tokens = ("m1", "m2", "m3", "m4", "a2348", "a2686", "apple silicon")
            if not any(_has_token(text_n, ast, negatable=False) for ast in apple_silicon_tokens):
                return _no("category_mismatch", "mac sin apple silicon")

    bl_hit = _first_token(text_n, list(global_blacklist) + list(target.get("blacklist", [])), negatable=True)
    if bl_hit:
        return _no(_blacklist_reason(bl_hit), bl_hit)

    must_any = target.get("must_contain_any", [])
    # must_contain_in_title: el modelo debe ir en el título (una descripción con «también vendo una 3060»
    # o «ddr4» no convierte una Xbox o un Chromebook en candidato).
    must_text = _norm_text(clean_title) if target.get("must_contain_in_title") else text_n
    if must_any and not _first_token(must_text, must_any, negatable=False, prefix=True):
        return _no("missing_model", "must_contain_any")

    # Topes por submodelo (permitiendo hasta +30% para candidatos a Oferta/Regateo, salvo topes de bloqueo <= 5€)
    require_model = bool(target.get("require_submodel_match"))
    model_matched = False
    for cap_rule in target.get("submodel_price_caps", []):
        max_sub_p = float(cap_rule.get("max_price", 9999))
        allowed_sub_max = max_sub_p if max_sub_p <= 5 else round(max_sub_p * offer_mult)
        if price > allowed_sub_max or (require_model and max_sub_p > 5 and not model_matched):
            match_tokens = cap_rule.get("match_any", [])
            unless_tokens = cap_rule.get("unless_any", [])
            if any(_has_token(text_n, mt, negatable=False, prefix=True) for mt in match_tokens):
                if not (unless_tokens and any(_has_token(text_n, ut, negatable=False, prefix=True) for ut in unless_tokens)):
                    if price > allowed_sub_max:
                        return _no("submodel_cap", f"{cap_rule.get('name') or '/'.join(match_tokens[:2])} > {allowed_sub_max:g}")
                    model_matched = True

    # require_submodel_match: sin ningún modelo de los topes en el texto no hay a qué precio compararlo
    if require_model and not model_matched:
        return _no("missing_model", "require_submodel_match")

    return True


# ==================== CEX ESPAÑA ALGOLIA EN VIVO ====================

ACCESSORY_KEYWORDS_CEX = [
    "funda", "carcasa", "protector", "adaptador", "cable", "cargador",
    "soporte", "estuche", "correa", "bateria", "dock", "caja vacia",
    "carrying case", "pouch", "stand", "grip", "skin", "stylus", "volante", "wheel",
    "mando", "controller", "joy-con", "joycon", "auriculares", "headset",
    "shifter", "palanca", "pedales", "lector de discos"
]

RADAR_ALLOWED_CEX_CATEGORIES = {
    "new_3ds_family": ("consolas",),
    "switch_oled": ("consolas",),
    "switch_std_lite": ("consolas",),
    "ps_vita": ("consolas",),
    "retro_handhelds": ("consolas",),
    "ps5_consoles_gta6": ("consolas",),
    "steam_deck_handhelds": ("consolas", "pc gaming portatil", "portatiles"),
    "digicams_premium": ("camaras", "fotografia"),
    "mirrorless_cameras": ("camaras", "fotografia"),
    "pokemon_ds_gba": ("juegos", "nintendo ds", "gameboy", "game boy"),
    "pokemon_ds_3ds_gba": ("juegos", "nintendo ds", "gameboy", "game boy", "3ds", "nintendo 3ds", "switch", "playstation"),
    "apple_high_liquidity": ("apple ipad", "tablets", "pc sobremesa - apple", "apple mac"),
    "rtx_gpus": ("tarjetas graficas", "componentes"),
    # Componentes de PC: solo su categoría (una búsqueda «DDR4 32GB» en CeX devuelve PCs completos).
    # CeX no cataloga placas base, cajas ni disipadores: sin ficha, el radar usa su ref_price.
    "pc_cpus": ("procesadores",),
    "pc_motherboards": ("placas base",),
    "pc_ram": ("memoria",),
    "pc_cases": ("cajas",),
    "pc_coolers": ("refrigeracion", "disipadores"),
    "hdd_server_storage": ("disco duro - 3.5", "discos duros 3.5"),
    "simracing_wheels": ("accesorios", "volantes", "playstation", "pc", "xbox"),
    "kindle_ereaders": ("ereaders", "tablets"),
    "switch2_consoles": ("consolas",),
    "psp_consoles": ("consolas",),
    "meta_quest_vr": ("vr",),
}

# Intel Core de 10.ª a 14.ª generación con su sufijo (12400, 12400f, 12600k, 12600kf, 13500t...)
_CPU_MODEL_RE = re.compile(r"\b(1[0-4]\d{3}(?:kf|k|f|t|hx|h)?)\b")

# Modelos de PSP que CeX paga distinto (E1000 «Street» ~37 € frente a ~80 € la 3000)
_PSP_MODEL_TOKENS = ("1000", "2000", "3000", "e1000", "go")
_QUEST_ACCESSORY_WORDS = ("strap", "correa", "battery", "bateria", "facial", "funda", "case", "estuche",
                          "cable", "lens", "lente", "mount", "soporte", "charging", "carga", "cover")


def _psp_models(text):
    found = {m for m in _PSP_MODEL_TOKENS if re.search(rf"\b{m}\b", text)}
    if re.search(r"\bstreet\b", text):
        found.add("e1000")
    return found

SPECIAL_EDITION_CONSOLE_TOKENS = (
    "pokemon", "pokémon", "zelda", "hyrule", "majora", "mario", "luigi", "peach",
    "animal crossing", "monster hunter", "smash bros", "splatoon", "fire emblem",
    "metroid", "samus", "pikachu", "solgaleo", "lunala", "pokeball", "snes",
    "super nintendo", "dragon quest", "yo-kai", "yokai", "persona", "minecraft",
    "fortnite", "diablo", "edicion", "edición", "limited", "special edition",
    "collector", "spider-man", "spiderman", "aniversario", "anniversary", "god of war", "final fantasy"
)

CEX_CONSOLE_ACCESSORY_REJECT = (
    "bolsa", "funda", "protector", "mando", "dock", "volante", "stand", "grip", "cover plate",
    "estuche", "maletin", "maletín", "mochila"
)

STRICT_MODEL_TOKENS = (
    "a6000", "a6100", "a6400", "zv-e10", "zve10", "x-t10", "xt10", "x-t20", "xt20",
    "x-t30", "xt30", "x100", "g7x", "g9x", "g5x", "sx720", "sx730", "sx740", "rx100",
    "3060", "3070", "3080", "4060", "4070", "5060", "3090", "g29", "g920", "g923", "t300",
    "12400", "12600k", "13500",
    "heartgold", "soulsilver", "platino", "blanco 2", "negro 2", "esmeralda",
    "cristal", "rojo fuego", "verde hoja", "ags-001", "ags-101", "micro",
    "dsi xl", "steam deck", "rog ally", "legion go", "paperwhite", "oasis"
)

_RE_NORM_PUNCT = re.compile(r"[\-_/+]")
_RE_NORM_SPACES = re.compile(r"\s+")
CLEAN_GAME_TOKENS = tuple(gt.strip() for gt in VIDEO_GAME_TITLES_AND_TOKENS if len(gt.strip()) >= 4)


def _normalize_cex_text(s):
    if not s:
        return ""
    if "&" in s:
        s = html.unescape(s)
    s = s.lower()
    s = _RE_NORM_PUNCT.sub(" ", s)
    s = _RE_NORM_SPACES.sub(" ", s).strip()
    return s


_ROMAN_GENERATIONS = {"ii": 2, "iii": 3, "iv": 4, "v": 5, "vi": 6, "vii": 7}
_CAMERA_GENERATION_RE = re.compile(
    r"\b(?:mark|mk)\s?([2-7]|vii|vi|iv|iii|ii|v)a?\b"   # Mark IV, Mk2, mark ii
    r"|(?:\b|(?<=\d))m([2-7])a?\b"                      # M4, M5A y pegado al modelo: RX100M4 (no «20M 4K»)
    r"|\b(vii|vi|iv|iii|ii)a?\b"                        # RX100 IV, G7X II (la «v» suelta es ambigua)
    r"|\b(v)a\b"                                        # RX100 VA
)
_CAMERA_QUERY_RE = re.compile(r"\b(?:rx ?100|g[579] ?x|zv ?e10|zv ?1|sx ?7[0-9]0|x ?t[1-5]0|a6[0-9]00)")


def _camera_generation(text_norm):
    """Generación de una cámara en un texto ya normalizado (2-7), o None si no se indica (primera generación)."""
    m = _CAMERA_GENERATION_RE.search(text_norm or "")
    if not m:
        return None
    g = next(x for x in m.groups() if x)
    return int(g) if g.isdigit() else _ROMAN_GENERATIONS[g]


def _box_matches_query_and_radar(bname=None, cat="", clean_q=None, target=None, context_text="", includes_lens=True, **kwargs):
    # Compatibilidad de firmas (bidireccional y kwargs):
    # Firma 1 estándar: (bname, cat, clean_q, target=target_dict, context_text="", includes_lens=True)
    # Firma 2 simplificada: (box_name, query, radar_id, context_text="")
    if bname is None and "box_name" in kwargs:
        bname = kwargs["box_name"]
    if "query" in kwargs:
        clean_q = kwargs["query"]
    if "radar_id" in kwargs:
        target = kwargs["radar_id"]

    if isinstance(target, str) and not context_text:
        context_text = target
        radar_id = clean_q if isinstance(clean_q, str) else ""
        clean_q = cat
        cat = ""
        target = {"id": radar_id}
    elif clean_q is None and isinstance(cat, str):
        clean_q = cat
        cat = ""

    bname_l = bname.lower()
    bname_norm = _normalize_cex_text(bname)
    cat_l = (cat or "").lower()
    q_norm = _normalize_cex_text(clean_q)
    ctx_norm = _normalize_cex_text(f"{clean_q} {context_text}")
    radar_id = (target or {}).get("id", "") if isinstance(target, dict) else (target if isinstance(target, str) else "")
    rid = radar_id
    is_console_radar = (rid in CONSOLE_RADAR_IDS) or any(c_id in rid for c_id in CONSOLE_RADAR_IDS)

    if radar_id in RADAR_ALLOWED_CEX_CATEGORIES:
        allowed_cats = RADAR_ALLOWED_CEX_CATEGORIES[radar_id]
        if not any(ac in cat_l for ac in allowed_cats):
            return False

    if is_console_radar:
        if "juegos" in cat_l or "accesorios" in cat_l:
            return False
        bname_no_sin = re.sub(r"sin\s+(cargador|caja|lapiz|manual|dock|lector)", "", bname_l)
        bname_no_sin = re.sub(r"\+\s*joy-?con", "", bname_no_sin)
        if any(bad in bname_no_sin for bad in CEX_CONSOLE_ACCESSORY_REJECT):
            return False
        # Si la ficha de CeX contiene nombre de juego pero NO es una consola/edición, es un juego suelto -> descartar ficha CeX
        is_console_box = any(
            cw in bname_norm for cw in (
                "consola", "console", "nintendo switch", "switch oled", "switch lite", "switch 2",
                "3ds", "2ds", "ps vita", "psp", "steam deck", "rog ally", "legion go", "ps5", "playstation 5"
            )
        )
        if not is_console_box:
            return False
        for gt in CLEAN_GAME_TOKENS:
            if gt in bname_norm and gt not in q_norm:
                if any(se in q_norm and se in bname_norm for se in SPECIAL_EDITION_CONSOLE_TOKENS):
                    continue
                return False
        # No cruzar consola estándar con Edición Especial (evaluando solo q_norm de la IA)
        for se_tok in SPECIAL_EDITION_CONSOLE_TOKENS:
            if (se_tok in bname_norm) != (se_tok in q_norm):
                return False

    # Reglas específicas para Videojuegos y Coleccionismo Retro (P7-2)
    if radar_id == "pokemon_ds_gba" or "juegos" in cat_l:
        has_peripheral_in_box = bool(re.search(r"(\+|\bcon\b)\s*pok[eé]walker|\bcaja\s+exterior\b|\bbig\s+box\b|\bcaja\s+cart[oó]n\b", bname_l))
        has_peripheral_in_ctx = bool(re.search(r"pok[eé]walker|pod[oó]metro|caja\s+exterior|big\s+box|caja\s+cart[oó]n", ctx_norm))
        if has_peripheral_in_box and not has_peripheral_in_ctx:
            return False

        is_loose_ctx = any(lc in ctx_norm for lc in ("solo cartucho", "cartucho suelto", "solo juego", "loose", "sin caja", "sin estuche"))
        if is_loose_ctx:
            if any(mb in bname_l for mb in ("+ manual, caja", "sin manual, caja", "con caja exterior", "perfecto")):
                return False
            if ("gba" in cat_l or "advance" in cat_l) and "sin caja" not in bname_l and any(cb in bname_l for cb in ("caja", "manual", "perfecto")):
                return False

    # Reglas específicas para PlayStation 5 (evitar confusión Digital vs Lector vs Pro vs Ediciones Especiales de 600€)
    if radar_id == "ps5_consoles_gta6" or "playstation 5" in q_norm or "ps5" in q_norm:
        if "pro" in bname_norm.split() and "pro" not in ctx_norm.split():
            return False
        has_disc_drive_hint = (
            ("con lector" in ctx_norm)
            or ("lector de disco" in ctx_norm)
            or ("edition standard" in ctx_norm)
            or ("edicion disco" in ctx_norm)
        )
        ctx_is_digital = (
            ("digital" in q_norm)
            or ("sin lector" in ctx_norm)
            or (_has_token(ctx_norm, "digital", negatable=True) and not has_disc_drive_hint)
        )
        if ("digital" in bname_norm) != ctx_is_digital:
            return False
        if "slim" in bname_norm and "slim" not in ctx_norm and "1tb" not in ctx_norm:
            return False

    if radar_id == "rtx_gpus":
        if any(pc_w in bname_l for pc_w in ("intel", "ryzen", "core i", "ssd", "ram", "ordenador", "portatil", "laptop", "pc ")):
            return False
        if "ti" in bname_norm.split() and "ti" not in ctx_norm.split():
            return False
        if "ti" in q_norm.split() and "ti" not in bname_norm.split():
            return False
        if "super" in bname_norm.split() and "super" not in ctx_norm.split():
            return False
        if "12gb" in bname_l and ("8gb" in ctx_norm or "8 gb" in ctx_norm):
            return False
        # 4060 Ti / 5060 Ti existen con 8 y 16 GB y CeX paga muy distinto
        if "8gb" in bname_l and ("16gb" in ctx_norm or "16 gb" in ctx_norm):
            return False
        if "16gb" in bname_l and ("8gb" in ctx_norm or "8 gb" in ctx_norm):
            return False

    if radar_id == "pc_cpus":
        # i5-12400 frente a 12400F/12400T: CeX los paga distinto y solo el primero trae gráfica integrada
        q_cpus, b_cpus = set(_CPU_MODEL_RE.findall(ctx_norm)), set(_CPU_MODEL_RE.findall(bname_norm))
        if q_cpus and not (q_cpus & b_cpus):
            return False

    if radar_id == "simracing_wheels":
        if any(bad_w in bname_l for bad_w in ("cambiador", "servo base", "auriculares", "raton", "teclado", "mando", "soporte", "flight")):
            return False
        if "shifter" in bname_l and not any(sw in ctx_norm for sw in ("shifter", "palanca", "cambio", "marchas")):
            return False
        if not any(w in bname_l for w in ("wheel", "volante")):
            return False

    for tok in STRICT_MODEL_TOKENS:
        tok_norm = _normalize_cex_text(tok)
        if re.search(rf"\b{re.escape(tok_norm)}\b", q_norm):
            alt_forms = [tok_norm, tok_norm.replace(" ", "")]
            if tok_norm == "zv e10":
                alt_forms.extend(["zv-e10", "zve10"])
            elif tok_norm in ("x t10", "x t20", "x t30"):
                alt_forms.append(tok_norm.replace(" ", "-"))
            if not any(re.search(rf"\b{re.escape(af)}\b", bname_norm) or af in bname_l.replace("-", "") for af in alt_forms):
                return False

    if "3ds" in q_norm or "2ds" in q_norm or radar_id == "new_3ds_family":
        has_new_box = bool(re.search(r"\bnew\b", bname_norm))
        has_new_ctx = bool(re.search(r"\bnew\b", ctx_norm))
        if has_new_box != has_new_ctx:
            return False
        has_xl_box = bool(re.search(r"\b(xl|ll)\b", bname_norm))
        has_xl_ctx = bool(re.search(r"\b(xl|ll)\b", ctx_norm))
        if has_xl_box != has_xl_ctx:
            return False
        if ("2ds" in q_norm and "2ds" not in bname_norm) or ("3ds" in q_norm and "3ds" not in bname_norm):
            return False

    if "switch" in q_norm or "switch" in radar_id or radar_id in ("switch_oled", "switch_std_lite"):
        if ("oled" in bname_norm) != ("oled" in ctx_norm):
            return False
        if ("lite" in bname_norm) != ("lite" in ctx_norm):
            return False
        # Switch 2 y Switch 1 no se cruzan: CeX paga ~290 € por una Switch 2 y ~83 € por una V2
        wants_switch2 = bool(re.search(r"\bswitch ?2\b", q_norm)) or radar_id == "switch2_consoles"
        if bool(re.search(r"\bswitch ?2\b", bname_norm)) != wants_switch2:
            return False

    if radar_id == "psp_consoles" or re.search(r"\bpsp\b", q_norm):
        if "vita" in bname_norm:
            return False
        q_models, b_models = _psp_models(q_norm), _psp_models(bname_norm)
        if q_models and not (q_models & b_models):
            return False
        if "e1000" in b_models and "e1000" not in q_models:
            return False

    if radar_id == "meta_quest_vr" or "quest" in q_norm:
        if not any(w in bname_norm for w in ("gafas", "headset", "realidad virtual")):
            return False
        if any(re.search(rf"\b{w}\b", bname_norm) for w in _QUEST_ACCESSORY_WORDS):
            return False
        if bool(re.search(r"\bquest ?3s\b", bname_norm)) != bool(re.search(r"\bquest ?3s\b", q_norm)):
            return False

    if "steam deck" in q_norm or radar_id == "steam_deck_handhelds":
        if ("oled" in bname_norm) != ("oled" in ctx_norm):
            return False
        if "steam deck" in q_norm:
            if "512gb" in bname_l and "512" not in ctx_norm:
                return False
            if "1tb" in bname_l and "1tb" not in ctx_norm and "1 tb" not in ctx_norm:
                return False
            if "256gb" in bname_l and "256" not in ctx_norm and "512" not in ctx_norm:
                return False

    if radar_id in ("digicams_premium", "mirrorless_cameras") or _CAMERA_QUERY_RE.search(q_norm):
        # A12-06: la ficha tiene que ser de la MISMA generación (M2-M7, Mark/Mk II-VII, II-VII sueltos). Antes solo
        # se miraban II y III: una consulta «RX100 M4» se quedaba con la ficha de la M5 (360 € frente a 176 €).
        q_gen = _camera_generation(q_norm)
        if q_gen is None:
            q_gen = _camera_generation(ctx_norm)
        if (q_gen or 1) != (_camera_generation(bname_norm) or 1):
            return False
        if radar_id == "mirrorless_cameras" and not includes_lens:
            if any(lk in bname_l for lk in ("16-50", "18-55", "15-45", "+ obj", "con obj")):
                return False

    if radar_id == "apple_high_liquidity":
        if "mac mini" in q_norm:
            if "mac mini" not in bname_norm:
                return False
            if ("m2" in bname_norm) != ("m2" in ctx_norm):
                return False
            if ("m1" in bname_norm) != ("m1" in ctx_norm):
                return False
            if "16gb" in bname_l and "16gb" not in ctx_norm and "16 gb" not in ctx_norm:
                return False
            if ("512gb" in bname_l or "1tb" in bname_l) and not any(k in ctx_norm for k in ("512", "1tb", "1 tb")):
                return False
        elif "ipad" in q_norm:
            if "ipad" not in bname_norm:
                return False
            for gen_num in ("9", "10", "air 5"):
                if f"ipad {gen_num}" in q_norm and f"ipad {gen_num}" not in bname_norm:
                    return False
            if ("256gb" in bname_l or "128gb" in bname_l) and not any(k in ctx_norm for k in ("256", "128")):
                return False
            if any(cel in bname_l for cel in ("cellular", "4g", "5g", "lte")) and not any(cel in ctx_norm for cel in ("cellular", "4g", "5g", "lte", "sim")):
                return False

    if radar_id == "kindle_ereaders":
        if "oasis" in q_norm and "oasis" not in bname_norm:
            return False
        if "paperwhite" in q_norm and "paperwhite" not in bname_norm:
            return False
        if ("11" in bname_norm or "16gb" in bname_l) and not any(k in ctx_norm for k in ("11", "6.8", "m2l3ek", "16gb", "16 gb", "usb c", "usb-c")):
            return False

    return True


# ==================== MOTOR CEX ESPAÑA: ESPEJO LOCAL & SCORE ====================

CEX_MASTER_QUERIES = [
    "Nintendo Switch Consola",
    "Nintendo 3DS Consola",
    "PS Vita Consola",
    "Steam Deck",
    "PlayStation 5 Consola",
    "Pokemon",
    "GeForce RTX",
    "iPad",
    "Mac Mini",
    "Sony RX100",
    "Canon G7X",
    "Logitech G29",
    "Nintendo Switch 2 Consola",
    "PSP Consola",
    "Meta Quest 3"
]


def _score_cex_candidate(box_or_boxes, clean_q="", radar_id="generic", full_ctx="", includes_box=False):
    """
    Puntúa candidatos de CeX o selecciona la mejor ficha de una lista de candidatos válidos.
    Soporta:
      - box_or_boxes como dict: devuelve float con la puntuación calculada.
      - box_or_boxes como list: devuelve el mejor dict seleccionado (o None si la lista está vacía).
    """
    def _score_single(box):
        if not isinstance(box, dict):
            return -999.0

        bname = str(box.get("box_name") or "")
        bname_l = bname.lower()
        cat = str(box.get("category") or box.get("category_name") or "").lower()
        cash = float(box.get("cash") or box.get("cash_price") or 0.0)
        sell = float(box.get("sell") or box.get("sell_price") or 0.0)

        score = 0.0

        # 1. Relevancia léxica con clean_q
        q_norm = _normalize_cex_text(clean_q)
        b_norm = _normalize_cex_text(bname)
        q_tokens = [w for w in re.split(r"[^\w]+", q_norm) if len(w) >= 2 and w not in ("de", "la", "el", "los", "las", "un", "una", "con", "sin", "para", "por", "en")]

        if q_tokens:
            matches = sum(1 for w in q_tokens if w in b_norm)
            score += matches * 20.0
            if matches == len(q_tokens):
                score += 30.0  # Todos los tokens presentes
        if q_norm and q_norm in b_norm:
            score += 25.0  # Subcadena exacta

        # 2. Preferencias por estado, caja y categoría
        is_game = radar_id in ("pokemon_ds_gba", "pokemon_ds_3ds_gba") or "juegos" in cat
        has_periph = bool(re.search(r"pok[eé]walker|pod[oó]metro|caja\s+exterior|big\s+box|caja\s+cart[oó]n", full_ctx.lower()))

        is_sin_caja = any(k in bname_l for k in ("sin caja", "sincaja", "unboxed"))
        is_grade_b = any(k in bname_l for k in ("grado b", ", b", "/b"))
        is_grade_a = any(k in bname_l for k in ("grado a", ", a", "/a"))
        is_grade_c = any(k in bname_l for k in ("rebajada", ", c", "/c", "grado c"))
        is_boxed = any(k in bname_l for k in ("con caja", ", caja", "boxed"))

        if is_game:
            if not includes_box and is_sin_caja:
                score += 25.0
            elif has_periph and any(k in bname_l for k in ("pokewalker", "caja exterior", "big box")):
                score += 35.0
            elif not has_periph and any(k in bname_l for k in ("pokewalker", "caja exterior", "big box", "collector", "steelbook")):
                score -= 50.0
        else:
            if not includes_box:
                if is_sin_caja:
                    score += 30.0
                elif is_grade_b:
                    score += 15.0
                elif is_grade_a:
                    score -= 20.0
                elif is_grade_c:
                    score -= 10.0
            else:
                if is_boxed:
                    score += 30.0
                elif is_grade_b:
                    score += 15.0
                elif is_sin_caja:
                    score -= 30.0
                elif is_grade_a:
                    score += 10.0

        if cash > 0:
            score += 5.0
            # Preferir valoración conservadora a igualdad de condiciones
            score -= (cash * 0.001)

        return score

    if isinstance(box_or_boxes, list):
        if not box_or_boxes:
            return None
        return max(box_or_boxes, key=_score_single)
    elif isinstance(box_or_boxes, dict):
        return _score_single(box_or_boxes)
    return 0.0


# ---- Sincronización del espejo CeX (4A.2): programada por la última sincronización COMPLETA guardada en la BD ----
# Política (6 h / 12 h, sin más peticiones que antes): una sincronización completa (15 consultas) cada 12 h contadas
# desde el fin de la anterior completa, no desde el arranque del contenedor; ningún reinicio la adelanta ni la
# retrasa. Si alguna consulta falla, la completa queda «partial» (o «error» si fallan todas): se guardan las fichas
# de las consultas correctas, no se purga nada y 6 h después se reintentan UNA vez solo las fallidas; luego, la
# completa siguiente a las 12 h. Peor caso (CeX caído): 15 consultas cada 6 h, como el temporizador anterior.
# Concesión en la BD (una sola sincronización a la vez entre los cuatro contenedores) y ninguna transacción abierta
# durante la red. Antes (hasta 4A.1): intento en cada arranque de cualquier servicio (bloqueo por fichero) y cada 6 h
# desde el arranque de wallapop-sniper, con «al día» = cualquier ficha escrita en las últimas 12 h, aunque fuera parcial.
CEX_SYNC_INTERVAL_S = 12 * 3600.0
CEX_SYNC_RETRY_S = 6 * 3600.0
CEX_SYNC_LEASE_S = 15 * 60.0
CEX_SYNC_CHECK_S = 300.0
CEX_PURGE_DAYS = 7
_cex_sync_last_check = 0.0
_cex_sync_running = threading.Lock()

CEX_SYNC_RUNS_SQL = """CREATE TABLE IF NOT EXISTS cex_sync_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner TEXT,
    mode TEXT,
    status TEXT NOT NULL,
    started_at REAL NOT NULL,
    heartbeat_at REAL,
    finished_at REAL,
    duration_s REAL,
    queries_total INTEGER,
    queries_ok INTEGER,
    queries_failed INTEGER,
    failed_queries TEXT,
    rows_written INTEGER,
    mirror_rows INTEGER,
    purged INTEGER,
    error TEXT
)"""


def ensure_cex_sync_table(conn):
    conn.execute(CEX_SYNC_RUNS_SQL)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_cex_sync_runs ON cex_sync_runs(status, finished_at)")
    conn.commit()


def ensure_cex_price_sources(conn):
    """6C.3, aditiva e idempotente: de qué campo de Algolia salió cada precio del espejo. El código anterior escribe por
    nombre de columna y las ignora (quedan a NULL hasta la siguiente sincronización con este código)."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(cex_catalog_mirror)")}
    for col in ("cash_src", "voucher_src"):
        if cols and col not in cols:
            try:
                conn.execute(f"ALTER TABLE cex_catalog_mirror ADD COLUMN {col} TEXT")
            except sqlite3.OperationalError as e:
                if "duplicate column" not in str(e):  # otro contenedor la añadió a la vez
                    raise


# Campos de Algolia por orden de preferencia: vale el primero con valor (0 y ausente pasan al siguiente)
CEX_CASH_FIELDS = ("cashPriceCalculated", "cashBuyPrice", "cashPrice")
CEX_VOUCHER_FIELDS = ("exchangePriceCalculated", "exchangePrice")


def _cex_price_and_source(h, fields):
    """(precio, campo de Algolia del que sale) o (0.0, None) si ningún campo trae valor."""
    for f in fields:
        if h.get(f):
            return float(h[f]), f
    return 0.0, None


def _last_cex_ok(conn):
    """Fin de la última sincronización correcta (epoch). Sin registro (primer arranque con 4A.2): la ficha más
    reciente del espejo si hay al menos 100, para no repetir la sincronización que ya hizo 4A.1."""
    row = conn.execute("SELECT MAX(finished_at) FROM cex_sync_runs WHERE status = 'ok'").fetchone()
    if row and row[0]:
        return float(row[0])
    if conn.execute("SELECT COUNT(*) FROM cex_sync_runs").fetchone()[0]:
        return None
    try:
        n, last = conn.execute("SELECT COUNT(*), MAX(last_synced) FROM cex_catalog_mirror").fetchone()
        if n >= 100 and last:
            return datetime.strptime(last, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp()
    except (sqlite3.OperationalError, ValueError, TypeError):
        pass
    return None


def cex_sync_plan(conn, now=None, master_queries=None):
    """¿Toca sincronizar? Devuelve (modo, consultas): ('full', todas), ('retry', fallidas) o (None, []).
    El ciclo se ancla en la última completa terminada: completa a +12 h; si no fue correcta, un reintento de las
    consultas fallidas a +6 h (solo uno por ciclo)."""
    now = time.time() if now is None else float(now)
    queries = list(master_queries if master_queries is not None else CEX_MASTER_QUERIES)
    full = conn.execute("SELECT id, status, finished_at, failed_queries FROM cex_sync_runs "
                        "WHERE mode = 'full' AND status != 'running' ORDER BY id DESC LIMIT 1").fetchone()
    if not full:
        last_ok = _last_cex_ok(conn)  # primer arranque con 4A.2: el espejo que dejó 4A.1
        return ("full", queries) if last_ok is None or now - last_ok >= CEX_SYNC_INTERVAL_S else (None, [])
    full_id, status, end, failed = full
    end = float(end or 0.0)
    if now - end >= CEX_SYNC_INTERVAL_S:
        return "full", queries
    if status == "ok" or now - end < CEX_SYNC_RETRY_S:
        return None, []
    if conn.execute("SELECT 1 FROM cex_sync_runs WHERE mode = 'retry' AND id > ?", (full_id,)).fetchone():
        return None, []  # ya hubo reintento en este ciclo
    try:
        failed = [q for q in json.loads(failed or "[]") if q in queries]
    except ValueError:
        failed = []
    return "retry", (failed or queries)


def _begin_cex_sync(conn, owner, mode, n_queries, now):
    """Concesión en la BD: None si otra sincronización sigue viva. Una abandonada (sin latido) se cierra como error."""
    with _outbox.atomic(conn):
        conn.execute("UPDATE cex_sync_runs SET status = 'error', error = 'abandonada', finished_at = ? "
                     "WHERE status = 'running' AND heartbeat_at < ?", (now, now - CEX_SYNC_LEASE_S))
        if conn.execute("SELECT 1 FROM cex_sync_runs WHERE status = 'running'").fetchone():
            return None
        cur = conn.execute("INSERT INTO cex_sync_runs (owner, mode, status, started_at, heartbeat_at, queries_total)"
                           " VALUES (?, ?, 'running', ?, ?, ?)", (owner, mode, now, now, n_queries))
        return cur.lastrowid


# 6C.5: muestra cruda de los resultados de CeX (apagada por defecto). `_normalize_algolia_hit` y la sincronización solo
# guardan el campo elegido de cada precio; para entender las 50 fichas de PS5 con efectivo = vale = 0,8 × venta hace
# falta ver qué campos de precio trae de verdad el resultado. `config.json -> cex_raw_sample.enabled: true` guarda, en
# cada sincronización completa y sin peticiones nuevas, los campos de precio de los primeros resultados de unas pocas
# consultas maestras (una fila por consulta, que se sustituye en cada sincronización).
CEX_RAW_SAMPLE_DEFAULT_QUERIES = ("PlayStation 5 Consola", "Nintendo Switch Consola")
_CEX_RAW_KEY_RE = re.compile(r"cash|exchange|sell|buy|price|calc|stock|boxid|boxname|categor", re.I)


def cex_raw_sample_settings(config):
    """None si está apagada (solo `enabled: true` la enciende); si no, {'queries': [...], 'max_hits': 1..5}."""
    raw = (config or {}).get("cex_raw_sample")
    if not isinstance(raw, dict) or raw.get("enabled") is not True:
        return None
    queries = raw.get("queries")
    if not (isinstance(queries, list) and queries and all(isinstance(q, str) and q.strip() for q in queries)):
        queries = list(CEX_RAW_SAMPLE_DEFAULT_QUERIES)
    try:
        max_hits = int(raw.get("max_hits", 3))
    except (TypeError, ValueError):
        max_hits = 3
    return {"queries": [q.strip() for q in queries][:5], "max_hits": max(1, min(5, max_hits))}


def _cex_raw_sample(hits, max_hits):
    """Solo los campos de precio, existencias y nombre de los primeros resultados; valores escalares o recortados."""
    kept = []
    for h in hits[:max_hits]:
        if not isinstance(h, dict):
            continue
        row = {}
        for k, v in h.items():
            if not (isinstance(k, str) and _CEX_RAW_KEY_RE.search(k)):
                continue
            row[k] = v if v is None or isinstance(v, (bool, int, float)) else (
                str(v)[:120] if isinstance(v, str) else json.dumps(v, ensure_ascii=False, default=str)[:200])
        kept.append(row)
    names = sorted({k for h in hits[:max_hits] if isinstance(h, dict) for k in h if isinstance(k, str)})
    return {"total": len(hits), "keys": names, "hits": kept}


def _save_cex_raw_samples(conn, sink):
    conn.execute("CREATE TABLE IF NOT EXISTS cex_raw_samples (query TEXT PRIMARY KEY, fetched_at REAL, "
                 "total_hits INTEGER, keys_json TEXT, hits_json TEXT)")
    now = time.time()
    for q, sample in sink.items():
        conn.execute("INSERT OR REPLACE INTO cex_raw_samples (query, fetched_at, total_hits, keys_json, hits_json) "
                     "VALUES (?, ?, ?, ?, ?)",
                     (q, now, int(sample.get("total") or 0), json.dumps(sample.get("keys") or [], ensure_ascii=False),
                      json.dumps(sample.get("hits") or [], ensure_ascii=False)))
    conn.commit()


def _fetch_cex_master_query(q, raw_sink=None, raw_max=3):
    """Una consulta maestra a Algolia (red, sin BD). Devuelve (filas, error o ''); fila: box_id, nombre, categoría,
    efectivo, vale, venta, campo del efectivo y campo del vale (6C.3)."""
    url = "https://search.webuy.io/1/indexes/prod_cex_es/query"
    headers = {"Content-Type": "application/json", "Accept": "application/json",
               "Origin": "https://es.webuy.com", "Referer": "https://es.webuy.com/"}
    proxies = {"http": PROXY_URL, "https": PROXY_URL} if PROXY_URL else None
    try:
        r = cex_client.post(url, json={"query": q, "hitsPerPage": 50}, headers=headers, proxies=proxies, timeout=12)
    except Exception as e:
        return None, f"{type(e).__name__}"
    if r.status_code != 200:
        return None, f"HTTP {r.status_code}"
    try:
        hits = r.json().get("hits", [])
    except Exception as e:
        return None, f"JSON {type(e).__name__}"
    if raw_sink is not None:
        try:
            raw_sink[q] = _cex_raw_sample(hits, raw_max)
        except Exception:  # la muestra nunca afecta a la consulta
            pass
    rows = []
    for h in hits:
        box_id = str(h.get("boxId") or "").strip()
        if not box_id:
            continue
        cash, cash_src = _cex_price_and_source(h, CEX_CASH_FIELDS)
        voucher, voucher_src = _cex_price_and_source(h, CEX_VOUCHER_FIELDS)
        sell = float(h.get("sellPrice") or 0.0)
        if cash <= 0 and sell <= 0:
            continue
        rows.append((box_id, str(h.get("boxName") or "").strip(), str(h.get("categoryFriendlyName") or "").strip(),
                     cash, voucher, sell, cash_src, voucher_src))
    return rows, ""


def sync_cex_catalog_mirror(conn=None, force=False, master_queries=None, owner=None) -> int:
    """
    Sincroniza el espejo local de fichas CeX España (cex_catalog_mirror) si toca según cex_sync_plan (o siempre con
    force=True). Registra cada ejecución en cex_sync_runs (modo, estado, duración, consultas correctas y fallidas,
    fichas). Conserva el espejo anterior ante errores o resultados parciales (solo purga tras una completa).
    Devuelve el número de fichas escritas (0 si no tocaba o si otra sincronización está en curso).
    """
    should_close = conn is None
    conn = conn or get_db()
    owner = owner or f"cex:{socket.gethostname()}:{os.getpid()}"
    try:
        ensure_cex_sync_table(conn)
        ensure_cex_price_sources(conn)
        all_queries = list(master_queries if master_queries is not None else CEX_MASTER_QUERIES)
        mode, queries = ("full", all_queries) if force else cex_sync_plan(conn, master_queries=all_queries)
        if not mode:
            return 0
        t0 = time.time()
        run_id = _begin_cex_sync(conn, owner, mode, len(queries), t0)
        if run_id is None:
            return 0
        fetched, failed = {}, {}
        raw_cfg, raw_sink = None, {}
        if master_queries is None:
            try:
                raw_cfg = cex_raw_sample_settings(load_config())
            except Exception:
                raw_cfg = None
        for q in queries:  # red, sin transacción abierta
            if raw_cfg and q in raw_cfg["queries"]:
                rows, err = _fetch_cex_master_query(q, raw_sink, raw_cfg["max_hits"])
            else:
                rows, err = _fetch_cex_master_query(q)
            if rows is None:
                failed[q] = err
                print(f"[CEX SYNC] '{q}': fallo ({err}); se conserva lo anterior")
            else:
                fetched[q] = rows
            conn.execute("UPDATE cex_sync_runs SET heartbeat_at = ? WHERE id = ?", (time.time(), run_id))
            conn.commit()
        if raw_sink:
            try:
                _save_cex_raw_samples(conn, raw_sink)
            except Exception as e:  # nunca afecta a la sincronización
                print(f"[CEX SYNC] muestra cruda: {type(e).__name__}: {e}")
        expansion_rows = []  # 6B.3: ampliación selectiva del catálogo, solo en completas y apagada por defecto
        if mode == "full" and master_queries is None:
            try:
                import catalog_intel
                expansion_rows = catalog_intel.run_expansion(conn, load_config(), _fetch_cex_master_query,
                                                             exclude=queries)
            except Exception as e:  # nunca afecta a la sincronización maestra
                print(f"[CEX SYNC] ampliación: {type(e).__name__}: {e}")
        written, purged = 0, 0
        status = "ok" if not failed else ("partial" if (fetched or mode == "retry") else "error")
        # (un reintento solo pide las fallidas: si vuelve a fallar sigue siendo parcial; si acierta, cierra el ciclo)
        now = time.time()
        with _outbox.atomic(conn):
            for rows in list(fetched.values()) + [expansion_rows]:
                for row in rows:
                    conn.execute("INSERT OR REPLACE INTO cex_catalog_mirror (box_id, box_name, category_name, "
                                 "cash_price, voucher_price, sell_price, cash_src, voucher_src, last_synced) "
                                 "VALUES (?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)", row)
                    written += 1
            if status == "ok" and mode == "full":
                purged = conn.execute("DELETE FROM cex_catalog_mirror WHERE last_synced < datetime('now', ?)",
                                      (f"-{CEX_PURGE_DAYS} days",)).rowcount
            total = conn.execute("SELECT COUNT(*) FROM cex_catalog_mirror").fetchone()[0]
            conn.execute("UPDATE cex_sync_runs SET status = ?, finished_at = ?, heartbeat_at = ?, duration_s = ?, "
                         "queries_ok = ?, queries_failed = ?, failed_queries = ?, rows_written = ?, mirror_rows = ?, "
                         "purged = ?, error = ? WHERE id = ?",
                         (status, now, now, round(now - t0, 2), len(fetched), len(failed),
                          json.dumps(sorted(failed), ensure_ascii=False), written, total, purged,
                          "; ".join(f"{q}: {e}" for q, e in sorted(failed.items()))[:400] or None, run_id))
        print(f"[CEX SYNC] {mode} {status}: {len(fetched)}/{len(queries)} consultas, {written} fichas escritas, "
              f"{purged} purgadas, espejo {total} fichas, {now - t0:.1f} s")
        try:
            from logger import log_metric
            log_metric("cex_sync", service="core_engine", mode=mode, status=status, queries_ok=len(fetched),
                       queries_failed=len(failed), rows=written, mirror_rows=total, duration_s=round(now - t0, 2))
        except Exception:
            pass
        return written
    except Exception as e:
        print(f"[WARN] sync_cex_catalog_mirror: {type(e).__name__}: {e}")
        return 0
    finally:
        if should_close:
            try:
                conn.close()
            except Exception:
                pass


def maybe_sync_cex_mirror(conn, *, now=None):
    """Desde el bucle de wallapop-sniper (como mucho cada 5 min): si toca según la BD, lanza la sincronización en un
    hilo con su propia conexión. Ni el arranque ni un reinicio la provocan por sí solos."""
    global _cex_sync_last_check
    now = time.time() if now is None else float(now)
    if now - _cex_sync_last_check < CEX_SYNC_CHECK_S:
        return False
    _cex_sync_last_check = now
    try:
        ensure_cex_sync_table(conn)
        mode, _q = cex_sync_plan(conn, now=now)
    except Exception as e:  # nunca tumba el escáner
        print(f"[CEX SYNC] comprobación: {type(e).__name__}: {e}")
        return False
    if not mode or not _cex_sync_running.acquire(blocking=False):
        return False

    def _bg():
        try:
            sync_cex_catalog_mirror(None)
        finally:
            _cex_sync_running.release()

    threading.Thread(target=_bg, name="cex-sync", daemon=True).start()
    return True


def cex_sync_health(conn, now=None):
    """Antigüedad del espejo y de la última sincronización correcta, último resultado y fallos seguidos."""
    now = time.time() if now is None else float(now)
    try:
        last_ok = _last_cex_ok(conn)
        last = conn.execute("SELECT status, finished_at, queries_ok, queries_total, rows_written, mirror_rows, "
                            "duration_s, error FROM cex_sync_runs WHERE status != 'running' ORDER BY id DESC LIMIT 1"
                            ).fetchone()
        fails = 0
        for (st,) in conn.execute("SELECT status FROM cex_sync_runs WHERE status != 'running' ORDER BY id DESC "
                                  "LIMIT 10").fetchall():
            if st == "ok":
                break
            fails += 1
        n, newest = conn.execute("SELECT COUNT(*), MAX(last_synced) FROM cex_catalog_mirror").fetchone()
        fresh = conn.execute("SELECT COUNT(*) FROM cex_catalog_mirror WHERE last_synced >= datetime('now', ?)",
                             (f"-{int(CEX_MIRROR_MAX_AGE_HOURS)} hours",)).fetchone()[0]
    except sqlite3.OperationalError:
        return {}
    out = {"last_ok_age_h": round((now - last_ok) / 3600.0, 1) if last_ok else None, "consecutive_failures": fails,
           "mirror_rows": n, "mirror_fresh_rows": fresh, "newest_row": newest}
    if last:
        out.update(last_status=last[0], last_finished_age_h=round((now - (last[1] or now)) / 3600.0, 1),
                   last_queries=f"{last[2]}/{last[3]}", last_rows=last[4], last_duration_s=last[6], last_error=last[7])
    mode, _q = cex_sync_plan(conn, now=now)
    out["due"] = mode
    return out


CEX_MIRROR_MAX_AGE_HOURS = 36
CEX_QUERY_HITS_TTL_HOURS = 24
CEX_QUERY_HITS_NEGATIVE_TTL_HOURS = 6
_CEX_SQL_STOP_WORDS = {
    "de", "la", "el", "los", "las", "un", "una", "uno", "del", "con", "sin", "para", "por", "en",
    "consola", "tarjeta", "grafica", "videojuego", "reproductor", "volante", "portatil", "ordenador",
    "cargador", "funda", "cables", "caja",
    # A12-06: la generación la compara _camera_generation; exigir «mark» en el nombre perdía «Canon PowerShot G7X II»
    "mark", "mk",
}


def _mirror_candidates(conn, clean_q):
    """
    Fichas del espejo local (cex_catalog_mirror) que contienen los tokens de la consulta
    (AND; si no hay ninguna, los 2 tokens más largos). Solo filas sincronizadas en las últimas
    36 h. Devuelve dicts normalizados SIN filtrar por contexto del anuncio (eso se hace en cada llamada).
    """
    if not conn or not clean_q:
        return []
    q_norm = _normalize_cex_text(clean_q)
    q_tokens = [w for w in re.split(r"[^\w]+", q_norm) if len(w) >= 2 and w not in _CEX_SQL_STOP_WORDS]
    if not q_tokens:
        return []
    tokens = [w for w in re.split(r"[^\w]+", q_norm) if len(w) >= 3 and w not in _CEX_SQL_STOP_WORDS]
    if not tokens:
        tokens = q_tokens

    def _run(toks):
        where = " AND ".join("box_name LIKE ?" for _ in toks)
        return conn.execute(
            f"""SELECT box_id, box_name, category_name, cash_price, voucher_price, sell_price
                FROM cex_catalog_mirror
                WHERE cash_price > 0 AND sell_price > 0
                  AND last_synced >= datetime('now', '-{int(CEX_MIRROR_MAX_AGE_HOURS)} hours')
                  AND ({where})""",
            [f"%{w}%" for w in toks]
        ).fetchall()

    try:
        rows = _run(tokens)
        if not rows and len(tokens) > 1:
            rows = _run(sorted(tokens, key=len, reverse=True)[:2])
    except Exception as e:
        print(f"[DEBUG] _mirror_candidates error: {e}")
        return []
    return [
        {
            "box_name": r[1], "category": r[2] or "", "cash": float(r[3]), "voucher": float(r[4] or 0.0),
            "sell": float(r[5]), "box_id": str(r[0] or ""), "from_cache": True, "from_mirror": True
        }
        for r in rows
    ]


def _normalize_algolia_hit(h):
    cash, cash_src = _cex_price_and_source(h, CEX_CASH_FIELDS)
    voucher, voucher_src = _cex_price_and_source(h, CEX_VOUCHER_FIELDS)
    return {
        "box_name": str(h.get("boxName") or ""),
        "category": str(h.get("categoryFriendlyName") or ""),
        "cash": cash,
        "voucher": voucher,
        "cash_src": cash_src,
        "voucher_src": voucher_src,
        "sell": float(h.get("sellPrice") or 0),
        "box_id": str(h.get("boxId") or ""),
        "in_stock_online": bool(h.get("inStockOnline")),
    }


def _algolia_hits_cached(conn, clean_q):
    """
    Hits crudos normalizados de Algolia para la consulta, cacheados en cex_query_hits
    (24 h con hits, 6 h si la respuesta fue vacía = caché negativa). El contexto del anuncio NO
    forma parte de la clave. Los errores de red/HTTP devuelven None y no se cachean.
    """
    key = (clean_q or "").lower().strip()
    if conn:
        try:
            row = conn.execute(
                f"""SELECT hits_json FROM cex_query_hits
                    WHERE query = ? AND fetched_at >= datetime('now',
                        CASE WHEN hits_json = '[]' THEN '-{int(CEX_QUERY_HITS_NEGATIVE_TTL_HOURS)} hours'
                             ELSE '-{int(CEX_QUERY_HITS_TTL_HOURS)} hours' END)""",
                (key,)
            ).fetchone()
            if row:
                hits = json.loads(row[0])
                for h in hits:
                    h["from_cache"] = True
                return hits
        except Exception:
            pass

    url = "https://search.webuy.io/1/indexes/prod_cex_es/query"
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "Origin": "https://es.webuy.com",
        "Referer": "https://es.webuy.com/"
    }
    proxies = {"http": PROXY_URL, "https": PROXY_URL} if PROXY_URL else None
    try:
        r = cex_client.post(
            url,
            json={"query": clean_q, "hitsPerPage": 18},
            headers=headers,
            proxies=proxies,
            timeout=10
        )
        if r.status_code != 200:
            return None
        hits = [_normalize_algolia_hit(h) for h in r.json().get("hits", [])]
    except Exception:
        return None

    if conn:
        try:
            conn.execute(
                "INSERT OR REPLACE INTO cex_query_hits (query, hits_json, fetched_at) VALUES (?, ?, CURRENT_TIMESTAMP)",
                (key, json.dumps(hits, ensure_ascii=False))
            )
            conn.commit()
        except Exception:
            pass
    return hits


def _pick_cex_boxes(
    candidates, clean_q, radar_id, target, full_ctx, includes_box, includes_lens,
    reference_price=0, return_all_variants=False, filter_accessories=True
):
    """Filtra y puntúa en memoria (cada llamada, con el contexto real del anuncio)."""
    q_wants_accessory = any(ak in clean_q.lower() for ak in ACCESSORY_KEYWORDS_CEX) and radar_id != "simracing_wheels"
    valid = []
    for b in candidates:
        if b["cash"] <= 0 or b["sell"] <= 0:
            continue
        if filter_accessories and not q_wants_accessory and radar_id != "simracing_wheels":
            bname_without_sin = re.sub(r"sin\s+(cargador|caja|lapiz|manual|dock|lector)", "", b["box_name"].lower())
            if any(ak in bname_without_sin for ak in ACCESSORY_KEYWORDS_CEX) and "accesorio" in b["category"].lower():
                continue
            if reference_price >= 30 and b["sell"] < 25:
                continue
        if not _box_matches_query_and_radar(
            b["box_name"], b["category"], clean_q, target=target, context_text=full_ctx, includes_lens=includes_lens
        ):
            continue
        valid.append(dict(b))
    if not valid:
        return None
    if return_all_variants:
        valid.sort(
            key=lambda b: _score_cex_candidate(b, clean_q, radar_id=radar_id, full_ctx=full_ctx, includes_box=includes_box),
            reverse=True
        )
        return valid[:8]
    return _score_cex_candidate(valid, clean_q, radar_id=radar_id, full_ctx=full_ctx, includes_box=includes_box) or valid[0]


def lookup_cex_catalog_mirror(
    conn, clean_q, target=None, title_context="", desc_context="",
    includes_box=False, includes_lens=True, return_all_variants=False,
    radar_id=""
):
    """
    Busca en el espejo local SQLite (solo filas de las últimas 36 h) con latencia <1ms.
    Devuelve dict con la mejor ficha de CeX (o list si return_all_variants=True), o None si no hay match.
    """
    if not conn or not clean_q:
        return None
    try:
        rid = (target or {}).get("id", "") if isinstance(target, dict) else (radar_id or "generic")
        t = target if target is not None else ({"id": rid} if rid else None)
        full_ctx = f"{title_context} {desc_context}".strip()
        return _pick_cex_boxes(
            _mirror_candidates(conn, clean_q), clean_q, rid, t, full_ctx, includes_box, includes_lens,
            return_all_variants=return_all_variants, filter_accessories=False
        )
    except Exception as e:
        print(f"[DEBUG] lookup_cex_catalog_mirror error: {e}")
        return None


def fetch_cex_live(
    conn, search_query, reference_price=0, return_all_variants=False,
    target=None, title_context="", desc_context="", includes_box=False, includes_lens=True,
    radar_id=""
):
    """
    Único camino de consulta a CeX: espejo local fresco (36 h) y, si no hay ficha válida, hits de Algolia
    cacheados por consulta (24 h; 6 h si vacíos). La ficha se elige en cada llamada con el contexto
    del anuncio; ya no se lee ni escribe cex_cache.
    """
    if not search_query:
        return None

    if target is None and radar_id:
        target = {"id": radar_id}
    clean_q = re.sub(r"\(.*?\)", "", search_query).strip()
    if (target or {}).get("id") == "simracing_wheels" or any(w in clean_q.lower() for w in ("g29", "g920", "g923", "t300")):
        clean_q = re.sub(r"\b(volante|pedales|y|con)\b", "", clean_q, flags=re.IGNORECASE)
        clean_q = re.sub(r"\s+", " ", clean_q).strip()
    if not clean_q:
        return None

    rid = (target or {}).get("id", "generic") if isinstance(target, dict) else (radar_id or "generic")
    full_ctx = f"{title_context} {desc_context}".strip()
    pick_args = dict(
        clean_q=clean_q, radar_id=rid, target=target, full_ctx=full_ctx, includes_box=includes_box,
        includes_lens=includes_lens, reference_price=reference_price, return_all_variants=return_all_variants
    )

    if conn:
        res = _pick_cex_boxes(_mirror_candidates(conn, clean_q), **pick_args)
        if res:
            return res

    hits = _algolia_hits_cached(conn, clean_q)
    if not hits:
        return None
    from_cache = bool(hits[0].get("from_cache"))
    res = _pick_cex_boxes(hits, **pick_args)
    if isinstance(res, dict):
        res["from_cache"] = from_cache
    elif isinstance(res, list):
        for b in res:
            b["from_cache"] = from_cache
    return res


def get_cex_Cached_or_live(
    conn, search_query, reference_price=0, return_all_variants=False,
    target=None, title_context="", desc_context="", includes_box=False, includes_lens=True,
    radar_id=""
):
    """Alias retrocompatible de fetch_cex_live (acepta radar_id)."""
    return fetch_cex_live(
        conn, search_query, reference_price=reference_price, return_all_variants=return_all_variants,
        target=target, title_context=title_context, desc_context=desc_context,
        includes_box=includes_box, includes_lens=includes_lens, radar_id=radar_id
    )


get_cex_cached_or_live = get_cex_Cached_or_live


# ==================== EXTRAS DE LOTE (F0.1) ====================
# Un lote «consola + juegos/accesorios» se valora como la consola (ficha principal) más los extras que
# la IA lista en `bundled_games_queries`. Los extras tienen su propio contexto de búsqueda: NO usan las
# reglas del radar de consola (que rechazan juegos y accesorios) ni una lista de categorías por
# subcadena (que admitía «Switch Consolas» como extra de un juego). Solo cuentan fichas CeX de las
# categorías exactas «<plataforma> Juegos» o «<plataforma> Accesorios».

BUNDLE_MAX_EXTRAS = 4  # mismo límite en el prompt de visión, en su parser y aquí

# 6A: plataformas, compatibilidades y accesorios incluidos viven en bundle_engine (fuente única, mismos valores).
from bundle_engine import (RADAR_EXTRAS_PLATFORM, EXTRAS_COMPATIBLE_PLATFORMS, EXTRAS_INCLUDED_WITH_CONSOLE,  # noqa: E402
                           purge_shadow_evaluations,
                           PLATFORM_PATTERNS as _EXTRAS_PLATFORM_PATTERNS)
_EXTRAS_PLATFORM_WORDS = re.compile(
    r"\b(?:new|nintendo|switch ?2|switch|[23]ds|n?dsi?|ds lite|lite|xl|ll|game ?boy|gba|gbc|advance|colou?r|"
    r"sp|ps ?vita|vita|psp|ps ?5|playstation ?5|playstation|game ?cube|ngc|oled)\b"
)
_EXTRAS_GENERIC_WORDS = frozenset((
    "juego", "juegos", "videojuego", "videojuegos", "game", "games", "cartucho", "cartuchos", "tarjeta",
    "original", "originales", "oficial", "pal", "esp", "espana", "espanol", "español", "eur", "version", "edicion",
    "de", "del", "la", "el", "los", "las", "y", "e", "con", "sin", "para", "en", "un", "una", "unos", "unas",
    "completo", "completa", "caja", "manual", "precintado", "nuevo", "nueva", "usado", "usada", "fisico", "fisica",
    "extra", "extras", "incluido", "incluida", "incluye", "varios", "otros", "otro", "lote", "pack", "and", "the",
    "of", "for", "with", "sony", "edition",
))
# Accesorios genéricos: por sí solos no identifican una ficha.
_EXTRAS_ACCESSORY_WORDS = frozenset((
    "mando", "mandos", "controller", "control", "funda", "fundas", "estuche", "bolsa", "cargador", "cable",
    "cables", "lapiz", "stylus", "puntero", "dock", "base", "soporte", "carcasa", "protector", "protectores",
    "cristal", "pantalla", "grip", "tarjeta", "memoria", "micro", "sd", "auriculares", "correa", "bateria",
    "case", "cover", "inalambrico",
))
# Accesorios con nombre propio: sí identifican una ficha.
_EXTRAS_NAMED_ACCESSORIES = (
    ("joy con", r"\bjoy ?cons?\b"),
    ("dualsense", r"\bdual ?sense\b"),
    ("pro controller", r"\bpro controller\b|\bmando pro\b"),
    ("amiibo", r"\bamiibo\b"),
)
_EXTRAS_QTY_RE = re.compile(r"\b(\d)\s*x\b|\bx\s*(\d)\b|\b(\d)\s*(?:unidades|uds?)\b")


def _cex_category_parts(category):
    """('3ds', 'juegos') para '3DS Juegos'; (None, None) si no sigue el patrón «<plataforma> <tipo>»."""
    m = re.match(r"^(.*?)\s+(consolas|juegos|accesorios)$", _normalize_cex_text(category or ""))
    return (m.group(1), m.group(2)) if m else (None, None)


def _extras_platform_in_text(text):
    t = _normalize_cex_text(text or "")
    for plat, pat in _EXTRAS_PLATFORM_PATTERNS:
        if re.search(pat, t):
            return plat
    return None


def _extras_main_platform(main_box=None, radar_id="", model_text=""):
    """Plataforma de la consola del lote: categoría de la ficha principal, radar o texto del modelo."""
    plat, kind = _cex_category_parts((main_box or {}).get("category", ""))
    if plat and kind == "consolas":
        return plat
    if radar_id in RADAR_EXTRAS_PLATFORM:
        return RADAR_EXTRAS_PLATFORM[radar_id]
    return _extras_platform_in_text(f"{(main_box or {}).get('box_name', '')} {model_text}")


def _parse_extra_query(query):
    """Descompone la consulta de un extra: plataforma explícita, cantidad, tokens de título y accesorio."""
    q = _normalize_cex_text(query)
    qty = 1
    m = _EXTRAS_QTY_RE.search(q)
    if m:
        qty = max(1, min(int(next(g for g in m.groups() if g)), BUNDLE_MAX_EXTRAS))
        q = _EXTRAS_QTY_RE.sub(" ", q)
    named = [name for name, pat in _EXTRAS_NAMED_ACCESSORIES if re.search(pat, q)]
    for _, pat in _EXTRAS_NAMED_ACCESSORIES:
        q = re.sub(pat, " ", q)
    platform = _extras_platform_in_text(q)
    rest = _EXTRAS_PLATFORM_WORDS.sub(" ", q)
    words = [w for w in re.split(r"[^\w]+", rest) if w]
    accessory_words = [w for w in words if w in _EXTRAS_ACCESSORY_WORDS]
    title = [w for w in words if w not in _EXTRAS_GENERIC_WORDS and w not in _EXTRAS_ACCESSORY_WORDS]
    # Con una sola palabra de título se exige el nombre exacto (la plataforma puede ser parte del título:
    # «Nintendo Switch Sports»); con dos o más, todas deben aparecer en la ficha.
    exact = not named and len([t for t in title if not t.isdigit()]) == 1 and len(title) == 1
    return {
        "norm": " ".join(sorted(set(title)) + sorted(named)), "platform": platform, "qty": qty,
        "title_tokens": title, "named_accessories": named, "exact": exact,
        "full_title": _extras_base_name(" ".join(named + [q])) if exact else "",
        "is_accessory": bool(named or accessory_words), "accessory_words": accessory_words + named,
    }


def _extras_base_name(text):
    """Nombre comparable de una ficha o consulta: sin estado tras la coma, paréntesis ni palabras genéricas."""
    t = _normalize_cex_text(text).split(",")[0]
    t = re.sub(r"\(.*?\)", " ", t)
    return " ".join(w for w in re.split(r"[^\w]+", t) if w and w not in _EXTRAS_GENERIC_WORDS)


def _extra_query_is_generic(parsed):
    """Sin título identificable: solo accesorios genéricos, solo números o nada («funda», «2 juegos»)."""
    if parsed["named_accessories"]:
        return False
    return not any(not t.isdigit() for t in parsed["title_tokens"])


def _extra_box_matches(parsed, box, allowed_platforms):
    """La ficha es un juego/accesorio de una plataforma admitida y su nombre corresponde a la consulta."""
    plat, kind = _cex_category_parts(box.get("category", ""))
    if kind not in ("juegos", "accesorios") or plat not in allowed_platforms:
        return False
    if parsed["is_accessory"] and not parsed["title_tokens"] and kind != "accesorios":
        return False
    bname = _normalize_cex_text(box.get("box_name", ""))
    if re.search(r"\bconsolas?\b|\bconsole\b", bname):
        return False
    if parsed["exact"]:
        return _extras_base_name(bname) == parsed["full_title"]
    for tok in parsed["title_tokens"]:
        if not re.search(rf"\b{re.escape(tok)}\b", bname):
            return False
    for _, pat in _EXTRAS_NAMED_ACCESSORIES:
        if re.search(pat, " ".join(parsed["named_accessories"])) and not re.search(pat, bname):
            return False
    # Generaciones y variantes: los números del título deben coincidir exactamente (Mario Kart 7 ≠ 8).
    b_nums = set(re.findall(r"\b\d+\b", _EXTRAS_PLATFORM_WORDS.sub(" ", bname)))
    q_nums = {t for t in parsed["title_tokens"] if t.isdigit()}
    if b_nums != q_nums:
        return False
    return True


def _extra_box_rank(parsed, box):
    """Valoración prudente: primero las fichas cuyo nombre es exactamente el de la consulta y, entre las
    válidas, el efectivo más bajo (con caja/sin caja, o varios títulos posibles de una misma saga)."""
    base = _EXTRAS_PLATFORM_WORDS.sub(" ", _extras_base_name(box.get("box_name", "")))
    exact_title = [w for w in re.split(r"[^\w]+", base) if w] == parsed["title_tokens"]
    return (0 if exact_title else 1, float(box.get("cash", 0.0) or 0.0))


def evaluate_bundle_cex_bonus(conn, bundled_queries, target=None, main_box=None, model_text="",
                              radar_id="", hits_fetcher=None) -> dict:
    """
    Valora en CeX los extras (juegos y accesorios) que la IA detecta en un lote de consola.

    - Solo fichas de «<plataforma> Juegos/Accesorios»: un juego o accesorio nunca se valora como consola.
    - Plataformas admitidas: la que nombre la consulta o, si no nombra ninguna, la de la consola del lote
      y las que esta lee de serie (EXTRAS_COMPATIBLE_PLATFORMS). Sin plataforma conocida no se valora nada.
    - Se descartan consultas genéricas («2 juegos», «funda»), los accesorios que ya incluye la ficha
      principal, las consultas repetidas y las fichas ya contadas. Una consulta cuenta varias unidades
      solo si lo dice expresamente («2x», «x2», «2 unidades»).
    - Efectivo y vale se suman por separado; nunca se mezclan.

    Devuelve {'extra_cash', 'extra_voucher', 'matched_extras', 'skipped_extras', 'platform'}.
    `hits_fetcher(conn, query)` sustituye la caché de Algolia (tests y replay sin red).
    """
    result = {"extra_cash": 0.0, "extra_voucher": 0.0, "matched_extras": [], "skipped_extras": [], "platform": None}
    if not bundled_queries or not isinstance(bundled_queries, list):
        return result
    rid = (target or {}).get("id", "") if isinstance(target, dict) else (radar_id or "")
    main_platform = _extras_main_platform(main_box, rid, model_text)
    result["platform"] = main_platform
    main_name = _normalize_cex_text((main_box or {}).get("box_name", ""))
    main_name = re.sub(r"\bsin [a-z]+(?: [a-z]+)?", " ", main_name)
    included = set(EXTRAS_INCLUDED_WITH_CONSOLE.get(main_platform, ())) if "lite" not in main_name.split() else set()
    fetch_hits = hits_fetcher if hits_fetcher is not None else _algolia_hits_cached

    seen_queries, seen_boxes = set(), set()
    total_cash = total_voucher = 0.0
    queries = [str(q).strip() for q in bundled_queries if str(q).strip()][:BUNDLE_MAX_EXTRAS]
    for query in queries:
        def skip(reason):
            result["skipped_extras"].append({"query": query, "reason": reason})
        parsed = _parse_extra_query(query)
        if _extra_query_is_generic(parsed):
            skip("generic_query")
            continue
        if parsed["norm"] in seen_queries:
            skip("duplicate_query")
            continue
        seen_queries.add(parsed["norm"])
        if parsed["is_accessory"] and (
            any(a in included for a in parsed["named_accessories"])
            or any(re.search(rf"\b{re.escape(w)}\b", main_name) for w in parsed["accessory_words"])
        ):
            skip("included_with_console")
            continue
        if parsed["platform"]:
            allowed = {parsed["platform"]}
        elif main_platform:
            allowed = set(EXTRAS_COMPATIBLE_PLATFORMS.get(main_platform, (main_platform,)))
        else:
            skip("unknown_platform")
            continue
        search_q = " ".join(parsed["title_tokens"] + parsed["named_accessories"])
        def _valid(cands):
            return [b for b in cands if float(b.get("cash", 0) or 0) > 0 and _extra_box_matches(parsed, b, allowed)]
        try:
            # Como fetch_cex_live: primero el espejo local; la caché de Algolia solo si allí no hay ficha.
            valid = _valid(_mirror_candidates(conn, search_q) if conn else [])
            if not valid:
                valid = _valid([dict(h) for h in (fetch_hits(conn, search_q) or [])])
        except Exception as e:
            print(f"[WARN] Error valorando extra CeX '{query}': {e}")
            skip("lookup_error")
            continue
        if not valid:
            skip("no_cex_match")
            continue
        box = min(valid, key=lambda b: _extra_box_rank(parsed, b))
        box_key = box.get("box_id") or _normalize_cex_text(box.get("box_name", ""))
        if box_key in seen_boxes:
            skip("duplicate_box")
            continue
        seen_boxes.add(box_key)
        qty = parsed["qty"]
        cash = float(box.get("cash", 0.0) or 0.0)
        voucher = float(box.get("voucher", 0.0) or 0.0)
        total_cash += cash * qty
        total_voucher += voucher * qty
        result["matched_extras"].append({
            "query": query, "box_name": str(box.get("box_name") or query), "box_id": str(box.get("box_id") or ""),
            "category": str(box.get("category") or ""), "qty": qty, "cash": cash, "voucher": voucher,
            "sell": float(box.get("sell", 0.0) or 0.0),
        })
    result["extra_cash"] = round(total_cash, 2)
    result["extra_voucher"] = round(total_voucher, 2)
    return result


# ==================== DESCARGA Y PROCESADO DE IMÁGENES ====================

def _fetch_single_image(url, imp="safari260", proxies=None, http_client=None):
    if not url:
        return None
    try:
        if http_client is not None:
            resp = http_client.get(url, timeout=5)
        elif requests.get is not _ORIG_REQUESTS_GET:
            resp = requests.get(url, proxies=proxies, impersonate=imp, timeout=5)
        else:
            resp = image_client.get(url, kind="xhr", proxies=proxies, timeout=5)
        if resp.status_code == 200 and resp.content and len(resp.content) > 1500:
            return resp.content
    except Exception:
        pass
    return None


class CompressedImageBytes(bytes):
    """
    Subclase de bytes optimizada en memoria para tuberías de IA y almacenamiento (v5.2).
    Mantiene compatibilidad total con operaciones de bytes (len, write, BytesIO, index),
    soporta desempaquetado de tupla (bytes, mime_type) y expone metadatos/acceso dict.
    """
    mime_type = "image/jpeg"

    def __new__(cls, data: bytes, mime_type: str = "image/jpeg"):
        b = super().__new__(cls, data)
        b.mime_type = mime_type
        return b

    def __iter__(self):
        yield bytes(self)
        yield self.mime_type

    def __getitem__(self, key):
        if key == "mime_type":
            return self.mime_type
        if key in ("bytes", "data"):
            return bytes(self)
        return super().__getitem__(key)

    def get(self, key, default=None):
        if key == "mime_type":
            return self.mime_type
        if key in ("bytes", "data"):
            return bytes(self)
        return default


def compress_image_to_jpeg_640(img_bytes, max_dim=384, quality=76, max_side=None):
    """
    Redimensiona y comprime una imagen en memoria a un máximo de 384x384 JPEG Q=76 (TASK-04).
    En Gemini Vision, dimensiones <=384px consumen exactamente 1 tile = 258 tokens fijos.
    Fallback a los bytes originales si PIL falla.
    """
    if not img_bytes:
        return None
    effective_max = max_side if max_side is not None else max_dim
    try:
        with Image.open(io.BytesIO(img_bytes)) as img:
            try:
                img = ImageOps.exif_transpose(img)
            except Exception:
                pass
            img = img.convert("RGB")
            if img.width > effective_max or img.height > effective_max:
                img.thumbnail((effective_max, effective_max), Image.Resampling.LANCZOS)
            out = io.BytesIO()
            img.save(out, format="JPEG", quality=quality, optimize=True)
            return CompressedImageBytes(out.getvalue(), "image/jpeg")
    except Exception:
        if isinstance(img_bytes, bytes):
            return CompressedImageBytes(img_bytes, "image/jpeg")
        return img_bytes


def resolve_image_max_dim(config=None, is_lite=True, budget_status="OK") -> int:
    """Devuelve max_dim de imagen desde config['ai']['image_max_dim'] con fallback seguro."""
    if str(budget_status or "").upper() == "DEGRADED":
        return 384
    default_dim = 384 if is_lite else 512
    cfg = config if isinstance(config, dict) else load_raw_config()
    ai_cfg = cfg.get("ai") if isinstance(cfg, dict) and isinstance(cfg.get("ai"), dict) else {}
    raw_dim = ai_cfg.get("image_max_dim")
    if raw_dim is not None:
        try:
            dim = int(raw_dim)
            if dim >= 128:
                return dim
        except (TypeError, ValueError):
            pass
    return default_dim


def download_item_images(image_urls, rotator=None, max_images=3, force_safari=False, max_dim=None, http_client=None):
    if not image_urls:
        return []
    urls = [u for u in image_urls[:max_images] if u]
    if not urls:
        return []

    imp = "safari260"
    if not force_safari and rotator:
        try:
            imp = rotator.get_chrome_profile().get("impersonate", "safari260")
        except Exception:
            imp = "safari260"
    proxies = {"http": PROXY_URL, "https": PROXY_URL} if PROXY_URL else None

    raw_results = []
    with ThreadPoolExecutor(max_workers=min(len(urls), 3)) as executor:
        futures = [executor.submit(_fetch_single_image, u, imp, proxies, http_client) for u in urls]
        done, not_done = concurrent.futures.wait(futures, timeout=8.0)
        for fut in not_done:
            fut.cancel()
        for fut in futures:
            if fut in done:
                try:
                    if not fut.cancelled() and fut.exception() is None:
                        res = fut.result()
                        if res is not None:
                            raw_results.append(res)
                except Exception:
                    pass

    eff_dim = int(max_dim) if max_dim is not None else max(512, resolve_image_max_dim(is_lite=False))
    compressed_results = []
    for b in raw_results:
        if b is not None:
            comp = compress_image_to_jpeg_640(b, max_dim=eff_dim)
            if comp:
                compressed_results.append(comp)

    return compressed_results


def prepare_image_for_ai(img_bytes, max_dim=384, quality=76):
    if not img_bytes:
        return None
    if isinstance(img_bytes, CompressedImageBytes) or getattr(img_bytes, "mime_type", None) == "image/jpeg":
        raw = bytes(img_bytes)
        if len(raw) > 0:
            try:
                with Image.open(io.BytesIO(raw)) as im:
                    if max(im.size) <= max_dim:
                        return base64.b64encode(raw).decode("ascii")
            except Exception:
                return base64.b64encode(raw).decode("ascii")
    try:
        with Image.open(io.BytesIO(img_bytes)) as img:
            try:
                img = ImageOps.exif_transpose(img)
            except Exception:
                pass
            img = img.convert("RGB")
            if img.width > max_dim or img.height > max_dim:
                img.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
            out = io.BytesIO()
            img.save(out, format="JPEG", quality=quality, optimize=True)
            return base64.b64encode(out.getvalue()).decode("ascii")
    except Exception:
        if isinstance(img_bytes, bytes):
            try:
                return base64.b64encode(img_bytes).decode("ascii")
            except Exception:
                pass
        return None


def enhance_and_clean_image(img_bytes):
    with Image.open(io.BytesIO(img_bytes)) as img:
        try:
            img = ImageOps.exif_transpose(img)
        except Exception:
            pass
        img = img.convert("RGB")
        w, h = img.size
        crop_x, crop_y = int(w * 0.025), int(h * 0.025)
        if w > 240 and h > 240:
            img = img.crop((crop_x, crop_y, w - crop_x, h - crop_y))
            img = img.resize((w, h), Image.Resampling.LANCZOS)

        img = ImageOps.autocontrast(img, cutoff=0.8)
        img = ImageEnhance.Brightness(img).enhance(1.04)
        img = ImageEnhance.Contrast(img).enhance(1.06)
        img = ImageEnhance.Color(img).enhance(1.06)
        img = ImageEnhance.Sharpness(img).enhance(1.20)

        out = io.BytesIO()
        img.save(out, format="JPEG", quality=92, optimize=True)
        return out.getvalue()


# ==================== PUERTA 1: CRIBA POR TEXTO (FLASH-LITE) ====================

def _prescreen_not_product_examples(target):
    """Ejemplos de «no es el producto» para la Puerta 1. A12-09: en un radar de juegos, el juego es el producto.
    Fuera de esos radares el texto no cambia (la clave de caché de la IA es el hash del prompt)."""
    if is_game_radar(target):
        return ("caja vacía sin el juego, solo manual, reproducción o copia no original, funda, cables; "
                "un juego original es el producto buscado")
    if is_pc_component_radar(target):
        return ("solo el embalaje sin el componente, solo manual o cables, PC completo, portátil, despiece; "
                "el componente suelto es el producto buscado y en cajas de PC la torre es el producto")
    return "caja vacía, funda, manual, cables, juego suelto"


def _vision_photo_rule(target):
    """Regla 1 de la Puerta 2 (fotos). A12-09: en un radar de juegos no se rechaza el juego por ser un juego."""
    if is_game_radar(target):
        return ("1. FOTOS: Radar de JUEGOS: un cartucho o juego original es el producto buscado. Si es reproducción o "
                "copia, caja vacía sin el juego, o solo manual/funda -> is_valid_deal=false, has_defect_or_missing_parts=true.\n")
    if is_pc_component_radar(target):
        return ("1. FOTOS: Radar de COMPONENTES DE PC: el componente suelto es el producto (en cajas de PC, la torre). "
                "Si solo hay embalaje, manual o cables, o es un PC completo o portátil -> is_valid_deal=false, "
                "has_defect_or_missing_parts=true.\n")
    return ("1. FOTOS: Si solo hay juego/funda/caja vacía o consola incompleta (ej: Switch sin Joy-Cons) "
            "-> is_valid_deal=false, has_defect_or_missing_parts=true.\n")


def prescreen_item_text(platform, title, description, price, landed_cost, target, conn=None, health_monitor=None,
                        item_key=None):
    """
    PUERTA 1: Criba ultra-ligera solo por texto con Gemini 2.5 Flash-Lite (0 fotos, thinkingBudget 0).
    Rechaza anuncios que el propio texto delata como accesorios, cajas vacías, modelos erróneos o estafas.
    Retorna: (decision, reject_reason, confidence, from_cache)
      decision: 'reject' | 'proceed' | 'unsure'
    """
    if ai_mode_off(target):  # 4B: los escáneres ya salen antes; defensa en profundidad, sin caché ni llamada
        return "reject", "ai_mode off (radar de observación)", "alta", False
    if not GEMINI_API_KEY and not OPENROUTER_API_KEY:
        return "proceed", "", "alta", False

    radar_id = target.get("id", target.get("name", "")) if isinstance(target, dict) else ""
    cache_key = build_robust_cache_key(radar_id, title, description, price, prefix="prescreen_v2")  # A12-02
    cache_version = ai_cache_version("prescreen", target, PRESCREEN_GEMINI_CHAIN + PRESCREEN_OPENROUTER_CHAIN,
                                     extra=_prescreen_not_product_examples(target))
    has_version_col = True

    if conn:
        try:
            row, has_version_col = _cache_row(
                conn,
                "SELECT decision, reject_reason, confidence, cache_version FROM ai_prescreen_cache WHERE cache_key = ?",
                "SELECT decision, reject_reason, confidence FROM ai_prescreen_cache WHERE cache_key = ?", (cache_key,))
            if row and (row[3] is None or row[3] == cache_version):
                return row[0], row[1], row[2], True
        except Exception:
            pass

    clean_title_str = html.unescape(title or "").strip()[:90]
    clean_desc_raw = html.unescape(description or "").strip()
    clean_desc_raw = re.sub(r"https?://\S+", "", clean_desc_raw)
    clean_desc = re.sub(r"\s+", " ", clean_desc_raw).strip()[:250]

    target_name = (target.get("name", "") if isinstance(target, dict) else "")[:50]
    guide = (target.get("ai_valuation_guide", "") if isinstance(target, dict) else "")[:250]

    prompt = (
        f"Filtro rápido arbitraje ({platform}).\n"
        f"Radar: {target_name} | Título: {clean_title_str} | Precio: {price:.0f}€ (Total casa: {landed_cost:.0f}€)\n"
        f"Desc: {clean_desc or 'Sin descripción'}\n"
        f"Guía: {guide}\n\n"
        f"INSTRUCCIONES: Si el texto indica que NO es el producto buscado ({_prescreen_not_product_examples(target)}, "
        f"pantalla rota, para reparar/piezas/bloqueo iCloud/drift, pago externo bizum/transferencia/wasap), "
        f"pon decision='reject'. Si es funcional y completo, pon decision='proceed'. Ante duda, 'unsure'.\n"
        f"IMPORTANTE: Cero texto conversacional ni explicaciones. Responde ÚNICAMENTE un JSON válido:\n"
        f'{{"decision": "reject"|"proceed"|"unsure", "reject_reason": "", "confidence": "alta"|"media"|"baja"}}'
    )

    res_obtained = False
    decision = "proceed"
    reject_reason = ""
    confidence = "media"

    try:
        res = ai_gateway_call(
            prompt=prompt,
            candidate_models=list(PRESCREEN_GEMINI_CHAIN),
            openrouter_models=list(PRESCREEN_OPENROUTER_CHAIN),
            max_tokens=150,
            temperature=0.1,
            conn=conn,
            platform=platform,
            radar_id=radar_id,
            call_type="prescreen",
            timeout=6,
            deadline_s=10,
            enforce_budget=True,
            schema_defaults=None,
            item_key=item_key
        )
        if res and isinstance(res, dict):
            decision = str(res.get("decision", "proceed")).lower()
            reject_reason = str(res.get("reject_reason", ""))
            confidence = str(res.get("confidence", "media")).lower()
            res_obtained = True
    except BudgetExceededError as e:
        print(f"[PRESCREEN] Cortafuegos IA activo: {e}. Fail-open.")
        return "proceed", "budget_exceeded_fail_open", "baja", False
    except Exception as e:
        print(f"[PRESCREEN] Error en llamada ai_gateway_call ({platform}): {_redact(e)}")

    if not res_obtained:
        return "proceed", "ai_unavailable_fail_open", "baja", False

    if decision not in ("reject", "proceed", "unsure"):
        decision = "proceed"

    if conn and res_obtained:
        try:
            c = conn.cursor()
            evaluated_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
            if has_version_col:
                c.execute(
                    """INSERT OR REPLACE INTO ai_prescreen_cache (cache_key, decision, reject_reason, confidence, evaluated_at,
                           cache_version) VALUES (?, ?, ?, ?, ?, ?)""",
                    (cache_key, decision, reject_reason, confidence, evaluated_at, cache_version)
                )
            else:
                c.execute(
                    """INSERT OR REPLACE INTO ai_prescreen_cache (cache_key, decision, reject_reason, confidence, evaluated_at)
                       VALUES (?, ?, ?, ?, ?)""",
                    (cache_key, decision, reject_reason, confidence, evaluated_at)
                )
            try:  # F0.2: la caché se purga a los 7 días y no guarda el texto; esto se conserva
                c.execute(
                    """INSERT INTO prescreen_decisions (cache_key, created_at, platform, radar_id, model, decision,
                           confidence, reason_class, reject_reason, title_anon, price, features_json, features_version)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (cache_key, evaluated_at, str(platform or "").upper(), radar_id, AI_PRESCREEN_MODEL, decision, confidence,
                     _reason_class(reject_reason) if decision != "proceed" else "",
                     _anonymize_text(reject_reason, 160), _anonymize_text(title), float(price or 0.0),
                     json.dumps(_learning_features(title, price, radar_id, description), ensure_ascii=False, separators=(",", ":")),
                     LEARNING_FEATURES_VERSION)
                )
            except Exception as e:
                print(f"[WARN] prescreen_decisions: {e}")
            conn.commit()
        except Exception:
            pass

    return decision, reject_reason, confidence, False


def resolve_min_profit(target, config=None, default=35.0):
    """
    Fuente única de verdad para el beneficio mínimo exigido (€).
    Prioridad: override por radar (target) -> configuración global (config / config.json) -> default (35.0).
    """
    keys = ("min_net_profit_eur", "min_profit_eur", "min_profit")
    if isinstance(target, dict):
        for k in keys:
            if target.get(k) is not None:
                try:
                    return float(target[k])
                except (TypeError, ValueError):
                    pass

    cfg = config
    if cfg is None:
        try:
            cfg = load_raw_config(CONFIG_PATH)
        except Exception:
            cfg = {}
    if isinstance(cfg, dict):
        for k in keys:
            if cfg.get(k) is not None:
                try:
                    return float(cfg[k])
                except (TypeError, ValueError):
                    pass

    return float(default)


_pre_cex_vocab_cache = {}
_pre_cex_vocab_lock = threading.Lock()
_PRE_CEX_NOISE = set("de la el los las un una con sin y en para por como nueva nuevo nuevas nuevos "
                     "perfecto perfecta estado vendo venta urge urgente envio consola console precintado "
                     "precintada juegos juego mando mandos pack lote bundle completa completo "
                     "funciona funcionando buen muy solo mas incluye regalo euros euro "
                     "avec manette manettes dualsense accesorios disco disque version lector "
                     "ssd lcd a vendre generacion génération generation th ª º".split())


def _cex_model_tokens(text):
    text = _normalize_cex_text(text or "")
    text = re.sub(r"\b(\d+)\s*(gb|go|tb|to)\b", lambda m: m[1] + ("tb" if m[2] in ("tb", "to") else "gb"), text)
    text = re.sub(r"\b(\d+)\s*(?:mandos?|manettes?|juegos?|jeux|games?|controllers?)\b", " ", text)
    text = re.sub(r"\bsony\b(?=.*\b(?:playstation|ps\s*5|ps\s*4)\b)", " ", text)
    text = re.sub(r"\b(\d+)(?:th|st|nd|rd|ª|º)\b", r"\1", text)
    for pattern, replacement in ((r"\bps\s*5\b", "playstation 5"), (r"\bps\s*4\b", "playstation 4"),
                                 (r"\bpsvita\b", "ps vita"), (r"\bswitch\b", "nintendo switch"),
                                 (r"\bdeck\b", "steam deck")):
        text = re.sub(pattern, replacement, text)
    return list(dict.fromkeys(t for t in re.findall(r"\w+", text) if t not in _PRE_CEX_NOISE))


def cex_product_family(text):
    """Familia de hardware explícita; también se usa al medir el replay, sin inferirla del radar."""
    text = " ".join(_cex_model_tokens(text))
    patterns = ((r"playstation 5", "ps5"), (r"playstation 4", "ps4"), (r"ps vita", "ps_vita"),
                (r"nintendo switch", "switch"), (r"3ds", "3ds"), (r"2ds", "2ds"),
                (r"steam deck", "steam_deck"), (r"rog ally", "rog_ally"), (r"legion go", "legion_go"),
                (r"xbox series", "xbox_series"), (r"xbox one", "xbox_one"), (r"ipad", "ipad"),
                (r"iphone", "iphone"), (r"mac\s*mini", "mac_mini"), (r"macbook", "macbook"),
                (r"rtx\s*\d+", "rtx"), (r"rx\s*\d+", "radeon"), (r"g29|g920|g923|t300", "simracing"),
                (r"switch 2", "switch2"), (r"psp", "psp"), (r"quest 3s?", "meta_quest"))
    families = {family for pattern, family in patterns if re.search(r"\b(?:" + pattern + r")\b", text)}
    if "switch2" in families:
        families.discard("switch")  # «nintendo switch 2» también contiene «nintendo switch»
    return next(iter(families)) if len(families) == 1 else ""


def estimate_cex_from_title(conn, title, desc, target):
    """Referencia determinista del espejo fresco. Nunca consulta Algolia ni proveedores de IA."""
    low = {"confidence": "baja", "cash": 0.0, "sell": 0.0, "box_name": ""}
    if conn is None:
        return low
    try:
        key = _cost_cache_key(conn)
        now = time.monotonic()
        with _pre_cex_vocab_lock:
            hit = _pre_cex_vocab_cache.get(key) if isinstance(key, str) else None
        if hit and now - hit[0] < 43200:
            vocabulary = hit[1]
        else:
            rows = conn.execute("SELECT box_name FROM cex_catalog_mirror "
                                "WHERE last_synced >= datetime('now', '-36 hours')").fetchall()
            vocabulary = frozenset(t for row in rows for t in _cex_model_tokens(row[0]))
            if isinstance(key, str):
                with _pre_cex_vocab_lock:
                    _pre_cex_vocab_cache[key] = (now, vocabulary)
        tokens = [t for t in _cex_model_tokens(title) if t in vocabulary]
        if len(tokens) < 2:
            return low
        query = " ".join(tokens)
        candidates = lookup_cex_catalog_mirror(conn, query, target=target,
                                               title_context=title, desc_context=desc,
                                               return_all_variants=True) or []
        # El fallback SQL de T1.3 puede omitir tokens cortos: confirmar también números y variantes.
        candidates = [b for b in candidates if set(tokens).issubset(_cex_model_tokens(b["box_name"]))]
        families = {cex_product_family(b["box_name"]) for b in candidates}
        if len(families) != 1 or "" in families:
            return low
        best = _score_cex_candidate(candidates, clean_q=query, radar_id=(target or {}).get("id", ""),
                                    full_ctx=f"{title} {desc}")
        if not best:
            return low
        return dict(best, confidence="alta" if len(candidates) == 1 else "media", query=query,
                    family=next(iter(families)), max_cash=max(b["cash"] for b in candidates),
                    max_sell=max(b["sell"] for b in candidates))
    except Exception as exc:
        print(f"[PRE-CEX] Referencia no disponible: {_redact(exc)}")
        return low


def pre_gate_cex_offer_margin(conn, item, target, config=None):
    """
    Pre-Gating Matemático CeX (TASK-03) antes de Puerta 1 / Puerta 2.
    Descarta en <1ms a coste 0.00€ artículos en zona de oferta (+30%) cuyo margen sea matemáticamente imposible.
    Devuelve: (proceed: bool, reason: str)
    """
    if not isinstance(item, dict) or not isinstance(target, dict):
        return True, "invalid_item_or_target"

    raw_price = item.get("price")
    if isinstance(raw_price, dict):
        raw_price = raw_price.get("amount") or 0.0
    try:
        price = float(raw_price or 0.0)
    except (ValueError, TypeError):
        price = 0.0
    direct_max = float(target.get("direct_buy_max_price") or target.get("max_price") or 0.0)

    if price <= 0.0 or target.get("mode") == "personal":
        return True, "personal_or_no_price"
    if is_price_cap_radar(target):
        return True, "price_cap_radar"

    title = str(item.get("title") or "")
    desc = str(item.get("description") or item.get("desc") or "")
    text = f"{title} {desc}".lower()

    # 2. Si el anuncio tiene potencial de lote o juegos extras, permitir análisis
    bundle_markers = ("pack", "lote", "bundle", "+ ", "juegos", "mandos", "juego", "mando")
    if any(m in text for m in bundle_markers):
        return True, "bundle_potential"

    # 3. Consulta rápida al espejo local SQLite CeX (<1ms)
    if not conn:
        return True, "no_db_conn"

    try:
        ref = item.get("_pre_cex") or estimate_cex_from_title(conn, title, desc, target)
        if price <= direct_max:
            if ref.get("confidence") not in ("media", "alta"):
                return True, "pre_cex_low_confidence"
            # El coste ya incluye país, seguro y envío reales calculados por cada escáner.
            if item.get("landed_cost") is None:
                return True, "landed_cost_unknown"
            landed = float(item["landed_cost"])
            cash = float(ref.get("max_cash", ref.get("cash", 0)))
            sell = float(ref.get("max_sell", ref.get("sell", 0)))
            minimum = resolve_min_profit(target, config=config)
            if cash - landed < -20 and sell * .70 - landed < minimum * .5:
                return False, "pre_gate_direct_margin_impossible"
            return True, "direct_margin_viable"
        mirror_match = lookup_cex_catalog_mirror(conn, title, target=target)
        if ref.get("confidence") in ("media", "alta"):
            mirror_match = dict(ref, cash=ref.get("max_cash", ref["cash"]),
                                sell=ref.get("max_sell", ref["sell"]))
        if not mirror_match:
            return True, "no_mirror_match"

        cex_cash = float(mirror_match.get("cash") or mirror_match.get("cash_price") or 0.0)
        cex_sell = float(mirror_match.get("sell") or mirror_match.get("sell_price") or 0.0)

        if cex_cash <= 0.0 and cex_sell <= 0.0:
            return True, "cex_prices_zero"

        # 4. Cálculo del precio mínimo realista tras descuento por regateo + landed cost
        max_discount_pct = float((config or {}).get("max_haggle_discount_pct", 0.35))
        min_achievable_buy = price * (1.0 - max_discount_pct)
        min_achievable_landed = float(estimate_landed_cost(min_achievable_buy))

        # 5. Techo de salida: CeX cash (o reventa rápida si no hay precio en efectivo)
        max_exit = cex_cash if cex_cash > 0.0 else (cex_sell * 0.85)
        min_profit = resolve_min_profit(target, config=config, default=35.0)

        if (max_exit - min_achievable_landed) < (min_profit * 0.70):
            return False, f"pre_gate_margin_impossible (ask={price:.1f}€, min_haggle={min_achievable_landed:.1f}€, cex_cash={cex_cash:.1f}€, max_exit={max_exit:.1f}€)"

        return True, "margin_viable"
    except Exception as e:
        return True, f"pre_gate_exception: {e}"


# ==================== INTELIGENCIA DE MERCADO LOCAL & REPUTACIÓN ====================

def record_market_observation(radar_name, platform, price, conn=None):
    """Registra una observación de precio de mercado para estadísticas de mediana y desviación típica."""
    if not radar_name or not price or float(price) <= 0:
        return
    should_close = False
    if conn is None:
        conn = get_db()
        should_close = True
    try:
        c = conn.cursor()
        c.execute(
            """INSERT INTO price_history (radar_name, platform, price, recorded_at)
               VALUES (?, ?, ?, CURRENT_TIMESTAMP)""",
            (str(radar_name), str(platform).upper(), float(price))
        )
        conn.commit()
    except Exception as e:
        print(f"[WARN] Error registrando price_history: {e}")
    finally:
        if should_close:
            conn.close()


def get_local_market_stats(radar_name, days=14, conn=None):
    """
    Calcula mediana, media, desviación típica y conteo de precios observados en los últimos 'days' días para un radar.
    Devuelve: {"median": float, "mean": float, "std": float, "count": int}
    """
    if not radar_name:
        return {"median": 0.0, "mean": 0.0, "std": 0.0, "count": 0}
    should_close = False
    if conn is None:
        conn = get_db()
        should_close = True
    try:
        c = conn.cursor()
        c.execute(
            """SELECT price FROM price_history
               WHERE radar_name = ? AND recorded_at >= datetime('now', ?)
               ORDER BY price ASC""",
            (str(radar_name), f"-{int(days)} days")
        )
        rows = [float(r[0]) for r in c.fetchall() if r[0] is not None and float(r[0]) > 0]
        n = len(rows)
        if n == 0:
            return {"median": 0.0, "mean": 0.0, "std": 0.0, "count": 0}

        mean_val = sum(rows) / n
        if n % 2 == 1:
            median_val = rows[n // 2]
        else:
            median_val = (rows[n // 2 - 1] + rows[n // 2]) / 2.0

        if n > 1:
            variance = sum((x - mean_val) ** 2 for x in rows) / (n - 1)
            std_val = math.sqrt(variance)
        else:
            std_val = 0.0

        return {
            "median": round(median_val, 2),
            "mean": round(mean_val, 2),
            "std": round(std_val, 2),
            # Percentil interpolado de precios pedidos (no precios de cierre).
            "p75": round(rows[int((n - 1) * .75)] +
                         (rows[math.ceil((n - 1) * .75)] - rows[int((n - 1) * .75)]) *
                         (((n - 1) * .75) % 1), 2),
            "count": n
        }
    except Exception as e:
        print(f"[WARN] Error calculando estadísticas locales de mercado: {e}")
        return {"median": 0.0, "mean": 0.0, "std": 0.0, "count": 0}
    finally:
        if should_close:
            conn.close()


def update_seller_reputation(seller_id, platform, risk_score=0.0, is_fraud=False, conn=None):
    """
    Actualiza el perfil y reputación del vendedor en la tabla seller_reputation.
    """
    if not seller_id:
        return
    should_close = False
    if conn is None:
        conn = get_db()
        should_close = True
    try:
        c = conn.cursor()
        sid = str(seller_id).strip()
        plat = str(platform).upper()
        c.execute("SELECT total_seen, fraud_flags, avg_risk_score FROM seller_reputation WHERE seller_id = ?", (sid,))
        row = c.fetchone()
        if row:
            total_seen, fraud_flags, old_avg = row
            new_seen = total_seen + 1
            new_flags = fraud_flags + (1 if is_fraud else 0)
            new_avg = round(((old_avg * total_seen) + float(risk_score)) / new_seen, 2)
            c.execute(
                """UPDATE seller_reputation
                   SET total_seen = ?, fraud_flags = ?, avg_risk_score = ?, last_seen = CURRENT_TIMESTAMP
                   WHERE seller_id = ?""",
                (new_seen, new_flags, new_avg, sid)
            )
        else:
            c.execute(
                """INSERT INTO seller_reputation (seller_id, platform, total_seen, fraud_flags, avg_risk_score, last_seen)
                   VALUES (?, ?, 1, ?, ?, CURRENT_TIMESTAMP)""",
                (sid, plat, (1 if is_fraud else 0), round(float(risk_score), 2))
            )
        conn.commit()
    except Exception as e:
        print(f"[WARN] Error actualizando seller_reputation: {e}")
    finally:
        if should_close:
            conn.close()


# ==================== AUDITORÍA MULTIMODAL GEMINI ====================

class ModelPair(str):
    def __new__(cls, gemini_model, openrouter_model):
        obj = super().__new__(cls, gemini_model)
        obj.gemini_model = gemini_model
        obj.openrouter_model = openrouter_model
        return obj

    def __iter__(self):
        yield self.gemini_model
        yield self.openrouter_model

    def __getitem__(self, item):
        if isinstance(item, int):
            return [self.gemini_model, self.openrouter_model][item]
        return super().__getitem__(item)


def _pro_model_enabled(cfg=None):
    """config.json -> "ai": {"pro_model_enabled": true}. Sin config explícita, lee el archivo (por defecto: activado)."""
    try:
        ai_cfg = cfg.get("ai") if isinstance(cfg, dict) else None
        if not isinstance(ai_cfg, dict):
            raw = load_raw_config(CONFIG_PATH)
            ai_cfg = raw.get("ai") if isinstance(raw, dict) else None
        if isinstance(ai_cfg, dict):
            return bool(ai_cfg.get("pro_model_enabled", True))
    except Exception:
        pass
    return True


def select_multimodal_model(item_or_price=None, target_or_title=None, desc="", target=None, budget_status="NORMAL", config=None, price=None, title="", **kwargs):
    """
    Enrutamiento inteligente de modelos multimodales (CORRECION_FALLOS.md 2.2):
    - 95%+ de llamadas utilizan modelos ultraligeros ('gemini-3.5-flash-lite').
    - Se elimina el modelo 'gemini-3.8-flash' (responsable del 42.27% del gasto en auditoría).
    - Escala a pro_model ('gemini-3.5-flash') ÚNICAMENTE cuando es un lote complejo y con ticket >= 150€.
    - Anuncios unitarios rutinarios (PS5, pantallas, Steam Deck, consolas sueltas) usan SIEMPRE fast_model.
    Soporta firmas:
      1) select_multimodal_model(item: dict, target: dict, config: Optional[dict] = None)
      2) select_multimodal_model(price, title="", desc="", target=None, budget_status="NORMAL")
      3) select_multimodal_model(price=45.0, title="...", desc="...", target=...)
    """
    if price is not None:
        p = float(price or 0.0)
        t = str(title or target_or_title or "")
        d = str(desc or "")
        tgt = target or {}
        cfg = config or {}
        b_status = budget_status
    elif isinstance(item_or_price, dict):
        item = item_or_price
        raw_p = item.get("price")
        if isinstance(raw_p, dict):
            raw_p = raw_p.get("amount") or 0.0
        try:
            p = float(raw_p or 0.0)
        except (ValueError, TypeError):
            p = 0.0
        t = str(item.get("title") or "")
        d = str(item.get("description") or item.get("desc") or "")
        tgt = target_or_title if isinstance(target_or_title, dict) else (target or {})
        cfg = desc if isinstance(desc, dict) else (config or {})
        b_status = budget_status
    else:
        p = float(item_or_price or 0.0)
        t = str(title or target_or_title or "")
        d = str(desc or "")
        tgt = target or {}
        cfg = config or {}
        b_status = budget_status

    fast_model = str(cfg.get("ai_fast_model", "gemini-3.5-flash-lite"))
    if "2.5" in fast_model or "latest" in fast_model:
        fast_model = "gemini-3.5-flash-lite"
    pro_model = str(cfg.get("ai_pro_model", "gemini-3.5-flash"))
    if "2.5" in pro_model or "3.8" in pro_model or "latest" in pro_model:
        pro_model = "gemini-3.5-flash"
    # T1.6: interruptor config.json -> "ai": {"pro_model_enabled": false} (decisión del usuario: toca la invariante 2)
    pro_enabled = _pro_model_enabled(cfg)

    if b_status == "DEGRADED":
        return ModelPair(fast_model, "google/gemini-2.5-flash-lite")

    text = f"{t} {d}".lower()

    # Detección de lotes complejos con múltiples extras
    is_complex_lot = any(w in text for w in ("lote", "pack", " bundle", "+ juegos", "con juegos", "+ mandos", "con mandos"))

    # Regla de degradación estricta (CORRECION_FALLOS.md 2.2):
    # Prohibido usar modelos pesados o escalar por precio unitario alto.
    # El 95%+ de llamadas usan modelos Flash-Lite / Mini.
    # Escala a gemini-3.5-flash ÚNICAMENTE para lotes complejos combinados con precio alto (>=150€ con lote).
    if is_complex_lot and p >= 150.0 and pro_enabled:
        primary_gemini = pro_model
    else:
        primary_gemini = fast_model

    return ModelPair(primary_gemini, "google/gemini-2.5-flash-lite")


def _vision_image_limit(budget_status, is_lite, has_bundle_words, price, call_type="vision"):
    """Fotos que se envían a la Puerta 2. A12-03: el reintento visual («vision_retry») puede usar hasta 3 aunque el
    anuncio sea barato y con modelo lite; en modo DEGRADED se mantiene una sola."""
    if budget_status == "DEGRADED":
        return 1
    if call_type == "vision_retry":
        return 3
    if is_lite:
        return 1 if (not has_bundle_words and float(price or 0) < 60.0) else 2
    return 3


def _images_signature(images):
    """Firma del conjunto ORDENADO de fotos enviadas, con su contenido completo (A12-03). Antes se firmaban los
    primeros 4 KB de la primera foto: un reintento con más fotos reutilizaba la evaluación de una sola."""
    if not images:
        return "noimg"
    h = hashlib.sha256()
    for img in images:
        h.update(hashlib.sha256(img).digest())
    return f"{h.hexdigest()[:16]}x{len(images)}"


def analyze_and_generate_kit(
    platform, title, description, price, landed_cost, is_foreign, target,
    conn=None, health_monitor=None, extra_meta="", raw_images=None, call_type="vision", pre_cex=None,
    item_key=None
):
    if ai_mode_off(target if isinstance(target, dict) else conn):  # 4B: defensa en profundidad, sin llamada
        return None
    if not GEMINI_API_KEY and not OPENROUTER_API_KEY:
        print("[ERROR] Falta GEMINI_API_KEY u OPENROUTER_API_KEY.")
        return None

    if not isinstance(target, dict):
        if isinstance(conn, dict):
            target, conn = conn, None
        else:
            target = {}

    clean_title_str = html.unescape(title or "").strip()[:90]
    clean_desc_raw = html.unescape(description or "").strip()
    clean_desc_raw = re.sub(r"https?://\S+", "", clean_desc_raw)
    clean_desc = re.sub(r"\s+", " ", clean_desc_raw).strip()[:400]

    radar_id = target.get('id', target.get('name', ''))

    pre_cex = pre_cex if pre_cex is not None else estimate_cex_from_title(conn, title, description, target)
    cex_reference = ""
    # A12-02/A12-03: espacio de nombres v48. Las entradas v46/v47 firmaban solo la primera foto y su clave
    # descartaba negaciones («no incluye», «sin caja»); no se reutilizan.
    cache_prefix = "v48"
    if pre_cex.get("confidence") in ("media", "alta"):
        cex_reference = (f"Referencia CeX: efectivo {pre_cex['cash']:.0f} €, PVP {pre_cex['sell']:.0f} € "
                         f"(ficha {pre_cex['box_name']}). Referencia por título; confirma el modelo en fotos.\n")
        cache_prefix = "v48c:" + hashlib.sha256(cex_reference.encode()).hexdigest()[:16]

    # Control de Presupuesto Diario (P1-4). Se calcula antes de la caché para saber qué fotos se enviarían (A12-03);
    # la pausa se aplica después, así una evaluación ya guardada sigue sirviendo con el presupuesto agotado.
    budget_status, budget_ratio = check_ai_budget_status(conn, health_monitor=health_monitor)
    preferred_gemini, preferred_openrouter = select_multimodal_model(
        price, clean_title_str, clean_desc, target=target, budget_status=budget_status
    )
    is_lite = "lite" in str(preferred_gemini).lower()
    text_low = f"{clean_title_str} {clean_desc}".lower()
    has_bundle_words = any(w in text_low for w in ("lote", "pack", "bundle", "juegos", "mandos", "+"))

    target_img_dim = resolve_image_max_dim(is_lite=is_lite, budget_status=budget_status)
    max_imgs_allowed = _vision_image_limit(budget_status, is_lite, has_bundle_words, price, call_type)
    if call_type == "vision_retry" and max_imgs_allowed <= 1:
        # Con una sola foto permitida, el reintento repetiría la primera evaluación: no añade evidencia
        return None
    sent_raw = [img for img in (raw_images or [])[:max_imgs_allowed] if img]
    img_sig = _images_signature(sent_raw)
    cache_key = build_robust_cache_key(radar_id, clean_title_str, clean_desc, price, img_sig=img_sig, prefix=cache_prefix)
    # La versión sale de la configuración normal (sin el ajuste por presupuesto): un DEGRADED pasajero no debe
    # vaciar la caché de visión justo cuando el presupuesto aprieta. Los reintentos ya se separan por img_sig.
    norm_gemini, norm_openrouter = select_multimodal_model(price, clean_title_str, clean_desc, target=target,
                                                           budget_status="NORMAL")
    norm_dim = resolve_image_max_dim(is_lite="lite" in str(norm_gemini).lower(), budget_status="NORMAL")
    cache_version = ai_cache_version("vision", target, (norm_gemini, norm_openrouter), extra=str(norm_dim))
    ident_key = identification_key(clean_title_str, clean_desc, img_sig, kind=_radar_kind(target))
    has_version_col = True

    if conn:
        try:
            cached_row, has_version_col = _cache_row(
                conn, "SELECT result_json, cache_version FROM ai_eval_cache WHERE cache_key = ?",
                "SELECT result_json FROM ai_eval_cache WHERE cache_key = ?", (cache_key,))
            if cached_row and (cached_row[1] is None or cached_row[1] == cache_version):
                return json.loads(cached_row[0])
        except Exception:
            pass
    reuse_shadow = _vision_reuse_shadow(conn, ident_key, radar_id, cache_version) if has_version_col else None

    if budget_status == "PAUSED":
        print(f"[BUDGET PAUSA] Presupuesto IA alcanzado ({budget_ratio*100:.0f}%). Análisis aplazado para '{clean_title_str}'")
        return _budget_pause_verdict(clean_title_str)

    b64_images = []
    for img_b in sent_raw:
        b64_str = prepare_image_for_ai(img_b, max_dim=target_img_dim)
        if b64_str:
            b64_images.append(b64_str)

    mode = target.get("mode", "resale")
    valuation_rules = (target.get("ai_valuation_guide", "") if isinstance(target, dict) else "")[:450]
    meta_suffix = f" | Meta: {extra_meta.strip()[:80]}" if extra_meta else ""
    num_imgs = len(b64_images)

    target_name = (target.get("name", "") if isinstance(target, dict) else "")[:50]
    if mode == "personal":
        prompt = (
            f"Auditor Hardware Homelab ({platform}).\n"
            f"Radar: {target_name} | Ítem: {clean_title_str} ({price:.0f}€, landed: {landed_cost:.0f}€){meta_suffix}\n"
            f"Desc: {clean_desc or 'Sin descripción'}\n"
            f"Fotos: {num_imgs} | Guía: {valuation_rules}\n\n"
            f"INSTRUCCIONES: Verifica modelo y estado según la guía del radar. is_valid_deal=true solo si cumple sus "
            f"requisitos y es funcional. En estimated_resale_price estima el precio habitual de compra usado en España.\n"
            f"SALIDA MÍNIMA: Si is_valid_deal=false, rellena solo is_valid_deal, has_defect_or_missing_parts, "
            f"visual_confidence, identified_model y reject_reason (15 palabras como máximo) y deja vacío el resto. "
            f"visual_notes: 25 palabras como máximo. value_add_tip solo si is_valid_deal=true.\n"
            f"IMPORTANTE: Cero texto conversacional. Responde SOLO un JSON válido:\n"
            f'{{"is_valid_deal": bool, "is_pro_seller": bool, "has_defect_or_missing_parts": bool, '
            f'"visual_confidence": "alta"|"media"|"baja", "identified_model": "", "cex_search_query": "", '
            f'"visual_notes": "", "reject_reason": "", "estimated_resale_price": int, '
            f'"value_add_tip": ""}}'
        )
    else:
        prompt = (
            f"Auditor Arbitraje Segunda Mano España ({platform}) con CeX.\n"
            f"Radar: {target_name} | Ítem: {clean_title_str} | {price:.0f}€ (Casa: {landed_cost:.0f}€){meta_suffix}\n"
            f"Desc: {clean_desc or 'Sin descripción'} | Fotos: {num_imgs}\n"
            f"Guía: {valuation_rules}\n\n"
            f"{cex_reference}"
            f"REGLAS INSPECCIÓN:\n"
            f"{_vision_photo_rule(target)}"
            f"2. DEFECTOS/ESTAFAS: Pago externo (bizum, virement, wasap), iCloud, drift, avería -> is_valid_deal=false.\n"
            f"3. 3 NIVELES: Pon is_valid_deal=true si es auténtico, funcional y completo (Nivel 1 CeX, Nivel 2 Colchón CeX o Nivel 3 P2P).\n"
            f"4. CEX: 'cex_search_query' con nombre canónico del modelo en fotos.\n"
            f"5. EXTRAS: 'bundled_games_queries' con juegos/mandos extra (máx {BUNDLE_MAX_EXTRAS}) o [].\n"
            f"SALIDA MÍNIMA: Si is_valid_deal=false, rellena solo is_valid_deal, has_defect_or_missing_parts, "
            f"visual_confidence, identified_model y reject_reason (15 palabras como máximo) y deja vacío el resto. "
            f"visual_notes: 25 palabras como máximo. value_add_tip solo si is_valid_deal=true.\n"
            f"\n"
            f"IMPORTANTE: Cero texto conversacional ni saludos. Responde ÚNICAMENTE un JSON válido con estas claves exactas:\n"
            f'{{"is_valid_deal": bool, "is_pro_seller": bool, "has_defect_or_missing_parts": bool, '
            f'"missing_original_charger": bool, "includes_original_box": bool, "includes_kit_lens": bool, '
            f'"visual_confidence": "alta"|"media"|"baja", "identified_model": "", "cex_search_query": "", '
            f'"bundled_games_queries": ["juego o accesorio extra en español, máx {BUNDLE_MAX_EXTRAS}, o []"], '
            f'"visual_notes": "", "reject_reason": "", "estimated_resale_price": int, '
            f'"value_add_tip": ""}}'
        )

    # H3 (A-003): price_history guarda precios PEDIDOS, no de venta, y mezcla submodelos.
    # Se presenta como referencia de compra y nunca como ancla de 'estimated_resale_price'.
    local_stats = get_local_market_stats(radar_id, days=14, conn=conn) if (conn and radar_id) else None
    if local_stats and local_stats.get("count", 0) >= 3:
        prompt += (
            f"\n\nReferencia de COMPRA (precio pedido típico en anuncios del radar, 14 días, mezcla submodelos): "
            f"{local_stats['median']:.0f}€ (n={local_stats['count']}). "
            f"NO es precio de reventa: no lo uses para fijar 'estimated_resale_price' ni para rechazar.\n"
        )

    if budget_status == "DEGRADED" or "lite" in str(preferred_gemini).lower():
        candidate_models = ["gemini-3.5-flash-lite"]
    else:
        candidate_models = ["gemini-3.5-flash", "gemini-3.5-flash-lite"]

    openrouter_models = [preferred_openrouter]
    for fallback_m in ("google/gemini-2.5-flash-lite", "openai/gpt-4o-mini"):
        if fallback_m not in openrouter_models:
            openrouter_models.append(fallback_m)

    vision_schema_defaults = {
        "is_valid_deal": False,
        "is_pro_seller": False,
        "has_defect_or_missing_parts": False,
        "visual_confidence": "media",
        "identified_model": "",
        "cex_search_query": "",
        "bundled_games_queries": [],
        "visual_notes": "",
        "reject_reason": "",
        "estimated_resale_price": 0,
        "value_add_tip": "",
        "fast_buy_message": ""
    }

    parsed_result = None
    try:
        parsed_result = ai_gateway_call(
            prompt=prompt,
            images_b64=b64_images,
            candidate_models=candidate_models,
            openrouter_models=openrouter_models,
            max_tokens=450,
            temperature=0.1,
            conn=conn,
            platform=platform,
            radar_id=radar_id,
            call_type=call_type,
            timeout=12,
            deadline_s=20,
            enforce_budget=True,
            schema_defaults=None,
            item_key=item_key
        )
    except BudgetExceededError as e:
        print(f"[ANALYZE] Cortafuegos diario activo: {e}. Descartando análisis de visión.")
        if health_monitor and hasattr(health_monitor, "send_health_embed"):
            health_monitor.send_health_embed("🚨 Cortafuegos Presupuesto IA", str(e), 0xE74C3C)
        return _budget_pause_verdict(clean_title_str)
    except Exception as e:
        print(f"[ANALYZE] Excepción en llamada de visión ({platform}): {_redact(e)}")

    if parsed_result and isinstance(parsed_result, dict):
        parsed_result = repair_and_parse_json(json.dumps(parsed_result, ensure_ascii=False), schema_defaults=vision_schema_defaults)
        bgq = parsed_result.get("bundled_games_queries")
        if not isinstance(bgq, list):
            parsed_result["bundled_games_queries"] = []
        else:
            parsed_result["bundled_games_queries"] = [str(q).strip() for q in bgq if str(q).strip()][:BUNDLE_MAX_EXTRAS]

    if parsed_result and isinstance(parsed_result, dict) and not parsed_result.get("_api_error") and conn:
        try:
            c = conn.cursor()
            if has_version_col:
                c.execute(
                    "INSERT OR REPLACE INTO ai_eval_cache (cache_key, result_json, evaluated_at, cache_version, ident_key,"
                    " radar_id) VALUES (?, ?, CURRENT_TIMESTAMP, ?, ?, ?)",
                    (cache_key, json.dumps(parsed_result, ensure_ascii=False), cache_version, ident_key, radar_id)
                )
            else:
                c.execute(
                    "INSERT OR REPLACE INTO ai_eval_cache (cache_key, result_json, evaluated_at) VALUES (?, ?, CURRENT_TIMESTAMP)",
                    (cache_key, json.dumps(parsed_result, ensure_ascii=False))
                )
            conn.commit()
        except Exception:
            pass

    if parsed_result and isinstance(parsed_result, dict) and reuse_shadow and not parsed_result.get("_api_error"):
        parsed_result["_reuse_shadow"] = reuse_shadow  # después de guardar: no entra en la caché
        print(f"[VISIÓN REUTILIZABLE EN SOMBRA] {clean_title_str} -> {reuse_shadow}")

    if parsed_result and isinstance(parsed_result, dict):
        if parsed_result.get("is_valid_deal") is True and not parsed_result.get("fraud_warning"):
            if radar_id and price > 0:
                record_market_observation(radar_id, platform, price, conn=conn)
                identified = str(parsed_result.get("identified_model") or "").strip().lower()
                if identified:
                    submodel_key = f"{radar_id}:{identified}"
                    record_market_observation(submodel_key, platform, price, conn=conn)

    return parsed_result


def classify_deal_tier(
    total_buy_cost, cex_cash_total=0.0, cex_voucher_total=0.0,
    estimated_market_value=0.0, fraud_risk_score=0, buy_confidence=8
):
    """
    Clasificación Oficial de Chollos en 3 Niveles (v5.2):
    - NIVEL 1: Arbitraje Puro CeX (Riesgo Cero / Efectivo Inmediato)
    - NIVEL 2: Chollo con Colchón CeX (Rentabilidad P2P + CeX cubre >= 70% cash o >= 90% voucher)
    - NIVEL 3: Oportunidad de Mercado / Lote (Reventa P2P pura)
    """
    total_buy_cost = float(total_buy_cost or 0.0)
    cex_cash_total = float(cex_cash_total or 0.0)
    cex_voucher_total = float(cex_voucher_total or 0.0)
    estimated_market_value = float(estimated_market_value or 0.0)
    fraud_risk_score = int(fraud_risk_score or 0)
    buy_confidence = int(buy_confidence or 8)

    if total_buy_cost <= 0:
        return {
            "deal_tier": None,
            "tier_code": "REJECT",
            "tier_label": "RECHAZADO (Coste inválido)",
            "cex_cash_net": 0.0,
            "cex_coverage_pct": 0.0,
            "p2p_net_profit": 0.0,
            "p2p_roi_pct": 0.0,
            "is_deal": False
        }

    # Métrica 1: Liquidez Instantánea CeX
    cex_cash_net = round(cex_cash_total - total_buy_cost, 2)
    cex_coverage_pct = round((cex_cash_total / total_buy_cost) * 100.0, 1)

    # Métrica 2: Reventa Particular P2P (0.92 = 8% comisión/negociación)
    p2p_net_profit = round((estimated_market_value * 0.92) - total_buy_cost, 2)
    p2p_roi_pct = round((p2p_net_profit / total_buy_cost) * 100.0, 1)

    # 🟢 NIVEL 1: ARBITRAJE PURO CeX (Riesgo Cero / Efectivo Inmediato)
    # Condición: cex_cash_net >= 12.0 y (cex_cash_net / total_buy_cost) >= 0.18 y fraud_risk_score <= 2
    if cex_cash_net >= 12.0 and (cex_cash_net / total_buy_cost) >= 0.18 and fraud_risk_score <= 2:
        return {
            "deal_tier": 1,
            "tier_code": "NIVEL_1",
            "tier_label": "🟢 NIVEL 1: ARBITRAJE CeX",
            "cex_cash_net": cex_cash_net,
            "cex_coverage_pct": cex_coverage_pct,
            "p2p_net_profit": p2p_net_profit,
            "p2p_roi_pct": p2p_roi_pct,
            "is_deal": True
        }

    # 🔵 NIVEL 2: CHOLLO CON COLCHÓN CeX (Alta Rentabilidad P2P + Suelo Garantizado)
    # Condición: (cex_coverage_pct >= 70.0 o cex_voucher_total >= total_buy_cost * 0.90) Y p2p_net_profit >= 25.0 Y p2p_roi_pct >= 35.0
    has_cex_cushion = (cex_coverage_pct >= 70.0) or (cex_voucher_total >= (total_buy_cost * 0.90))
    if has_cex_cushion and p2p_net_profit >= 25.0 and (p2p_roi_pct >= 35.0 or cex_coverage_pct >= 100.0) and fraud_risk_score <= 3:
        return {
            "deal_tier": 2,
            "tier_code": "NIVEL_2",
            "tier_label": f"🔵 NIVEL 2: CHOLLO + COLCHÓN CeX (Cubre {cex_coverage_pct:.0f}%)",
            "cex_cash_net": cex_cash_net,
            "cex_coverage_pct": cex_coverage_pct,
            "p2p_net_profit": p2p_net_profit,
            "p2p_roi_pct": p2p_roi_pct,
            "is_deal": True
        }

    # 🟣 NIVEL 3: OPORTUNIDAD DE MERCADO / LOTE (Reventa Particular Pura)
    # Condición: p2p_net_profit >= 30.0, p2p_roi_pct >= 45.0, buy_confidence >= 8 y fraud_risk_score <= 2
    if p2p_net_profit >= 30.0 and p2p_roi_pct >= 45.0 and buy_confidence >= 8 and fraud_risk_score <= 2:
        return {
            "deal_tier": 3,
            "tier_code": "NIVEL_3",
            "tier_label": "🟣 NIVEL 3: REVENTA P2P",
            "cex_cash_net": cex_cash_net,
            "cex_coverage_pct": cex_coverage_pct,
            "p2p_net_profit": p2p_net_profit,
            "p2p_roi_pct": p2p_roi_pct,
            "is_deal": True
        }

    return {
        "deal_tier": None,
        "tier_code": "REJECT",
        "tier_label": "RECHAZADO (Márgenes insuficientes)",
        "cex_cash_net": cex_cash_net,
        "cex_coverage_pct": cex_coverage_pct,
        "p2p_net_profit": p2p_net_profit,
        "p2p_roi_pct": p2p_roi_pct,
        "is_deal": False
    }


def is_price_cap_radar(target) -> bool:
    """Radar que avisa por tope de chollo por modelo: config.json -> targets[].alert_rule = "price_cap"."""
    return isinstance(target, dict) and str(target.get("alert_rule") or "").strip().lower() == "price_cap"


def _evaluate_price_cap_deal(price, landed_cost, target, ai_data, cex_data, cap, cap_rule, ai_est_price,
                             vis_conf, mode):
    """Veredicto de un radar «price_cap» ya validado por la IA (modelo correcto, sin defectos).

    - Aprueba si price <= tope del submodelo identificado; no hay zona de regateo.
    - Precio de referencia: ref_price del submodelo -> estimación de la IA -> PVP de CeX -> el propio precio.
    - Nota 10 (compra asistida) solo si el efectivo de CeX cubre el coste puesto en casa + 12 € (arbitraje
      real de nivel 1) y el radar no es personal; si no, 9 cuando el precio queda <= 85 % del tope y 8 en el resto.
    """
    ref_price = float((cap_rule or {}).get("ref_price") or 0)
    cex_cash = float((cex_data or {}).get("cash") or 0) if isinstance(cex_data, dict) else 0.0
    cex_sell = float((cex_data or {}).get("sell") or 0) if isinstance(cex_data, dict) else 0.0
    optimal_price = round(ref_price or ai_est_price or cex_sell or float(price or 0), 2)
    net = round(optimal_price - float(landed_cost or 0), 2)
    ai_data["price_cap"] = cap
    ai_data["ref_price"] = optimal_price
    ai_data["recommended_offer"] = 0

    if price > cap:
        return False, 5, optimal_price, net, 0.0, f"Precio {price:.0f}€ por encima del tope de chollo ({cap:.0f}€)"

    ai_data["price_cap_hit"] = True
    if optimal_price >= 150.0 and 0 < price < 0.35 * optimal_price:
        ai_data["deal_score"] = 7
        ai_data["deal_type"] = "high_risk_opportunity"
        ai_data["is_anomalously_low"] = True
        return True, 7, optimal_price, net, 0.0, "OK_PRECIO_ANOMALO"

    if mode != "personal" and vis_conf == "alta" and cex_cash >= float(landed_cost or 0) + 12.0:
        score = 10
    elif price <= 0.85 * cap:
        score = 9
    else:
        score = 8
    ai_data["deal_score"] = score
    ai_data["deal_type"] = "direct_chollo"
    return True, score, optimal_price, net, 0.0, "OK_TOPE_CHOLLO"


def evaluate_deal_math_and_score(
    price, landed_cost, target, ai_data, cex_data,
    min_profit=None, min_personal_savings=25.0, min_score=8, filter_pro_seller=True,
    config=None, conn=None
):
    """
    Motor Matemático Dual v4.3 (Compra Directa >=8/10 + Oportunidad de Chollo mediante Oferta 6-7/10):
    1. Si la IA detecta defectos, estafas, faltan piezas o confianza visual baja -> RECHAZADO SIEMPRE.
    2. Evalúa primero si al precio actual es un CHOLLO DIRECTO (`score >= 8`, amortizado en CeX y con beneficio >= min_profit).
    3. Si no llega a >=8 al precio actual pero el producto es 100% válido, calcula la OFERTA RECOMENDADA (`recommended_offer`)
       que garantiza amortización en CeX y beneficio neto >= `min_profit`. Si la rebaja necesaria es <= 35% (realista en Vinted/Wallapop),
       lo aprueba como `deal_type = 'offer_opportunity'` (nota 6 o 7/10) con su cabecera propia de Oportunidad de Chollo.
    """
    if not ai_data or not isinstance(ai_data, dict):
        return False, 1, 0.0, 0.0, 0.0, "Fallo en respuesta de IA"

    mode = target.get("mode", "resale")
    is_valid = bool(ai_data.get("is_valid_deal", False))
    is_pro = bool(ai_data.get("is_pro_seller", False)) if filter_pro_seller else False
    has_defect = bool(ai_data.get("has_defect_or_missing_parts", False))
    vis_conf = str(ai_data.get("visual_confidence") or "media").lower().strip()
    identified = str(ai_data.get("identified_model") or "").strip()

    if not is_valid:
        return False, 1, 0.0, 0.0, 0.0, (ai_data.get("reject_reason") or "Descartado por inspección IA")
    if is_pro:
        return False, 2, 0.0, 0.0, 0.0, "Tienda o vendedor profesional"
    if has_defect:
        return False, 2, 0.0, 0.0, 0.0, (ai_data.get("reject_reason") or "Con defectos o faltan piezas clave")
    if vis_conf == "baja":
        return False, 3, 0.0, 0.0, 0.0, (ai_data.get("reject_reason") or "Confianza visual baja en las fotos del anuncio")

    est_fees = max(0.0, round(landed_cost - price, 2))
    direct_max_cap = float(target.get("direct_buy_max_price") or target.get("max_price", 9999))
    id_text = f"{identified} {ai_data.get('cex_search_query', '')}".lower()

    matched_cap_rule = None
    for cap_rule in target.get("submodel_price_caps", []):
        max_sub_p = float(cap_rule.get("max_price", 9999))
        match_tokens = cap_rule.get("match_any", [])
        unless_tokens = cap_rule.get("unless_any", [])
        if any(_token_in_text(mt, id_text, prefix=True) for mt in match_tokens):
            if not (unless_tokens and any(_token_in_text(ut, id_text, prefix=True) for ut in unless_tokens)):
                if max_sub_p <= 5:
                    return False, 1, 0.0, 0.0, 0.0, f"Submodelo '{identified}' bloqueado por configuración"
                if matched_cap_rule is None or max_sub_p < direct_max_cap:
                    matched_cap_rule = cap_rule
                direct_max_cap = min(direct_max_cap, max_sub_p)

    if target.get("require_submodel_match") and matched_cap_rule is None:
        return False, 3, 0.0, 0.0, 0.0, f"Modelo '{identified or 'sin identificar'}' fuera de los buscados por el radar"

    ai_est_price = float(ai_data.get("estimated_resale_price", 0) or 0)
    allow_offers = bool(target.get("offer_sniping", True))
    max_haggle_discount_pct = float(target.get("max_haggle_discount_pct", 35.0))

    # ==================== TOPE DE CHOLLO POR MODELO (alert_rule = "price_cap") ====================
    # El usuario fija para cada modelo el precio de chollo (max_price) y el precio al que suele
    # venderse (ref_price). Se avisa si el precio no supera el tope, sin exigir margen mínimo.
    if is_price_cap_radar(target):
        return _evaluate_price_cap_deal(price, landed_cost, target, ai_data, cex_data,
                                        direct_max_cap, matched_cap_rule, ai_est_price, vis_conf, mode)

    # ==================== MODO COMPRA PERSONAL (SERVIDOR HOMELAB) ====================
    if mode == "personal":
        optimal_price = ai_est_price if ai_est_price > 0 else (cex_data["sell"] if cex_data else price)
        best_net_profit = round(optimal_price - landed_cost, 2)
        req_margin = float(target.get("min_savings_eur", min_personal_savings))

        if price <= direct_max_cap and best_net_profit >= req_margin:
            # P7-3: Freno de inverosimilitud para modo personal (seguro ante cex_data None)
            ref_val = float(((cex_data.get("cash", 0) or cex_data.get("sell", 0)) if cex_data else 0) or optimal_price)
            is_anomalously_low = bool(ref_val >= 150.0 and price > 0 and price < (0.35 * ref_val))
            if is_anomalously_low:
                score = 7
                ai_data["deal_score"] = score
                ai_data["deal_type"] = "high_risk_opportunity"
                ai_data["is_anomalously_low"] = True
                ai_data["recommended_offer"] = 0
                return True, score, optimal_price, best_net_profit, 0.0, "OK_PRECIO_ANOMALO"

            roi_pct = (best_net_profit / max(landed_cost, 1.0)) * 100.0
            if vis_conf == "alta" and best_net_profit >= 45 and roi_pct >= 50:
                score = 10
            elif best_net_profit >= 32 and roi_pct >= 35:
                score = 9
            else:
                score = 8
            ai_data["deal_score"] = score
            ai_data["deal_type"] = "direct_chollo"
            ai_data["recommended_offer"] = 0
            return True, score, optimal_price, best_net_profit, 0.0, "OK"

        if allow_offers and optimal_price > (req_margin + est_fees + 10):
            target_offer = int(min(direct_max_cap, round(optimal_price - req_margin - est_fees)))
            if 12 <= target_offer < price:
                disc_pct = ((price - target_offer) / price) * 100.0
                if disc_pct <= max_haggle_discount_pct:
                    offer_landed = round(target_offer + est_fees, 2)
                    offer_profit = round(optimal_price - offer_landed, 2)
                    score = 7 if disc_pct <= 20.0 else 6
                    ai_data["deal_score"] = score
                    ai_data["deal_type"] = "offer_opportunity"
                    ai_data["recommended_offer"] = target_offer
                    ai_data["offer_landed_cost"] = offer_landed
                    ai_data["offer_discount_pct"] = round(disc_pct)
                    return True, score, optimal_price, offer_profit, 0.0, "OPORTUNIDAD_OFERTA"

        return False, 5, optimal_price, best_net_profit, 0.0, f"Ahorro insuficiente (+{best_net_profit:.0f}€ < +{req_margin:.0f}€)"

    # ==================== MODO REVENTA CON RESPALDO CEX Y MERCADO P2P (3 NIVELES v5.2) ====================
    missing_charger = bool(ai_data.get("missing_original_charger", False))
    charger_penalty = 12.0 if missing_charger else 0.0
    effective_cost = round(landed_cost + charger_penalty, 2)

    cex_cash = float(cex_data["cash"]) if (cex_data and cex_data.get("cash")) else 0.0
    cex_voucher = float(cex_data["voucher"]) if (cex_data and cex_data.get("voucher")) else 0.0
    cex_sell = float(cex_data["sell"]) if (cex_data and cex_data.get("sell")) else 0.0

    # P7-2: Penalización si es cartucho suelto (sin caja)
    is_retro_game = target.get("id") == "pokemon_ds_gba" or (cex_data and "juegos" in str(cex_data.get("category", "")).lower())
    includes_box = bool(ai_data.get("includes_original_box", True))
    cex_bname = str(cex_data.get("box_name", "")).lower() if cex_data else ""
    case_penalty = 12.0 if (is_retro_game and not includes_box and "sin caja" not in cex_bname) else 0.0
    ai_data["case_penalty"] = case_penalty

    cex_sell_effective = max(0.0, cex_sell - case_penalty)
    if cex_sell_effective > 0:
        optimal_price = round(min(ai_est_price if ai_est_price > 0 else math.inf, cex_sell_effective * .85), 2)
        valuation_anchor, valuation_confidence = "cex_sell", "alta"
    else:
        submodel_key = f"{target.get('id', '')}:{identified.strip().lower()}"
        stats = get_local_market_stats(submodel_key, days=14, conn=conn) if identified else {}
        if stats.get("count", 0) >= 5 and stats.get("p75", 0) > 0:
            optimal_price = round(min(ai_est_price if ai_est_price > 0 else math.inf, stats["p75"] * 1.15), 2)
            valuation_anchor, valuation_confidence = "asking_p75", "media"
        else:
            optimal_price = ai_est_price
            valuation_anchor, valuation_confidence = "ai_only", "baja"
    ai_data["valuation_confidence"] = valuation_confidence
    ai_data["valuation"] = {"ai_est": ai_est_price, "cex_sell": cex_sell, "cex_cash": cex_cash,
                            "anchor": valuation_anchor, "optimal": optimal_price, "confidence": valuation_confidence}

    vis_score_num = 10 if vis_conf == "alta" else (8 if vis_conf == "media" else 4)
    fraud_risk_num = int(ai_data.get("fraud_risk_score", 0) or 0)

    # Clasificación en 3 Niveles Oficiales v5.2
    tier_res = classify_deal_tier(
        total_buy_cost=effective_cost,
        cex_cash_total=max(0.0, cex_cash - case_penalty),
        cex_voucher_total=max(0.0, cex_voucher - case_penalty),
        estimated_market_value=optimal_price,
        fraud_risk_score=fraud_risk_num,
        buy_confidence=vis_score_num
    )

    ai_data["deal_tier"] = tier_res["deal_tier"]
    ai_data["tier_code"] = tier_res["tier_code"]
    ai_data["deal_tier_label"] = tier_res["tier_label"]
    ai_data["cex_cash_net"] = tier_res["cex_cash_net"]
    ai_data["cex_coverage_pct"] = tier_res["cex_coverage_pct"]
    ai_data["p2p_net_profit"] = tier_res["p2p_net_profit"]
    ai_data["p2p_roi_pct"] = tier_res["p2p_roi_pct"]

    # 1. ¿Es un CHOLLO DIRECTO (NIVEL 1, 2 o 3) al precio actual?
    if tier_res["is_deal"] and price <= direct_max_cap:
        # Freno de inverosimilitud (Anti-Anzuelo)
        is_anomalously_low = bool(cex_cash >= 150.0 and price > 0 and price < (0.45 * cex_cash))
        if is_anomalously_low:
            score = 7
            ai_data["deal_score"] = score
            ai_data["deal_type"] = "high_risk_opportunity"
            ai_data["is_anomalously_low"] = True
            ai_data["recommended_offer"] = 0
            return True, score, optimal_price, tier_res["p2p_net_profit"], charger_penalty, "OK_PRECIO_ANOMALO"

        if tier_res["deal_tier"] == 1:
            score = 10
            best_profit = tier_res["cex_cash_net"]
        elif tier_res["deal_tier"] == 2:
            score = 9
            best_profit = tier_res["p2p_net_profit"]
        else:
            score = 8
            best_profit = tier_res["p2p_net_profit"]

        ai_data["deal_score"] = score
        ai_data["deal_type"] = "direct_chollo"
        ai_data["recommended_offer"] = 0
        return True, score, optimal_price, best_profit, charger_penalty, f"OK_{tier_res['tier_code']}"

    # 2. Evaluación como OPORTUNIDAD DE CHOLLO (HACER OFERTA)
    if config is not None:
        req_margin = resolve_min_profit(target, config=config, default=(35.0 if min_profit is None else float(min_profit)))
    elif min_profit is not None:
        req_margin = resolve_min_profit(target, config={"min_net_profit_eur": float(min_profit)}, default=float(min_profit))
    else:
        req_margin = resolve_min_profit(target, config=None, default=35.0)
    net_optimal_p2p = optimal_price * 0.92
    if allow_offers and net_optimal_p2p > (req_margin + est_fees + 10):
        target_offer = int(min(direct_max_cap, math.floor(net_optimal_p2p - req_margin - est_fees)))
        if 12 <= target_offer < price:
            disc_pct = ((price - target_offer) / price) * 100.0
            if 6.0 <= disc_pct <= max_haggle_discount_pct:
                offer_landed = round(target_offer + est_fees, 2)
                offer_profit = round((optimal_price * 0.92) - offer_landed, 2)
                if offer_profit >= req_margin:
                    score = 7 if disc_pct <= 20.0 else 6
                    ai_data["deal_score"] = score
                    ai_data["deal_type"] = "offer_opportunity"
                    ai_data["recommended_offer"] = target_offer
                    ai_data["offer_landed_cost"] = offer_landed
                    ai_data["offer_discount_pct"] = round(disc_pct)
                    return True, score, optimal_price, offer_profit, charger_penalty, "OPORTUNIDAD_OFERTA"

    return (
        False, 5, optimal_price, tier_res["p2p_net_profit"], charger_penalty,
        f"Márgenes insuficientes ({tier_res['tier_label']})"
    )


# ==================== GUARDADO DE KIT Y REGISTRO EN BD ====================

def build_kit_folder_name(platform, item_id, ai_data):
    model_slug = re.sub(r"[^a-zA-Z0-9_-]", "_", (ai_data or {}).get("identified_model", "item"))[:28]
    plat_tag = platform.upper()[:6]
    return f"{datetime.now().strftime('%Y%m%d_%H%M')}_{plat_tag}_{model_slug}_{item_id}"


def save_resale_kit(kit_folder, platform, item_id, title, item_url, ai_data, optimal_price, landed_cost, enhanced_photos, image_urls=None):
    kit_path = os.path.join(KITS_DIR, kit_folder)
    os.makedirs(kit_path, exist_ok=True)

    clean_title = re.sub(r"\s+", " ", (title or "").strip())
    identified = re.sub(r"\s+", " ", ((ai_data or {}).get("identified_model") or clean_title).strip())
    seo_title = identified[:48]
    tip = re.sub(r"\s+", " ", ((ai_data or {}).get("value_add_tip") or "Venta rápida en 48h").strip())
    visual_notes = re.sub(r"\s+", " ", ((ai_data or {}).get("visual_notes") or "").strip())

    txt_content = (
        f"=== KIT DE REVENTA ({platform.upper()} • BOTI SNIPER v4.3) ===\n"
        f"Producto original: {clean_title}\n"
        f"Modelo identificado: {identified}\n"
        f"Inspección visual IA: {visual_notes}\n"
        f"URL origen: {item_url}\n"
        f"Coste real en casa: {landed_cost:.0f}€\n"
        f"Precio óptimo recomendado en Wallapop: {optimal_price:.0f}€\n"
        f"Tip de Valor Añadido: {tip}\n\n"
        f"--- TÍTULO SEO ---\n"
        f"{seo_title}\n"
    )

    with open(os.path.join(kit_path, "ANUNCIO_LISTO.txt"), "w", encoding="utf-8") as f:
        f.write(txt_content)

    meta_obj = {
        "kit_folder": kit_folder,
        "platform": platform.upper(),
        "item_id": str(item_id),
        "title": title,
        "identified_model": (ai_data or {}).get("identified_model", title),
        "visual_notes": visual_notes,
        "item_url": item_url,
        "image_urls": image_urls or [],
        "landed_cost": round(landed_cost, 2),
        "optimal_price": round(optimal_price, 2),
        "seo_title": seo_title,
        "value_add_tip": tip,
        "created_at": datetime.now().isoformat()
    }
    with open(os.path.join(kit_path, "meta.json"), "w", encoding="utf-8") as mf:
        json.dump(meta_obj, mf, ensure_ascii=False, indent=2)

    for i, p_bytes in enumerate(enhanced_photos or [], start=1):
        with open(os.path.join(kit_path, f"foto_{i}_limpia.jpg"), "wb") as f:
            f.write(p_bytes)

    return kit_folder


# ==================== CARTERA: COMPRAS, VENTAS E HISTORIAL DESHACIBLE ====================
# Estados de un deal: alerted -> bought -> sold, o alerted -> discarded, o bought -> cancelled
# (la compra no llegó a hacerse). Cada cambio guarda una foto previa de la fila en deal_events,
# así que cualquier acción (incluido borrar) se puede deshacer.

DEAL_STATUS_LABELS = {
    "alerted": "🔔 Alertado",
    "bought": "📦 En stock",
    "sold": "✅ Vendido",
    "discarded": "🚫 Descartado",
    "cancelled": "↩️ Compra cancelada",
}


def ensure_deal_events_table(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS deal_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            deal_id TEXT,
            action TEXT,
            old_status TEXT,
            new_status TEXT,
            snapshot_json TEXT,
            note TEXT DEFAULT '',
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_deal_events_deal ON deal_events(deal_id, id)")


def get_deal(conn, deal_id):
    c = conn.cursor()
    c.execute("SELECT * FROM deals WHERE deal_id = ?", (str(deal_id),))
    row = c.fetchone()
    if not row:
        return None
    return dict(zip([d[0] for d in c.description], row))


def _log_deal_event(conn, deal_id, action, old_status, new_status, snapshot, note=""):
    ensure_deal_events_table(conn)
    cur = conn.execute(
        "INSERT INTO deal_events (deal_id, action, old_status, new_status, snapshot_json, note) VALUES (?, ?, ?, ?, ?, ?)",
        (str(deal_id), action, old_status, new_status,
         json.dumps(snapshot, ensure_ascii=False, default=str) if snapshot else "", str(note or "")[:300])
    )
    return cur.lastrowid


def _require_deal(conn, deal_id, allowed_status=None):
    deal = get_deal(conn, deal_id)
    if not deal:
        raise ValueError("No existe ese anuncio en la base de datos.")
    if allowed_status and deal.get("status") not in allowed_status:
        current = DEAL_STATUS_LABELS.get(deal.get("status"), deal.get("status"))
        raise ValueError(f"El anuncio está en estado {current}; esta acción no aplica.")
    return deal


def mark_deal_bought(conn, deal_id, bought_price, notes=None):
    """Registra la compra con el precio realmente pagado (envío incluido)."""
    deal = _require_deal(conn, deal_id, allowed_status=("alerted", "discarded", "cancelled", "bought"))
    price_val = float(bought_price)
    if price_val <= 0:
        raise ValueError("El precio de compra debe ser mayor que 0 €.")
    conn.execute(
        """UPDATE deals SET status = 'bought', bought_price = ?,
               bought_at = CASE WHEN status = 'bought' AND bought_at IS NOT NULL THEN bought_at ELSE CURRENT_TIMESTAMP END,
               notes = COALESCE(?, notes), status_changed_at = CURRENT_TIMESTAMP
           WHERE deal_id = ?""",
        (price_val, (notes.strip() if isinstance(notes, str) and notes.strip() else None), deal["deal_id"])
    )
    _log_deal_event(conn, deal["deal_id"], "buy", deal.get("status"), "bought", deal)
    conn.commit()
    return get_deal(conn, deal["deal_id"])


def create_manual_deal(conn, title, bought_price, target_price=None, platform="MANUAL", notes="", item_url=""):
    """Compra hecha fuera de los radares."""
    price_val = float(bought_price)
    if price_val <= 0:
        raise ValueError("El precio de compra debe ser mayor que 0 €.")
    deal_id = f"MAN_{int(time.time() * 1000)}"
    target_val = float(target_price) if target_price and float(target_price) > 0 else round(price_val * 1.35, 2)
    conn.execute(
        """INSERT INTO deals (deal_id, platform, title, identified_model, price, landed_cost, bought_price,
                              optimal_price, status, mode, notes, item_url, bought_at, status_changed_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'bought', 'resale', ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)""",
        (deal_id, str(platform or "MANUAL").upper()[:20], title.strip()[:200], title.strip()[:120],
         price_val, price_val, price_val, target_val, str(notes or "")[:500], str(item_url or ""))
    )
    _log_deal_event(conn, deal_id, "create_manual", None, "bought", None)
    conn.commit()
    return get_deal(conn, deal_id)


def cancel_deal_purchase(conn, deal_id, reason=""):
    """La compra no se llegó a realizar: sale del stock y de las estadísticas, pero queda en el historial."""
    deal = _require_deal(conn, deal_id, allowed_status=("bought",))
    note_txt = f"Compra cancelada: {reason.strip()}" if reason and reason.strip() else "Compra cancelada"
    conn.execute(
        """UPDATE deals SET status = 'cancelled', status_changed_at = CURRENT_TIMESTAMP,
               notes = TRIM(COALESCE(notes, '') || CASE WHEN COALESCE(notes, '') = '' THEN '' ELSE ' | ' END || ?)
           WHERE deal_id = ?""",
        (note_txt[:200], deal["deal_id"])
    )
    _log_deal_event(conn, deal["deal_id"], "cancel_purchase", "bought", "cancelled", deal, reason)
    conn.commit()
    return get_deal(conn, deal["deal_id"])


def mark_deal_sold(conn, deal_id, sold_price, sale_fees=0.0):
    deal = _require_deal(conn, deal_id, allowed_status=("bought", "sold"))
    sold_val = float(sold_price)
    fees_val = max(0.0, float(sale_fees or 0.0))
    if sold_val <= 0:
        raise ValueError("El precio de venta debe ser mayor que 0 €.")
    bought_val = float(deal.get("bought_price") or 0.0) or float(deal.get("landed_cost") or deal.get("price") or 0.0)
    conn.execute(
        """UPDATE deals SET status = 'sold', sold_price = ?, sale_fees = ?, bought_price = ?,
               sold_at = CURRENT_TIMESTAMP, status_changed_at = CURRENT_TIMESTAMP
           WHERE deal_id = ?""",
        (sold_val, fees_val, bought_val, deal["deal_id"])
    )
    _log_deal_event(conn, deal["deal_id"], "sell", deal.get("status"), "sold", deal)
    conn.commit()
    return get_deal(conn, deal["deal_id"])


def update_deal_fields(conn, deal_id, bought_price=None, sold_price=None, target_price=None, notes=None, sale_fees=None):
    """Corrige datos de un deal sin cambiar su estado."""
    deal = _require_deal(conn, deal_id)
    sets, params = [], []
    for col, val in (("bought_price", bought_price), ("sold_price", sold_price),
                     ("optimal_price", target_price), ("sale_fees", sale_fees)):
        if val is not None:
            if float(val) < 0:
                raise ValueError("Los importes no pueden ser negativos.")
            sets.append(f"{col} = ?")
            params.append(float(val))
    if notes is not None:
        sets.append("notes = ?")
        params.append(str(notes)[:500])
    if not sets:
        raise ValueError("No has indicado ningún campo que cambiar.")
    conn.execute(f"UPDATE deals SET {', '.join(sets)} WHERE deal_id = ?", params + [deal["deal_id"]])
    _log_deal_event(conn, deal["deal_id"], "edit", deal.get("status"), deal.get("status"), deal)
    conn.commit()
    return get_deal(conn, deal["deal_id"])


def delete_deal(conn, deal_id):
    """Borra el deal. Se guarda una copia en deal_events para poder deshacerlo."""
    deal = _require_deal(conn, deal_id)
    _log_deal_event(conn, deal["deal_id"], "delete", deal.get("status"), None, deal)
    conn.execute("DELETE FROM deals WHERE deal_id = ?", (deal["deal_id"],))
    conn.commit()
    return deal


def _restore_deal_snapshot(conn, snapshot):
    cols = [r[1] for r in conn.execute("PRAGMA table_info(deals)").fetchall()]
    data = {k: v for k, v in snapshot.items() if k in cols}
    if "deal_id" not in data:
        raise ValueError("La copia guardada está incompleta.")
    names = list(data.keys())
    placeholders = ", ".join("?" for _ in names)
    updates = ", ".join(f"{n} = excluded.{n}" for n in names if n != "deal_id")
    conn.execute(
        f"INSERT INTO deals ({', '.join(names)}) VALUES ({placeholders}) "
        f"ON CONFLICT(deal_id) DO UPDATE SET {updates}",
        [data[n] for n in names]
    )


def undo_last_deal_change(conn, deal_id=None):
    """Deshace el último cambio de un deal (o el último cambio global si deal_id es None),
    incluido un borrado. Devuelve (accion_deshecha, deal_restaurado)."""
    ensure_deal_events_table(conn)
    # Pila: el último cambio aún no deshecho (cada 'undo' guarda en note el id del evento que revirtió)
    q = ("SELECT id, deal_id, action, snapshot_json FROM deal_events WHERE action != 'undo' "
         "AND CAST(id AS TEXT) NOT IN (SELECT note FROM deal_events WHERE action = 'undo')")
    params = []
    if deal_id:
        q += " AND deal_id = ?"
        params.append(str(deal_id))
    q += " ORDER BY id DESC LIMIT 1"
    row = conn.execute(q, params).fetchone()
    if not row:
        raise ValueError("No hay cambios que deshacer.")
    ev_id, ev_deal, action, snap_json = row
    current = get_deal(conn, ev_deal)
    if action == "create_manual":
        conn.execute("DELETE FROM deals WHERE deal_id = ?", (ev_deal,))
    else:
        if not snap_json:
            raise ValueError("Ese cambio no guardó copia y no se puede deshacer.")
        _restore_deal_snapshot(conn, json.loads(snap_json))
    restored = get_deal(conn, ev_deal)
    _log_deal_event(conn, ev_deal, "undo", (current or {}).get("status"), (restored or {}).get("status"),
                    current, note=str(ev_id))
    conn.commit()
    return action, restored


def get_portfolio_summary(conn):
    """Resumen de cartera: stock, capital invertido, ventas, beneficio neto (con comisiones) y del mes."""
    c = conn.cursor()
    c.execute(
        """SELECT deal_id, platform, COALESCE(NULLIF(identified_model, ''), title, deal_id), bought_price,
                  optimal_price, mode, COALESCE(bought_at, created_at), item_url, COALESCE(notes, '')
           FROM deals WHERE status = 'bought' ORDER BY COALESCE(bought_at, created_at) DESC"""
    )
    stock = []
    for did, plat, name, b_p, o_p, mode, b_at, url, notes in c.fetchall():
        b_p = float(b_p or 0)
        o_p = float(o_p or 0) or round(b_p * 1.35, 2)
        days_in_stock = None
        try:
            days_in_stock = max(0, (datetime.now() - datetime.fromisoformat(str(b_at)[:19])).days)
        except Exception:
            pass
        stock.append({"deal_id": did, "platform": plat or "", "model": str(name).strip(), "bought_price": b_p,
                      "optimal_price": o_p, "mode": mode or "resale", "bought_at": b_at, "item_url": url or "",
                      "notes": notes, "days_in_stock": days_in_stock})

    def _agg(where):
        c.execute(
            f"""SELECT COUNT(*), COALESCE(SUM(bought_price), 0), COALESCE(SUM(sold_price), 0),
                       COALESCE(SUM(sale_fees), 0) FROM deals WHERE status = 'sold' {where}"""
        )
        n, cost, rev, fees = c.fetchone()
        cost, rev, fees = float(cost), float(rev), float(fees)
        profit = rev - cost - fees
        return {"count": int(n), "cost": cost, "revenue": rev, "fees": fees, "profit": profit,
                "roi": (profit / cost * 100.0) if cost > 0 else 0.0}

    total = _agg("")
    month = _agg("AND COALESCE(sold_at, created_at) >= datetime('now', 'start of month')")
    c.execute(
        """SELECT deal_id, COALESCE(NULLIF(identified_model, ''), title, deal_id), platform, bought_price,
                  sold_price, COALESCE(sale_fees, 0), COALESCE(sold_at, created_at)
           FROM deals WHERE status = 'sold' ORDER BY COALESCE(sold_at, created_at) DESC LIMIT 5"""
    )
    recent_sold = [
        {"deal_id": r[0], "model": str(r[1]).strip(), "platform": r[2] or "", "bought_price": float(r[3] or 0),
         "sold_price": float(r[4] or 0), "sale_fees": float(r[5] or 0), "sold_at": r[6]}
        for r in c.fetchall()
    ]
    resale_stock = [s for s in stock if s["mode"] != "personal"]
    invested = sum(s["bought_price"] for s in stock)
    latent = sum(max(0.0, s["optimal_price"] - s["bought_price"]) for s in resale_stock)
    return {"stock": stock, "invested": invested, "latent_profit": latent,
            "latent_roi": (latent / invested * 100.0) if invested > 0 else 0.0,
            "sold": total, "month": month, "recent_sold": recent_sold}


def search_deals(conn, text="", statuses=None, limit=25, offset=0):
    """Busca deals por texto (título, modelo, ID o URL) y estado. Devuelve (filas, total)."""
    where, params = [], []
    if statuses:
        where.append(f"status IN ({', '.join('?' for _ in statuses)})")
        params.extend(statuses)
    for w in [w for w in re.split(r"\s+", (text or "").strip()) if w][:4]:
        where.append("(title LIKE ? OR identified_model LIKE ? OR deal_id LIKE ? OR item_id = ? OR item_url LIKE ?)")
        kw = f"%{w}%"
        params.extend([kw, kw, kw, w, kw])
    where_sql = ("WHERE " + " AND ".join(where)) if where else ""
    c = conn.cursor()
    c.execute(f"SELECT COUNT(*) FROM deals {where_sql}", params)
    total = int(c.fetchone()[0])
    c.execute(
        f"""SELECT deal_id, platform, COALESCE(NULLIF(identified_model, ''), title, deal_id), status, price,
                   bought_price, sold_price, optimal_price, item_url,
                   COALESCE(status_changed_at, created_at), created_at
            FROM deals {where_sql}
            ORDER BY COALESCE(status_changed_at, created_at) DESC LIMIT ? OFFSET ?""",
        params + [int(limit), int(offset)]
    )
    cols = ["deal_id", "platform", "model", "status", "price", "bought_price", "sold_price",
            "optimal_price", "item_url", "updated_at", "created_at"]
    return [dict(zip(cols, r)) for r in c.fetchall()], total


def count_stale_alerts(conn, days=30):
    return int(conn.execute(
        "SELECT COUNT(*) FROM deals WHERE status IN ('alerted', 'discarded') AND created_at < datetime('now', ?)",
        (f"-{int(days)} days",)
    ).fetchone()[0])


def purge_stale_alerts(conn, days=30):
    """Borra alertas viejas que nunca se compraron. Compras, ventas y cancelaciones se conservan."""
    cur = conn.execute(
        "DELETE FROM deals WHERE status IN ('alerted', 'discarded') AND created_at < datetime('now', ?)",
        (f"-{int(days)} days",)
    )
    conn.commit()
    return cur.rowcount


def export_deals_csv(conn, statuses=("bought", "sold", "cancelled")):
    import csv
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(["deal_id", "estado", "plataforma", "producto", "precio_anuncio", "precio_compra", "fecha_compra",
                "precio_venta", "comisiones_venta", "fecha_venta", "beneficio_neto", "objetivo_venta", "notas", "url"])
    q = f"""SELECT deal_id, status, platform, COALESCE(NULLIF(identified_model, ''), title), price, bought_price,
                   bought_at, sold_price, COALESCE(sale_fees, 0), sold_at, optimal_price, COALESCE(notes, ''), item_url
            FROM deals WHERE status IN ({', '.join('?' for _ in statuses)})
            ORDER BY COALESCE(bought_at, created_at)"""
    for r in conn.execute(q, list(statuses)).fetchall():
        did, st, plat, name, price, b_p, b_at, s_p, fees, s_at, opt, notes, url = r
        profit = (float(s_p or 0) - float(b_p or 0) - float(fees or 0)) if st == "sold" else ""
        w.writerow([did, st, plat, name, price, b_p, b_at or "", s_p if st == "sold" else "", fees if st == "sold" else "",
                    s_at or "", round(profit, 2) if profit != "" else "", opt, notes, url])
    return buf.getvalue()


# ==================== CALIFICACIÓN MANUAL DE ALERTAS (Nivel 1: auditoría del cuello de botella) ====================
# Cada vez que el usuario califica una alerta se guarda una fila nueva (la última manda) con su veredicto,
# los motivos marcados, su nota libre y una foto de lo que el sistema creía en ese momento (precio, margen,
# vendedor...). Así el dataset sirve para el análisis aunque la alerta se borre o se re-alerte después.

FEEDBACK_VERDICTS = {
    "good": "👍 Lo compraría",
    "risky": "🤔 Dudoso / con riesgo",
    "bad": "👎 No vale",
}

# (código, etiqueta, emoji). Máximo 25 por limitación de los menús de Discord.
FEEDBACK_REASONS = [
    ("seller_new", "Vendedor nuevo / 0 ventas / 0 valoraciones", "🆕"),
    ("seller_bad", "Vendedor con mala reputación", "👤"),
    ("scam_signs", "Señales de estafa (pago fuera, WhatsApp, texto raro)", "🚩"),
    ("stock_photos", "Fotos de internet / robadas / genéricas", "🖼️"),
    ("not_working_proof", "No se ve funcionando (pantalla apagada, sin encender)", "📴"),
    ("few_photos", "Pocas fotos o de mala calidad", "📷"),
    ("defect", "Defecto, piezas que faltan o para piezas", "🔧"),
    ("ambiguous", "Descripción ambigua / modelo sin confirmar", "❓"),
    ("wrong_model", "Modelo o variante mal identificado por la IA", "🏷️"),
    ("cex_wrong", "Precio CeX de referencia incorrecto", "🏪"),
    ("margin_inflated", "El margen real es menor que el estimado", "💸"),
    ("price_not_deal", "El precio no es chollo (es el de mercado)", "📈"),
    ("shipping_cost", "Envío, país o distancia no compensan", "🚚"),
    ("already_sold", "Ya vendido o reservado al abrirlo", "⏱️"),
    ("too_slow", "Me llegó tarde / mucha competencia", "🐢"),
    ("no_reply", "El vendedor no responde o rechaza la oferta", "🙅"),
    ("duplicate", "Duplicado de otra alerta", "🔁"),
    ("not_interested", "No me interesa este producto o categoría", "😐"),
    ("no_capital_time", "Ahora no tengo capital o tiempo", "💰"),
    ("good_price", "Precio muy bueno de verdad", "🔥"),
    ("trusted_seller", "Vendedor fiable", "✅"),
    ("contacted", "Contactado / en negociación", "🤝"),
    ("bought_it", "Lo compré", "🛒"),
]
# F0.4: motivos de error específicos de los botones rápidos (no caben en el menú clásico de 25 opciones).
FEEDBACK_EXTRA_REASONS = [
    ("bundle_wrong", "Inventario del lote mal (faltan, sobran o inventados)", "📦"),
    ("condition_wrong", "Estado o funcionamiento mal valorado", "🩹"),
    ("resale_wrong", "Precio de reventa P2P mal estimado", "📉"),
    ("evidence_insufficient", "Evidencia insuficiente para decidir", "🔍"),
]
FEEDBACK_REASON_LABELS = {code: f"{emoji} {label}" for code, label, emoji in FEEDBACK_REASONS + FEEDBACK_EXTRA_REASONS}

# F0.4: tres dimensiones independientes. NULL = no se preguntó (todas las filas anteriores a F0.4);
# "unknown" = el propietario no lo puede evaluar. El feedback antiguo NUNCA se convierte en estas etiquetas.
FEEDBACK_AXES = ("identification_ok", "opportunity_real", "on_time")
FEEDBACK_AXIS_VALUES = ("yes", "no", "unknown")
FEEDBACK_AXIS_LABELS = {
    "identification_ok": "Identificación y valoración correctas",
    "opportunity_real": "Oportunidad económica real",
    "on_time": "Alerta a tiempo",
}
FEEDBACK_WRONG_VALUATION_REASONS = ("wrong_model", "bundle_wrong", "condition_wrong", "cex_wrong", "resale_wrong",
                                    "margin_inflated", "price_not_deal")
FEEDBACK_SUSPICIOUS_REASONS = ("scam_signs", "stock_photos", "not_working_proof", "few_photos", "ambiguous",
                               "seller_new", "seller_bad", "evidence_insufficient")
# Acción rápida -> veredicto clásico (compatibilidad: verdict es NOT NULL) y ejes que implica.
FEEDBACK_QUICK_ACTIONS = {
    "good_deal": {"label": "Buen chollo", "emoji": "🎯", "verdict": "good", "reason_choices": (),
                  "axes": {"identification_ok": "yes", "opportunity_real": "yes", "on_time": "yes"}},
    "good_late": {"label": "Buen chollo, pero tarde", "emoji": "🐢", "verdict": "good", "reason_choices": (),
                  "axes": {"identification_ok": "yes", "opportunity_real": "yes", "on_time": "no"}},
    "wrong_valuation": {"label": "Valoración incorrecta", "emoji": "🏷️", "verdict": "bad",
                        "reason_choices": FEEDBACK_WRONG_VALUATION_REASONS,
                        "axes": {"identification_ok": "no", "opportunity_real": "unknown", "on_time": "unknown"}},
    "suspicious": {"label": "Sospechoso / poca evidencia", "emoji": "🚩", "verdict": "risky",
                   "reason_choices": FEEDBACK_SUSPICIOUS_REASONS,
                   "axes": {"identification_ok": "unknown", "opportunity_real": "unknown", "on_time": "unknown"}},
}
FEEDBACK_FEATURES_VERSION = 1

# Campos de la alerta que se copian en cada calificación (lo que el sistema "creía" al alertar)
_FEEDBACK_SNAPSHOT_FIELDS = (
    "platform", "item_id", "radar_id", "radar_name", "title", "identified_model", "price", "landed_cost", "fees",
    "optimal_price", "net_profit", "deal_score", "deal_type", "recommended_offer", "cex_box_name", "cex_cash",
    "cex_voucher", "cex_sell", "seller_city", "is_local", "visual_notes", "item_url", "status", "created_at",
)


def ensure_alert_feedback_table(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS alert_feedback (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            deal_id TEXT NOT NULL,
            verdict TEXT NOT NULL,
            reasons TEXT DEFAULT '',
            note TEXT DEFAULT '',
            platform TEXT,
            radar_id TEXT,
            price REAL,
            net_profit REAL,
            deal_type TEXT,
            minutes_since_alert REAL,
            snapshot_json TEXT DEFAULT '',
            source TEXT DEFAULT 'discord',
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_alert_feedback_deal ON alert_feedback(deal_id, id)")
    # F0.4 (aditivo): tres ejes, acción rápida, revisión, relación con el anuncio y características anonimizadas
    # del momento de la alerta. Las filas antiguas quedan con NULL (label_source NULL = legacy).
    cols = {r[1] for r in conn.execute("PRAGMA table_info(alert_feedback)")}
    for name, decl in (("identification_ok", "TEXT"), ("opportunity_real", "TEXT"), ("on_time", "TEXT"),
                       ("quick_action", "TEXT"), ("label_source", "TEXT"), ("revision", "INTEGER"),
                       ("item_key", "TEXT"), ("features_json", "TEXT"), ("features_version", "INTEGER")):
        if name not in cols:
            try:
                conn.execute(f"ALTER TABLE alert_feedback ADD COLUMN {name} {decl}")
            except sqlite3.OperationalError as e:
                if "duplicate column" not in str(e).lower():
                    raise


# ==================== POLÍTICA DE NOTIFICACIONES (menos avisos, más valiosos) ====================
# Solo "suenan" (mención en Discord + ntfy) las alertas que merecen interrumpir. El resto llega en silencio
# (flag SUPPRESS_NOTIFICATIONS de Discord: aparece en el canal pero no hace saltar el móvil).
# Se configura en config.json -> "notifications".

NOTIFICATION_DEFAULTS = {
    "flash_mode": "off",               # off | silent | on  (alerta previa a la IA)
    "silent_mode": "individual",       # individual | digest (resumen diario a las 21:00)
    "push_min_profit_eur": 40,         # compra directa: beneficio mínimo para sonar
    "push_offer_min_profit_eur": 80,   # oportunidad de regateo: beneficio mínimo para sonar
    "push_max_per_hour": 4,            # tope de avisos sonoros por hora (entre todos los escáneres)
    "push_zero_review_sellers": False, # ¿sonar con vendedores sin valoraciones?
    "push_high_risk": False,           # ¿sonar con "alto riesgo / precio anómalo"?
    # Compra asistida: la compra directa nota 10 (arbitraje CeX nivel 1) suena aunque se haya llegado a
    # push_max_per_hour y con su propio mínimo de margen. Las reglas de seguridad no cambian.
    "push_top_deals_always": True,
    "push_top_deal_min_profit_eur": 25,
}
DISCORD_SILENT_FLAG = 4096  # SUPPRESS_NOTIFICATIONS
_notif_cache = {"t": 0.0, "policy": dict(NOTIFICATION_DEFAULTS)}


def get_notification_policy():
    now = time.time()
    if now - _notif_cache["t"] > 60:
        try:
            cfg = load_raw_config()
            _notif_cache["policy"] = {**NOTIFICATION_DEFAULTS, **(cfg.get("notifications") or {})}
        except Exception:
            pass
        _notif_cache["t"] = now
    return _notif_cache["policy"]


def _seller_review_count(seller):
    if not isinstance(seller, dict):
        return None
    for k in ("seller_reviews_count", "reviews_count", "feedback_count", "sales"):
        if seller.get(k) is not None:
            try:
                return int(seller[k])
            except Exception:
                pass
    return None


def is_top_deal(deal_type, score, mode="resale"):
    """Compra directa con nota 10 (arbitraje CeX nivel 1: efectivo CeX >= coste + 12 € y riesgo <= 2)."""
    try:
        return deal_type == "direct_chollo" and int(score or 0) >= 10 and mode != "personal"
    except (TypeError, ValueError):
        return False


def decide_alert_push(conn, platform, deal_type, net_profit, mode="resale", seller=None, valuation_confidence=None,
                      score=None, price_cap_hit=False):
    """Decide si una alerta final debe sonar. Devuelve (push: bool, motivo_silencio: str)."""
    pol = get_notification_policy()
    plat = str(platform or "").upper()
    profit = float(net_profit or 0)
    reviews = _seller_review_count(seller)
    is_shop = "CASH" in plat
    top = bool(pol.get("push_top_deals_always", True)) and is_top_deal(deal_type, score, mode)
    if deal_type == "high_risk_opportunity" and not pol.get("push_high_risk"):
        return False, "alto riesgo / precio anómalo"
    # T1.4: solo un 0 confirmado silencia; reviews None (perfil no consultado) no.
    if not is_shop and reviews == 0 and not pol.get("push_zero_review_sellers"):
        return False, "vendedor sin valoraciones"
    required = float(pol.get("push_min_profit_eur", 40))
    if str(valuation_confidence).lower() == "baja" and mode != "personal":
        required *= 1.5
    if deal_type == "offer_opportunity":
        required = max(required, float(pol.get("push_offer_min_profit_eur", 80)))
    if top:
        required = float(pol.get("push_top_deal_min_profit_eur", 25))
    if mode == "personal" and price_cap_hit:
        required = float("-inf")  # compra para uso propio: el tope de chollo ya es el criterio
    if profit < required:
        reason = "regateo con margen" if deal_type == "offer_opportunity" else "margen"
        return False, f"{reason} < {required:g}€"
    if top:
        return True, ""  # compra asistida: el tope por hora no retiene un nivel 1
    try:
        recent = conn.execute(
            "SELECT COUNT(*) FROM deals WHERE created_at >= datetime('now', '-1 hour') "
            "AND json_extract(alert_context_json, '$.push') = 1"
        ).fetchone()[0]
        if recent >= int(pol.get("push_max_per_hour", 4)):
            return False, f"límite de {pol.get('push_max_per_hour')} avisos/hora"
    except Exception:
        pass
    return True, ""


def should_sample_fraud_block(platform: str, item_id) -> bool:
    """Muestreo determinista del 10 % para auditar falsos positivos de la Puerta 0 (T3.9)."""
    plat = str(platform or "").strip().upper()
    iid = str(item_id or "").strip()
    if not iid:
        return False
    digest = hashlib.sha1(f"{plat}:{iid}".encode("utf-8")).hexdigest()
    return int(digest, 16) % 10 == 0


def record_fraud_sample(conn, platform: str, item_id, seller_id: str = "", risk: int = 0,
                        codes=None, item_url: str = "", seller=None) -> bool:
    """Guarda en fraud_samples el 10 % determinista de los bloqueos de Puerta 0."""
    if conn is None:
        return False
    plat = str(platform or "").strip().upper()
    iid = str(item_id or "").strip()
    if not should_sample_fraud_block(plat, iid):
        return False
    sid = str(seller_id or "").strip()
    if not sid and seller is not None:
        if isinstance(seller, dict):
            sid = str(seller.get("id") or seller.get("user_id") or "").strip()
        else:
            sid = str(seller).strip()
    if isinstance(codes, str):
        codes_str = codes.strip()
    elif codes:
        extracted = []
        for h in codes:
            if isinstance(h, dict):
                val = h.get("code") or h.get("label") or ""
            else:
                val = h
            if val:
                extracted.append(str(val).strip())
        codes_str = ",".join(extracted)
    else:
        codes_str = ""
    clean_url = sanitize_item_url(item_url or "", plat) or str(item_url or "")
    try:
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO fraud_samples (platform, item_id, seller_id, item_url, risk, codes)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (plat, iid, sid, clean_url, int(risk or 0), codes_str),
        )
        conn.commit()
        return cur.rowcount > 0
    except Exception:
        return False


def get_daily_silent_digest_deals(conn, hours: int = 24, limit: int = 10) -> list:
    """Devuelve las mejores alertas silenciosas (push=0) de las últimas `hours` horas aún disponibles."""
    if conn is None:
        return []
    try:
        rows = conn.execute(
            """
            SELECT d.deal_id, d.platform, d.title, d.identified_model, d.price, d.net_profit,
                   d.item_url, d.seller_city, d.created_at
            FROM deals d
            LEFT JOIN alert_outcomes ao ON ao.deal_id = d.deal_id
            WHERE d.created_at >= datetime('now', ?)
              AND json_extract(d.alert_context_json, '$.push') = 0
              AND (ao.last_status IN ('available', 'pending') OR ao.deal_id IS NULL)
            ORDER BY COALESCE(d.net_profit, 0) DESC, d.created_at DESC
            LIMIT ?
            """,
            (f"-{int(hours)} hours", int(limit)),
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    out = []
    for deal_id, plat, title, model, price, net_profit, item_url, seller_city, created_at in rows:
        plat_u = str(plat or "").upper()
        clean_url = sanitize_item_url(item_url or "", plat_u) or str(item_url or "")
        out.append({
            "deal_id": deal_id,
            "platform": plat_u,
            "title": title or "",
            "model": model or title or "Producto",
            "price": float(price or 0.0),
            "net_profit": float(net_profit or 0.0),
            "item_url": clean_url,
            "seller_city": seller_city or "",
            "created_at": created_at or "",
        })
    return out


def format_silent_digest_message(rows: list) -> str:
    """Formatea el resumen diario (<=1950 chars) con enlace por cada chollo silencioso disponible."""
    if not rows:
        return ""
    lines = [f"🌙 **Resumen diario de alertas silenciosas ({len(rows)} mejores disponibles)**"]
    for idx, r in enumerate(rows, 1):
        model = _compact_text(r.get("model") or r.get("title") or "Producto", 42)
        price_f = float(r.get("price") or 0.0)
        profit_f = float(r.get("net_profit") or 0.0)
        plat = str(r.get("platform") or "").upper()
        url = r.get("item_url") or ""
        entry = f"{idx}. **{model}** · {price_f:.0f} € → **+{profit_f:.0f} €** ({plat})"
        if url:
            entry = f"{entry} — {url}"
        candidate = "\n".join(lines + [entry])
        if len(candidate) > 1950:
            break
        lines.append(entry)
    return "\n".join(lines)


def _fmt_account_age(days):
    d = float(days)
    if d < 2:
        return f"{d * 24:.0f} h" if d < 1 else "1 día"
    if d < 60:
        return f"{d:.0f} días"
    if d < 730:
        return f"{d / 30.4:.0f} meses"
    return f"{d / 365:.1f} años"


def format_seller_line(seller):
    """Línea de vendedor para la alerta: valoraciones, ventas reales, compras, antigüedad y denuncias."""
    if not (seller and isinstance(seller, dict) and (seller.get("name") or seller.get("seller_name"))):
        return ""
    s_name = seller.get("name") or seller.get("seller_name")
    parts = []
    if seller.get("is_business"):
        parts.append("🏪 vendedor profesional")
    reviews = _seller_review_count(seller)
    rating = seller.get("seller_rating", seller.get("rating"))
    if reviews is not None:
        if reviews == 0:
            parts.append("**0 valoraciones**")
        elif rating is not None:
            r_val = float(rating)
            parts.append(f"⭐ {r_val / 20.0 if r_val > 5.0 else r_val:.1f} ({reviews} val.)")
        else:
            parts.append(f"{reviews} val.")
    else:
        parts.append("valoraciones no disponibles")  # T1.4: perfil no consultado != 0 valoraciones
    if seller.get("seller_sold_count") is not None:
        parts.append(f"{seller['seller_sold_count']} vendidos")
    if seller.get("seller_bought_count") is not None:
        parts.append(f"{seller['seller_bought_count']} comprados")
    age = seller.get("seller_joined_days", seller.get("age_days"))
    if age is not None:
        approx = "≈" if seller.get("seller_age_source") == "verification" else ""
        warn = " 🆕" if float(age) <= 14 else ""
        parts.append(f"cuenta de {approx}{_fmt_account_age(age)}{warn}")
    else:
        parts.append("antigüedad desconocida")
    if seller.get("seller_reports"):
        parts.append(f"🚩 {seller['seller_reports']} denuncias")
    if seller.get("seller_banned"):
        parts.append("⛔ cuenta suspendida")
    return f"👤 **Vendedor:** `{s_name}` ({' · '.join(parts)})\n"


def _to_utc_iso(ts):
    """Epoch (s o ms) -> 'YYYY-MM-DD HH:MM:SS' en UTC, mismo formato que CURRENT_TIMESTAMP de SQLite."""
    if ts in (None, "", 0):
        return None
    try:
        val = float(ts)
        if val > 1e11:
            val /= 1000.0
        return datetime.utcfromtimestamp(val).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return None


def parse_relative_age_minutes(text):
    """'hace 5 minutos' / 'hace una hora' / 'hace 2 días' (Vinted ES) -> minutos aproximados, o None."""
    t = str(text or "").lower().strip()
    if not t:
        return None
    if any(w in t for w in ("segundo", "ahora", "instante", "just now")):
        return 0.0
    m = re.search(r"(\d+|un|una|unos|unas)\s*(minuto|min|hora|h\b|d[ií]a|semana|mes|año)", t)
    if not m:
        return None
    qty = 1.0 if m.group(1) in ("un", "una", "unos", "unas") else float(m.group(1))
    unit = m.group(2)
    if unit.startswith("min"):
        mult = 1
    elif unit.startswith("h"):
        mult = 60
    elif unit.startswith("d"):
        mult = 1440
    elif unit.startswith("semana"):
        mult = 10080
    elif unit.startswith("mes"):
        mult = 43200
    else:
        mult = 525600
    return qty * mult


def save_alert_context(conn, deal_id, seller=None, ai_data=None, fraud_banner="", country_tag="", extra=None, pipeline_ms=None):
    """Guarda en la alerta los datos del vendedor y de la IA que no tienen columna propia (para el análisis)."""
    try:
        from logger import compute_pipeline_ms
        s = seller if isinstance(seller, dict) else {}
        a = ai_data if isinstance(ai_data, dict) else {}
        seller_keys = ("name", "seller_reviews_count", "seller_rating", "sales", "seller_joined_days", "seller_age_source",
                       "seller_sold_count", "seller_bought_count", "seller_listings", "seller_followers",
                       "seller_reports", "seller_verified", "seller_banned", "age_days", "seller_profile_status",
                       "is_business")
        sel = {k: s.get(k) for k in seller_keys if s.get(k) is not None}
        # Nombres cortos y estables para el análisis
        if "seller_rating" in sel:
            sel["rating"] = sel["seller_rating"]
        if "seller_reviews_count" in sel:
            sel["reviews"] = sel["seller_reviews_count"]
        if sel.get("seller_joined_days") is not None:
            sel["age_days"] = sel["seller_joined_days"]
        raw_pms = (
            pipeline_ms
            if pipeline_ms is not None
            else (
                a.get("_pipeline_ms")
                or a.get("pipeline_ms")
                or ((extra or {}).get("pipeline_ms") if isinstance(extra, dict) else None)
                or ((extra or {}).get("t") if isinstance(extra, dict) else None)
            )
        )
        ctx = {
            "seller": sel,
            "ai": {k: a.get(k) for k in ("visual_confidence", "deal_tier", "deal_tier_label", "fraud_risk_score",
                                         "is_anomalously_low", "offer_discount_pct", "model_used") if a.get(k) is not None},
            "fraud_banner": re.sub(r"\s+", " ", str(fraud_banner or ""))[:400],
            "country_tag": country_tag,
            "alert_sent_at_utc": datetime.utcnow().isoformat(timespec="seconds"),
            "pipeline_version": PIPELINE_VERSION,
            "pipeline_ms": compute_pipeline_ms(raw_pms) if raw_pms is not None else compute_pipeline_ms({}),
        }
        if isinstance(a.get("valuation"), dict):
            ctx["valuation"] = a["valuation"]
        if extra:
            for k, v in extra.items():
                if k == "pipeline_ms" and isinstance(v, dict):
                    ctx["pipeline_ms"] = compute_pipeline_ms(v)
                elif k != "t":
                    ctx[k] = v
        conn.execute("UPDATE deals SET alert_context_json = ? WHERE deal_id = ?",
                     (json.dumps(ctx, ensure_ascii=False, default=str), str(deal_id)))
        conn.commit()
    except Exception as e:
        print(f"[WARN] No se pudo guardar el contexto de la alerta {deal_id}: {e}")


def get_latest_feedback(conn, deal_id):
    ensure_alert_feedback_table(conn)
    row = conn.execute(
        "SELECT verdict, reasons, note, created_at, identification_ok, opportunity_real, on_time, quick_action, revision"
        " FROM alert_feedback WHERE deal_id = ? ORDER BY id DESC LIMIT 1",
        (str(deal_id),)
    ).fetchone()
    if not row:
        return None
    return {"verdict": row[0], "reasons": [r for r in (row[1] or "").split(",") if r], "note": row[2] or "",
            "created_at": row[3], "axes": {a: row[4 + i] for i, a in enumerate(FEEDBACK_AXES)},
            "quick_action": row[7], "revision": row[8]}


def _num_or_none(v):
    try:
        f = float(v)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def _feedback_features(conn, deal):
    """Características disponibles al decidir la alerta, anonimizadas y mínimas: sin URL, sin nombre ni id del
    vendedor, título anonimizado. Incluye la versión del pipeline guardada al alertar y los modelos de IA que
    evaluaron el anuncio (si siguen en ai_cost_log)."""
    try:
        ctx = json.loads(deal.get("alert_context_json") or "{}")
    except Exception:
        ctx = {}
    seller = ctx.get("seller") or {}
    ai = ctx.get("ai") or {}
    item_key = f"{deal.get('platform')}:{deal.get('item_id')}" if deal.get("item_id") else None
    models = []
    if item_key:
        try:
            models = [r[0] for r in conn.execute(
                "SELECT DISTINCT COALESCE(model_resolved, model) FROM ai_cost_log WHERE item_key = ? ORDER BY 1",
                (item_key,)).fetchall()]
        except sqlite3.OperationalError:
            models = []
    feats = {
        "v": FEEDBACK_FEATURES_VERSION,
        "pipeline_version": ctx.get("pipeline_version"),
        "rules": {"learning_features": LEARNING_FEATURES_VERSION, "vision_cache_ns": "v48",
                  "prescreen_cache_ns": "prescreen_v2"},
        "ai_models": models or ([ai["model_used"]] if ai.get("model_used") else []),
        "platform": deal.get("platform"), "radar_id": deal.get("radar_id"), "deal_type": deal.get("deal_type"),
        "title_anon": _anonymize_text(deal.get("title") or ""),
        "identified_model": str(deal.get("identified_model") or "")[:80],
        "seller": {k: seller.get(k) for k in ("rating", "reviews", "sales", "age_days", "seller_profile_status",
                                              "is_business") if seller.get(k) is not None},
        "ai": {k: ai.get(k) for k in ("visual_confidence", "deal_tier", "fraud_risk_score", "is_anomalously_low")
               if ai.get(k) is not None},
        "has_fraud_banner": bool(ctx.get("fraud_banner")),
        "pipeline_ms_total": (ctx.get("pipeline_ms") or {}).get("total") if isinstance(ctx.get("pipeline_ms"), dict) else None,
    }
    for k in ("price", "landed_cost", "fees", "optimal_price", "net_profit", "deal_score", "recommended_offer",
              "cex_cash", "cex_voucher", "cex_sell"):
        feats[k] = _num_or_none(deal.get(k))
    feats["is_local"] = None if deal.get("is_local") is None else bool(deal.get("is_local"))
    return item_key, feats


def save_alert_feedback(conn, deal_id, verdict=None, reasons=None, note="", source="discord", *,
                        quick_action=None, axes=None):
    """Registra la calificación manual de una alerta. Devuelve (deal, feedback_id).

    Compatible con la llamada antigua (veredicto + motivos + nota). F0.4: quick_action fija el veredicto y los
    ejes que implica; axes ({eje: yes|no|unknown}) los completa o corrige. Cada calificación es una fila nueva
    (historial de revisiones); la última manda."""
    axes_in = dict(axes or {})
    if quick_action is not None:
        qa = FEEDBACK_QUICK_ACTIONS.get(quick_action)
        if qa is None:
            raise ValueError(f"Acción rápida desconocida: {quick_action}")
        verdict = verdict or qa["verdict"]
        axes_in = {**qa["axes"], **axes_in}
    if verdict not in FEEDBACK_VERDICTS:
        raise ValueError(f"Veredicto desconocido: {verdict}")
    for axis, value in axes_in.items():
        if axis not in FEEDBACK_AXES or value not in FEEDBACK_AXIS_VALUES:
            raise ValueError(f"Eje o valor no válido: {axis}={value}")
    deal = _require_deal(conn, deal_id)
    clean_reasons = [r for r in (reasons or []) if r in FEEDBACK_REASON_LABELS]
    snapshot = {k: deal.get(k) for k in _FEEDBACK_SNAPSHOT_FIELDS}
    try:
        snapshot["alert_context"] = json.loads(deal.get("alert_context_json") or "{}")
    except Exception:
        snapshot["alert_context"] = {}
    minutes = None
    try:
        created = datetime.fromisoformat(str(deal.get("created_at"))[:19])
        # created_at lo pone SQLite (CURRENT_TIMESTAMP) en UTC
        minutes = round((datetime.utcnow() - created).total_seconds() / 60.0, 1)
    except Exception:
        pass
    ensure_alert_feedback_table(conn)
    item_key, feats = _feedback_features(conn, deal)
    feats["minutes_since_alert"] = minutes
    revision = conn.execute("SELECT COUNT(*) FROM alert_feedback WHERE deal_id = ?",
                            (str(deal["deal_id"]),)).fetchone()[0] + 1
    label_source = "quick" if quick_action else ("axes" if axes_in else "verdict_only")
    cur = conn.execute(
        """INSERT INTO alert_feedback (deal_id, verdict, reasons, note, platform, radar_id, price, net_profit,
                                       deal_type, minutes_since_alert, snapshot_json, source, identification_ok,
                                       opportunity_real, on_time, quick_action, label_source, revision, item_key,
                                       features_json, features_version)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (str(deal["deal_id"]), verdict, ",".join(clean_reasons), str(note or "").strip()[:1000],
         deal.get("platform"), deal.get("radar_id"), deal.get("price"), deal.get("net_profit"), deal.get("deal_type"),
         minutes, json.dumps(snapshot, ensure_ascii=False, default=str), source,
         axes_in.get("identification_ok"), axes_in.get("opportunity_real"), axes_in.get("on_time"),
         quick_action, label_source, revision, item_key,
         json.dumps(feats, ensure_ascii=False, default=str, separators=(",", ":")), FEEDBACK_FEATURES_VERSION)
    )
    conn.commit()
    return deal, cur.lastrowid


def _median(values):
    vals = sorted(v for v in values if v is not None)
    if not vals:
        return None
    mid = len(vals) // 2
    return vals[mid] if len(vals) % 2 else (vals[mid - 1] + vals[mid]) / 2.0


def get_feedback_summary(conn, days=None):
    """Resumen de las calificaciones (solo la última por alerta) para /calificaciones.

    F0.4: separa las calificaciones con ejes (nuevas) de las antiguas (solo veredicto, que no se reinterpretan)
    y añade cobertura por radar, errores de identificación, oportunidad real y rapidez (eje «a tiempo» y retraso
    publicación→alerta medido por el seguimiento)."""
    ensure_alert_feedback_table(conn)
    where = "WHERE f.created_at >= datetime('now', ?)" if days else ""
    params = [f"-{int(days)} days"] if days else []
    rows = conn.execute(f"""
        SELECT f.deal_id, f.verdict, f.reasons, f.platform, COALESCE(d.radar_name, f.radar_id), f.net_profit,
               f.identification_ok, f.opportunity_real, f.on_time, f.quick_action, f.label_source
        FROM alert_feedback f
        JOIN (SELECT deal_id, MAX(id) AS mid FROM alert_feedback GROUP BY deal_id) last ON last.mid = f.id
        LEFT JOIN deals d ON d.deal_id = f.deal_id
        {where}
    """, params).fetchall()
    alerts_q = "SELECT COUNT(*) FROM deals" + (" WHERE created_at >= datetime('now', ?)" if days else "")
    total_alerts = conn.execute(alerts_q, params).fetchone()[0]
    radar_totals = dict(conn.execute(
        "SELECT COALESCE(radar_name, radar_id), COUNT(*) FROM deals"
        + (" WHERE created_at >= datetime('now', ?)" if days else "") + " GROUP BY 1", params).fetchall())
    delays = {}
    try:
        delays = dict(conn.execute("SELECT deal_id, alert_delay_min FROM alert_outcomes"
                                   " WHERE alert_delay_min IS NOT NULL").fetchall())
    except sqlite3.OperationalError:
        pass
    by_verdict, by_reason, by_platform, by_radar = {}, {}, {}, {}
    axes = {a: {v: 0 for v in FEEDBACK_AXIS_VALUES} for a in FEEDBACK_AXES}
    by_quick, error_reasons, delay_by_on_time = {}, {}, {"yes": [], "no": [], "unknown": []}
    v2 = 0
    for did, verdict, reasons, plat, radar, _np, ident, opp, on_time, quick, source in rows:
        by_verdict[verdict] = by_verdict.get(verdict, 0) + 1
        codes = [r for r in (reasons or "").split(",") if r]
        for r in codes:
            by_reason[r] = by_reason.get(r, 0) + 1
        pv = by_platform.setdefault(plat or "?", {})
        pv[verdict] = pv.get(verdict, 0) + 1
        rv = by_radar.setdefault(radar or "?", {})
        rv[verdict] = rv.get(verdict, 0) + 1
        if source is None:  # anterior a F0.4: no se convierte en etiquetas de ejes
            continue
        v2 += 1
        for axis, value in zip(FEEDBACK_AXES, (ident, opp, on_time)):
            if value in FEEDBACK_AXIS_VALUES:
                axes[axis][value] += 1
        if quick:
            by_quick[quick] = by_quick.get(quick, 0) + 1
        if ident == "no":
            for r in codes:
                error_reasons[r] = error_reasons.get(r, 0) + 1
        if on_time in delay_by_on_time and did in delays:
            delay_by_on_time[on_time].append(float(delays[did]))

    def _rate(axis):
        yes, no = axes[axis]["yes"], axes[axis]["no"]
        return round(yes / (yes + no), 3) if (yes + no) else None

    coverage = {r: {"rated": sum(c.values()), "alerts": radar_totals.get(r, 0),
                    "pct": round(100.0 * sum(c.values()) / radar_totals[r], 1) if radar_totals.get(r) else None}
                for r, c in by_radar.items()}
    for r, n in radar_totals.items():
        coverage.setdefault(r, {"rated": 0, "alerts": n, "pct": 0.0})
    return {"rated": len(rows), "total_alerts": total_alerts, "by_verdict": by_verdict,
            "by_reason": by_reason, "by_platform": by_platform, "by_radar": by_radar,
            "coverage_by_radar": coverage, "legacy_rated": len(rows) - v2, "axes_rated": v2, "axes": axes,
            "identification_ok_rate": _rate("identification_ok"), "opportunity_real_rate": _rate("opportunity_real"),
            "on_time_rate": _rate("on_time"), "by_quick_action": by_quick, "identification_error_reasons": error_reasons,
            "median_alert_delay_min": {k: _median(v) for k, v in delay_by_on_time.items()}}


def export_feedback_csv(conn):
    """Todas las calificaciones (también las repetidas) con el contexto de la alerta, para el análisis."""
    import csv
    ensure_alert_feedback_table(conn)
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(["fecha_calificacion", "deal_id", "veredicto", "motivos", "nota", "plataforma", "radar", "producto",
                "precio", "beneficio_estimado", "tipo_alerta", "efectivo_cex", "minutos_desde_alerta",
                "vendedor_rating", "vendedor_ventas", "vendedor_antiguedad_dias", "aviso_fraude", "url",
                "identificacion_ok", "oportunidad_real", "a_tiempo", "accion_rapida", "origen_etiqueta", "revision"])
    for r in conn.execute("""SELECT created_at, deal_id, verdict, reasons, note, platform, radar_id, price, net_profit,
                                    deal_type, minutes_since_alert, snapshot_json, identification_ok, opportunity_real,
                                    on_time, quick_action, COALESCE(label_source, 'legacy'), revision
                             FROM alert_feedback ORDER BY id""").fetchall():
        try:
            snap = json.loads(r[11] or "{}")
        except Exception:
            snap = {}
        ctx = snap.get("alert_context") or {}
        seller = ctx.get("seller") or {}
        reasons_txt = ", ".join(FEEDBACK_REASON_LABELS.get(x, x) for x in (r[3] or "").split(",") if x)
        w.writerow([r[0], r[1], FEEDBACK_VERDICTS.get(r[2], r[2]), reasons_txt, r[4], r[5],
                    snap.get("radar_name") or r[6], snap.get("identified_model") or snap.get("title") or "",
                    r[7], r[8], r[9], snap.get("cex_cash") or "", r[10] if r[10] is not None else "",
                    seller.get("rating", ""), seller.get("sales", seller.get("reviews", "")), seller.get("age_days", ""),
                    ctx.get("fraud_banner", ""), snap.get("item_url") or "",
                    r[12] or "", r[13] or "", r[14] or "", r[15] or "", r[16], r[17] if r[17] is not None else ""])
    return buf.getvalue()


def register_deal_in_db(
    conn, deal_id, platform, item_id, target, title, description, price, landed_cost, fees,
    optimal_price, net_profit, ai_data, cex_data, item_url, checkout_url, image_url, kit_folder,
    seller_city="España", is_local=False, image_urls=None, item_vec=None, seller_id=""
):
    try:
        urls_list = image_urls if isinstance(image_urls, list) and image_urls else ([image_url] if image_url else [])
        deal_type = (ai_data or {}).get("deal_type", "direct_chollo")
        rec_offer = float((ai_data or {}).get("recommended_offer", 0) or 0)
        c = conn.cursor()
        c.execute(
            # Upsert: una re-alerta (p. ej. tras rebaja) actualiza los datos del anuncio, pero NUNCA
            # pisa una compra/venta registrada ni su kit (antes INSERT OR REPLACE borraba la cartera).
            """INSERT INTO deals (
                deal_id, platform, item_id, radar_id, radar_name, mode, title, description,
                price, landed_cost, fees, optimal_price, net_profit, deal_score,
                identified_model, cex_search_query, cex_box_name, cex_cash, cex_voucher, cex_sell,
                item_url, checkout_url, image_url, kit_folder, seller_city, is_local,
                fast_msg, haggle_msg, seo_title, seo_description, value_add_tip,
                image_urls_json, visual_notes, deal_type, recommended_offer
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(deal_id) DO UPDATE SET
                platform = excluded.platform, item_id = excluded.item_id, radar_id = excluded.radar_id,
                radar_name = excluded.radar_name, mode = excluded.mode, title = excluded.title,
                description = excluded.description, price = excluded.price, landed_cost = excluded.landed_cost,
                fees = excluded.fees, optimal_price = excluded.optimal_price, net_profit = excluded.net_profit,
                deal_score = excluded.deal_score, identified_model = excluded.identified_model,
                cex_search_query = excluded.cex_search_query, cex_box_name = excluded.cex_box_name,
                cex_cash = excluded.cex_cash, cex_voucher = excluded.cex_voucher, cex_sell = excluded.cex_sell,
                item_url = excluded.item_url, checkout_url = excluded.checkout_url, image_url = excluded.image_url,
                kit_folder = COALESCE(NULLIF(deals.kit_folder, ''), excluded.kit_folder),
                seller_city = excluded.seller_city, is_local = excluded.is_local,
                fast_msg = excluded.fast_msg, haggle_msg = excluded.haggle_msg, seo_title = excluded.seo_title,
                seo_description = excluded.seo_description, value_add_tip = excluded.value_add_tip,
                image_urls_json = excluded.image_urls_json, visual_notes = excluded.visual_notes,
                deal_type = excluded.deal_type, recommended_offer = excluded.recommended_offer,
                status = CASE WHEN deals.status IN ('bought', 'sold') THEN deals.status ELSE 'alerted' END""",
            (
                deal_id,
                platform.upper(),
                str(item_id),
                target.get("id", "radar"),
                target.get("name", ""),
                target.get("mode", "resale"),
                title,
                (description or "")[:1000],
                float(price),
                float(landed_cost),
                float(fees),
                float(optimal_price),
                float(net_profit),
                int(ai_data.get("deal_score", 8)),
                ai_data.get("identified_model", title),
                ai_data.get("cex_search_query", ""),
                (cex_data or {}).get("box_name", ""),
                float((cex_data or {}).get("cash", 0)),
                float((cex_data or {}).get("voucher", 0)),
                float((cex_data or {}).get("sell", 0)),
                item_url,
                checkout_url or item_url,
                image_url or "",
                kit_folder,
                seller_city,
                1 if is_local else 0,
                ai_data.get("fast_buy_message", ""),
                ai_data.get("haggle_message", ""),
                ai_data.get("identified_model", title[:48]),
                "",
                ai_data.get("value_add_tip", ""),
                json.dumps(urls_list[:6], ensure_ascii=False),
                ai_data.get("visual_notes", ""),
                deal_type,
                rec_offer
            )
        )
        conn.commit()

        # Asegurar que el deal guardado tiene su embedding registrado sin llamada extra si item_vec ya existe
        try:
            item_key = f"{platform.upper()}:{item_id}"
            save_item_embedding(
                conn, item_key, target.get("id", ""),
                vector_or_text=item_vec if item_vec is not None else f"{title}\n{description}",
                model="models/gemini-embedding-2",
                verdict_json=json.dumps(ai_data, ensure_ascii=False) if ai_data else "",
                title=title, price=price,
                seller_id=seller_id,
                precomputed_vec=item_vec
            )
        except Exception:
            pass
    except Exception as e:
        print(f"[WARN] Error guardando deal en BD ({deal_id}): {e}")


# ==================== ALERTAS DISCORD CON 2ª NOTIFICACIÓN PUSH DE VEREDICTO IA ====================

SCORE_BADGES = {
    10: "🟢 NIVEL 1 • ARBITRAJE PURO CEX (RIESGO CERO / EFECTIVO DIRECTO)",
    9: "🔵 NIVEL 2 • CHOLLO CON COLCHÓN CEX (ALTA RENTABILIDAD P2P)",
    8: "🟣 NIVEL 3 • OPORTUNIDAD DE MERCADO / LOTE (REVENTA P2P)",
    7: "🤝 7/10 • OPORTUNIDAD DE CHOLLO (OFERTA FÁCIL -15%)",
    6: "🎯 6/10 • OPORTUNIDAD DE CHOLLO (OFERTA AGRESIVA)"
}


def _valid_http(u):
    """True si u es una URL http(s) utilizable en embed.url o en un botón de enlace de Discord."""
    return isinstance(u, str) and u.strip().startswith(("http://", "https://"))


def _redact(text):
    """Quita tokens y URLs de webhook de un texto antes de imprimirlo o registrarlo."""
    t = str(text or "")
    t = re.sub(r"(https?://[^\s/]*discord(?:app)?\.com/api/(?:v\d+/)?webhooks/\d+/)[\w\-.]+", r"\1<redacted>", t)
    t = re.sub(r"(Bot\s+)[\w\-.]+", r"\1<redacted>", t)
    if BOT_TOKEN:
        t = t.replace(BOT_TOKEN, "<redacted>")
    return _redact_secrets(t)


def _discord_retry_after(resp):
    """Segundos pedidos por Discord en un 429 (JSON `retry_after` o cabecera Retry-After); 1.0 por defecto."""
    try:
        data = resp.json()
        if isinstance(data, dict) and data.get("retry_after") is not None:
            return max(0.0, float(data["retry_after"]))
    except Exception:
        pass
    try:
        hdr = (getattr(resp, "headers", None) or {}).get("Retry-After")
        if hdr is not None:
            return max(0.0, float(hdr))
    except Exception:
        pass
    return 1.0


# S1.3 (N-04): Discord cierra las conexiones keep-alive inactivas. Si la siguiente petición sale por una de ellas,
# falla con RemoteDisconnected y el reintento publica un «posible duplicado». Tras un rato sin enviar se descartan
# las conexiones guardadas de HTTP_SESSION y se abre una nueva (cuesta un saludo TLS, no un mensaje repetido).
_DISCORD_IDLE_RESET_S = 30.0
_discord_idle_lock = threading.Lock()
_discord_last_use = 0.0


def _fresh_connections_if_idle(session):
    """Vacía las conexiones guardadas de `session` si no se usó para Discord en _DISCORD_IDLE_RESET_S. True si lo hizo."""
    global _discord_last_use
    with _discord_idle_lock:
        now = time.monotonic()
        idle = (now - _discord_last_use) if _discord_last_use else 0.0
        _discord_last_use = now
    if idle <= _DISCORD_IDLE_RESET_S:
        return False
    adapters = getattr(session, "adapters", None)
    if not isinstance(adapters, dict):  # sesión simulada en tests
        return False
    for adapter in adapters.values():
        if isinstance(adapter, HTTPAdapter):
            adapter.poolmanager.clear()  # solo cierra las inactivas; las que están en uso se descartan al devolverse
    return True


def _discord_send(method, url, *, headers=None, json_payload=None, multipart=None, timeout=10, attempts=3,
                  state=None):
    """Envía una petición a Discord sin perder la alerta en silencio.

    Devuelve (ok: bool, status: int|None, message_id: str|None).
    2xx -> ok. 429 -> duerme min(retry_after, 5) y reintenta. 5xx/red -> backoff 0.5 s, 1.5 s.
    4xx != 429 -> sin reintento: imprime `[DISCORD ERROR]` (redactado) y emite la métrica `discord_error`.
    `multipart` es un callable que devuelve un CurlMime nuevo (un CurlMime no se puede reutilizar).
    `state` (dict) se comparte entre envíos de una misma alerta (bot -> webhook): recuerda si hubo un fallo
    ambiguo (timeout/red) previo, para avisar de posible duplicado aunque el 2xx llegue por otra vía.
    """
    if state is None:
        state = {}
    method = str(method or "POST").upper()
    backoffs = (0.5, 1.5)
    status, last_err = None, ""
    ambiguous = bool(state.get("ambiguous"))  # un intento previo falló por red/timeout: Discord pudo haber publicado el mensaje
    if ambiguous:
        last_err = state.get("err", "")
    for attempt in range(max(1, attempts)):
        last = attempt >= attempts - 1
        try:
            if multipart is not None:
                resp = requests.request(method, url, headers=headers, multipart=multipart(), timeout=timeout)
            else:
                kwargs = {"headers": headers, "timeout": timeout}
                if json_payload is not None:
                    kwargs["json"] = json_payload
                _fresh_connections_if_idle(HTTP_SESSION)
                resp = getattr(HTTP_SESSION, method.lower())(url, **kwargs)
        except Exception as e:
            status, last_err = None, f"{type(e).__name__}: {e}"
            if isinstance(e, std_requests.exceptions.ConnectTimeout):
                state["connect_error"] = True  # no llegó a conectar: no pudo publicarse
                state["err"] = last_err
                if not last:
                    time.sleep(backoffs[min(attempt, len(backoffs) - 1)])
                continue
            ambiguous = True
            state["ambiguous"], state["err"] = True, last_err
            if not last:
                time.sleep(backoffs[min(attempt, len(backoffs) - 1)])
            continue
        status = resp.status_code
        if 200 <= status < 300:
            msg_id = None
            try:
                data = resp.json()
                if isinstance(data, dict) and data.get("id"):
                    msg_id = str(data["id"])
            except Exception:
                pass
            if ambiguous and method == "POST":
                # Se prefiere un posible duplicado a perder la alerta, pero se deja constancia
                print(f"[DISCORD WARN] Posible duplicado: reintento 2xx tras fallo ambiguo de red ({_redact(last_err)[:120]})")
                try:
                    from logger import log_metric
                    log_metric("discord_possible_duplicate", service="core_engine", status=status,
                               message_id=msg_id, detail=_redact(last_err)[:200])
                except Exception:
                    pass
            return True, status, msg_id
        last_err = _redact(getattr(resp, "text", "") or "")[:300]
        state["err"] = last_err
        if status == 429:
            state["retry_after"] = _discord_retry_after(resp)
            if not last:
                time.sleep(min(_discord_retry_after(resp), 5.0))
            continue
        if status >= 500:
            if not last:
                time.sleep(backoffs[min(attempt, len(backoffs) - 1)])
            continue
        break  # 4xx != 429: reintentar no sirve
    print(f"[DISCORD ERROR] {status} {_redact(last_err)[:300]}")
    try:
        from logger import log_metric
        log_metric("discord_error", service="core_engine", status=status, method=method, detail=_redact(last_err)[:200])
    except Exception:
        pass
    return False, status, None


def _discord_post_with_fallback(url, *, headers=None, payload=None, fallback_content="", multipart=None,
                                flags=None, timeout=10, state=None, attempts=3, fallback_extra=None):
    """POST con el payload completo; si Discord responde 400, reintenta una vez solo con `content`.
    `fallback_extra` se añade al mensaje de respaldo (p. ej. el nonce de la bandeja de salida)."""
    ok, status, mid = _discord_send("POST", url, headers=headers, json_payload=None if multipart else payload,
                                    multipart=multipart, timeout=timeout, state=state, attempts=attempts)
    if not ok and status == 400 and fallback_content:
        fb = {"content": str(fallback_content)[:1900], **(flags or {}), **(fallback_extra or {})}
        ok, status, mid = _discord_send("POST", url, headers=headers, json_payload=fb, timeout=timeout, state=state,
                                        attempts=attempts)
    return ok, status, mid


def _save_discord_message_id(conn, deal_id, message_id, channel_id="", via="bot",
                             content=None, components=None):
    """Guarda en deals.alert_context_json el mensaje de Discord de la alerta (lo usa el ciclo de vida, T3.7)."""
    if not (conn is not None and deal_id and message_id):
        return
    try:
        row = conn.execute("SELECT alert_context_json FROM deals WHERE deal_id = ?", (str(deal_id),)).fetchone()
        ctx = {}
        if row and row[0]:
            try:
                parsed = json.loads(row[0])
                if isinstance(parsed, dict):
                    ctx = parsed
            except Exception:
                ctx = {}
        ctx["discord_message_id"] = str(message_id)
        ctx["discord_channel_id"] = str(channel_id or "")
        ctx["discord_via"] = str(via)
        if content is not None:
            ctx["discord_content"] = str(content)
        if components is not None:
            ctx["discord_components"] = components
        conn.execute(
            "UPDATE deals SET alert_context_json = ? WHERE deal_id = ?",
            (json.dumps(ctx, ensure_ascii=False), str(deal_id)),
        )
        conn.commit()
    except Exception as e:
        print(f"[WARN] No se pudo guardar el message_id de Discord de {deal_id}: {e}")


def _strip_buy_button_components(components):
    """Elimina cualquier botón con custom_id 'deal:buy*' y descarta filas vacías."""
    cleaned = []
    for row in components or []:
        if not isinstance(row, dict):
            continue
        btns = [
            b for b in (row.get("components") or [])
            if isinstance(b, dict) and not str(b.get("custom_id") or "").startswith("deal:buy")
        ]
        if btns:
            cleaned.append({**row, "components": btns})
    return cleaned


def _discord_edit_message(conn, deal_id, new_state, age_min=None):
    """Edita el mensaje original de Discord al cambiar el estado del anuncio (T3.7).

    No genera notificación en Discord (PATCH). Devuelve True si la edición tuvo éxito.
    """
    if conn is None or not deal_id:
        return False
    state_norm = str(new_state or "").strip().lower()
    if state_norm in ("sold", "gone"):
        prefix = "❌ VENDIDO"
    elif state_norm == "reserved":
        prefix = f"⏸️ RESERVADO (hace {int(round(float(age_min)))} min)" if age_min is not None else "⏸️ RESERVADO"
    else:
        return False

    try:
        cur = conn.execute("SELECT * FROM deals WHERE deal_id = ?", (str(deal_id),))
        row = cur.fetchone()
    except Exception:
        return False
    if not row:
        return False
    cols = [d[0] for d in (cur.description or [])]
    deal = dict(zip(cols, row))

    ctx = {}
    if deal.get("alert_context_json"):
        try:
            parsed = json.loads(deal["alert_context_json"])
            if isinstance(parsed, dict):
                ctx = parsed
        except Exception:
            ctx = {}

    msg_id = str(ctx.get("discord_message_id") or "").strip()
    ch_id = str(ctx.get("discord_channel_id") or "").strip()
    via = str(ctx.get("discord_via") or "bot").strip().lower()
    if not msg_id:
        return False

    if via == "webhook":
        if not (WEBHOOK_URL and "http" in WEBHOOK_URL):
            return False
        edit_url = f"{WEBHOOK_URL.split('?')[0].rstrip('/')}/messages/{msg_id}"
        headers = {"Content-Type": "application/json"}
    else:
        if not (ch_id and BOT_TOKEN):
            return False
        edit_url = f"https://discord.com/api/v10/channels/{ch_id}/messages/{msg_id}"
        headers = {"Content-Type": "application/json", "Authorization": f"Bot {BOT_TOKEN}"}

    raw_content = str(ctx.get("discord_content") or "")
    item_url = sanitize_item_url(deal.get("item_url") or "", deal.get("platform") or "") or str(deal.get("item_url") or "")
    if not raw_content:
        model = deal.get("identified_model") or deal.get("title") or ""
        if model:
            headline = format_alert_headline(
                model=model,
                price=float(deal.get("price") or 0.0),
                net_profit=float(deal.get("net_profit") or 0.0),
                platform=deal.get("platform") or "",
                location=deal.get("seller_city") or "",
            )
            raw_content = f"{headline}\n{item_url}" if _valid_http(item_url) else headline
        elif _valid_http(item_url):
            raw_content = item_url

    base_content = re.sub(r"^(?:❌\s*VENDIDO[^\n]*|⏸️\s*RESERVADO[^\n]*)\n?", "", raw_content).strip()
    new_content = f"{prefix}\n{base_content}" if base_content else prefix
    new_content = new_content[:1950]

    patch_payload = {"content": new_content}
    new_components = None
    if via != "webhook":
        raw_components = ctx.get("discord_components")
        if isinstance(raw_components, list):
            new_components = _strip_buy_button_components(raw_components)
        else:
            fallback_rows = []
            if _valid_http(item_url):
                fallback_rows.append({"type": 1, "components": [{"type": 2, "style": 5, "label": "Abrir anuncio", "url": item_url}]})
            fallback_rows.append({
                "type": 1,
                "components": [
                    {"type": 2, "style": 1, "label": "Mensajes / Regateo 1-Clic", "emoji": {"name": "📋"}, "custom_id": f"deal:msg:{deal_id}"},
                    {"type": 2, "style": 2, "label": "Grados CeX", "emoji": {"name": "📊"}, "custom_id": f"deal:cex:{deal_id}"},
                    {"type": 2, "style": 2, "label": "Calificar", "emoji": {"name": "📝"}, "custom_id": f"deal:rate:{deal_id}"},
                    {"type": 2, "style": 4, "label": "Descartar", "emoji": {"name": "🚫"}, "custom_id": f"deal:hide:{deal_id}"},
                ],
            })
            new_components = _strip_buy_button_components(fallback_rows)
        patch_payload["components"] = new_components

    ok, _status, _mid = _discord_send("PATCH", edit_url, headers=headers, json_payload=patch_payload, timeout=6, attempts=2)
    if ok:
        ctx["discord_content"] = new_content
        if new_components is not None:
            ctx["discord_components"] = new_components
        try:
            conn.execute(
                "UPDATE deals SET alert_context_json = ? WHERE deal_id = ?",
                (json.dumps(ctx, ensure_ascii=False), str(deal_id)),
            )
        except Exception:
            pass
        try:
            conn.execute(
                "UPDATE alert_outcomes SET discord_state = ? WHERE deal_id = ?",
                (state_norm, str(deal_id)),
            )
        except Exception:
            pass
        try:
            conn.commit()
        except Exception:
            pass
    return ok


def send_flash_discord_alert(
    platform, item_id, title, price, landed_cost=0.0, item_url="",
    image_url="", seller_city="España", is_local=False, target=None
):
    """
    Fase 1 ('Flash Alert' sin IA, ~50ms):
    - Solo se dispara si el anuncio está dentro del rango de COMPRA DIRECTA (`price <= direct_buy_max_price`).
      (Si el anuncio es más caro y solo se escanea para hacer oferta, espera a que la IA lo verifique).
    - Incluye el enlace directo y de Checkout en la primera línea para abrirlo con 1 toque desde la notificación.
    """
    flash_mode = str(get_notification_policy().get("flash_mode", "off")).lower()
    if flash_mode not in ("on", "silent"):
        return None  # >90% de los flash los rechaza luego la IA: desactivado por defecto
    silent = flash_mode == "silent"

    if isinstance(target, dict):
        direct_cap = float(target.get("direct_buy_max_price") or target.get("max_price", 9999))
        if price > direct_cap:
            return None

    clean_item_url, clean_checkout_url = normalize_and_build_links(platform, item_id, item_url)
    clean_item_url = sanitize_item_url(clean_item_url, platform) or clean_item_url
    clean_checkout_url = sanitize_item_url(clean_checkout_url, platform) or clean_checkout_url
    plat_u = (platform or "").upper()
    clean_t = re.sub(r"\s+", " ", (title or "").strip())
    loc_tag = _compact_text(seller_city, 20)
    flash_flags = {"flags": DISCORD_SILENT_FLAG} if silent else {}

    flash_suffix = f" · {price:.0f} € (~{landed_cost:.0f} €)" + (f" · {plat_u} {loc_tag}".rstrip() if (plat_u or loc_tag) else "")
    flash_model = _compact_text(clean_t or "Producto", max(12, 110 - 2 - len(flash_suffix)))
    flash_line1 = _compact_text(f"⚡ {flash_model}{flash_suffix}", 110)

    flash_lines = [flash_line1]
    if _valid_http(clean_item_url):
        flash_lines.append(clean_item_url)
    if ALERT_USER_ID and not silent:
        flash_lines.append(f"<@{ALERT_USER_ID}>")
    elif silent:
        flash_lines.append("🔕 *Flash silencioso (auditando con IA)*")
    flash_content = "\n".join(flash_lines)

    btn_row = []
    if _valid_http(clean_item_url):
        btn_row.append({"type": 2, "style": 5, "label": f"⚡ Abrir Anuncio ({price:.0f}€)", "url": clean_item_url})
    if _valid_http(clean_checkout_url) and clean_checkout_url != clean_item_url:
        btn_row.append({"type": 2, "style": 5, "label": "💳 Checkout Directo 1-Tap", "url": clean_checkout_url})
    btn_row.append({"type": 2, "style": 4, "label": "Descartar", "emoji": {"name": "🚫"}, "custom_id": f"deal:hide:flash_{item_id}"})

    flash_components = [{"type": 1, "components": btn_row}]

    send_state = {}
    if BOT_TOKEN and ALERTS_CHANNEL_ID:
        bot_api_url = f"https://discord.com/api/v10/channels/{ALERTS_CHANNEL_ID}/messages"
        bot_headers = {"Authorization": f"Bot {BOT_TOKEN}", "Content-Type": "application/json"}
        ok, _status, msg_id = _discord_post_with_fallback(
            bot_api_url, headers=bot_headers,
            payload={"content": flash_content, "components": flash_components, **flash_flags},
            fallback_content=flash_content, flags=flash_flags, timeout=6, state=send_state)
        if ok and msg_id:
            return {"via": "bot", "message_id": msg_id, "silent": silent}

    if WEBHOOK_URL and "http" in WEBHOOK_URL:
        sep = "&" if "?" in WEBHOOK_URL else "?"
        wh_wait_url = f"{WEBHOOK_URL}{sep}wait=true"
        ok, _status, msg_id = _discord_post_with_fallback(
            wh_wait_url, payload={"content": flash_content, **flash_flags},
            fallback_content=flash_content, flags=flash_flags, timeout=6, state=send_state)
        if ok and msg_id:
            return {"via": "webhook", "message_id": msg_id, "silent": silent}

    return None


def resolve_flash_discord_alert(
    flash_message, approved=False, reason="", delete_on_reject=False,
    title="", price=0.0, item_url=""
):
    """
    Fase 2 en caso de RECHAZO tras un Flash Alert:
    - Envía un NUEVO mensaje (`POST`) para que a tu móvil le salte una 2ª notificación push en tiempo real
      ("🛑 ¡CANCELA LA COMPRA! DESCARTADO POR IA") mientras estás en la pantalla de pago de Vinted/Wallapop.
    - Además elimina o tacha el mensaje Flash original.
    """
    if not flash_message or not isinstance(flash_message, dict):
        return
    msg_id = flash_message.get("message_id")
    via = flash_message.get("via")
    if not msg_id:
        return

    if flash_message.get("silent"):
        # El flash no hizo sonar el móvil: basta con borrarlo, sin un 2º aviso de "detén la compra"
        if via == "bot" and BOT_TOKEN and ALERTS_CHANNEL_ID:
            _discord_send("DELETE", f"https://discord.com/api/v10/channels/{ALERTS_CHANNEL_ID}/messages/{msg_id}",
                          headers={"Authorization": f"Bot {BOT_TOKEN}"}, timeout=5, attempts=1)
        elif via == "webhook" and WEBHOOK_URL and "http" in WEBHOOK_URL:
            _discord_send("DELETE", f"{WEBHOOK_URL.split('?')[0].rstrip('/')}/messages/{msg_id}", timeout=5, attempts=1)
        return

    clean_t = re.sub(r"\s+", " ", (title or "").strip())[:70]
    clean_reason = re.sub(r"\s+", " ", (reason or "No supera auditoría IA/CeX").strip())[:180]
    user_ping = f"<@{ALERT_USER_ID}> " if ALERT_USER_ID else ""

    stop_push_content = (
        f"🛑 **¡DETÉN LA COMPRA! RECHAZADO POR IA** ❌ {user_ping}\n"
        f"⚠️ **Motivo:** `{clean_reason}`\n"
        f"📦 ~~{clean_t} ({price:.0f}€)~~"
    )

    if via == "bot" and BOT_TOKEN and ALERTS_CHANNEL_ID:
        base_url = f"https://discord.com/api/v10/channels/{ALERTS_CHANNEL_ID}/messages"
        old_msg_url = f"{base_url}/{msg_id}"
        bot_headers = {"Authorization": f"Bot {BOT_TOKEN}", "Content-Type": "application/json"}
        try:
            # 1. Borramos el mensaje Flash antiguo para no duplicar
            _discord_send("DELETE", old_msg_url, headers=bot_headers, timeout=5, attempts=1)
            # 2. Publicamos un POST NUEVO para forzar la notificación push en el móvil
            dismiss_comp = [
                {
                    "type": 1,
                    "components": [
                        {"type": 2, "style": 4, "label": "Borrar aviso", "emoji": {"name": "🚫"}, "custom_id": f"deal:hide:rej_{msg_id}"}
                    ]
                }
            ]
            _discord_post_with_fallback(
                base_url, headers=bot_headers,
                payload={"content": stop_push_content, "components": dismiss_comp},
                fallback_content=stop_push_content, timeout=6)
        except Exception as e:
            print(f"[WARN] Error enviando notificación Push de rechazo (Bot): {_redact(e)}")

    elif via == "webhook" and WEBHOOK_URL and "http" in WEBHOOK_URL:
        base_wh = WEBHOOK_URL.split("?")[0].rstrip("/")
        old_msg_url = f"{base_wh}/messages/{msg_id}"
        try:
            _discord_send("DELETE", old_msg_url, timeout=5, attempts=1)
            _discord_post_with_fallback(WEBHOOK_URL, payload={"content": stop_push_content},
                                        fallback_content=stop_push_content, timeout=6)
        except Exception as e:
            print(f"[WARN] Error enviando notificación Push de rechazo (Webhook): {_redact(e)}")


def _delete_flash_message(flash_message):
    """Borra el mensaje Flash previo de Discord (vía bot o webhook) si existe."""
    if not (flash_message and isinstance(flash_message, dict) and flash_message.get("message_id")):
        return
    f_id = flash_message["message_id"]
    f_via = flash_message.get("via")
    if f_via == "bot" and BOT_TOKEN and ALERTS_CHANNEL_ID:
        del_url = f"https://discord.com/api/v10/channels/{ALERTS_CHANNEL_ID}/messages/{f_id}"
        _discord_send("DELETE", del_url, headers={"Authorization": f"Bot {BOT_TOKEN}"}, timeout=5, attempts=1)
    elif f_via == "webhook" and WEBHOOK_URL and "http" in WEBHOOK_URL:
        base_wh = WEBHOOK_URL.split("?")[0].rstrip("/")
        del_url = f"{base_wh}/messages/{f_id}"
        _discord_send("DELETE", del_url, timeout=5, attempts=1)


def send_discord_alert(
    conn, platform, item_id, title, description, price, landed_cost, fees,
    target, ai_data, cex_data, enhanced_cover_bytes=None, kit_folder="", optimal_price=0.0,
    charger_penalty=0.0, net_profit=0.0, item_url="", checkout_url=None, image_url="",
    seller_city="España", is_local=False, country_tag="ES", shipping_label="📦 Envío disponible",
    price_drop_info=None, image_urls=None, flash_message=None, fraud_banner="", seller=None,
    item_vec=None, seller_id="", listing_published_at=None, listing_age_text="", evaluation=None, radar_id=None,
    owner=None, result=None
):
    """Registra la oportunidad y encola su aviso en una sola transacción (4A.2) y lo entrega en el acto.

    Con `evaluation` (escáneres): la reclamación del aviso (`notification_claims`), `deals`, el contexto, la decisión
    del radar (evaluated) y un trabajo por destino (Discord y, si suena, ntfy) se confirman juntos o no se confirma
    nada. Si otro radar o proceso ya avisó, la evaluación se cierra como `notified_elsewhere` sin tocar `deals`.
    Después, fuera de la transacción, Discord y ntfy se envían en paralelo (ntfy no espera a Discord); lo que no se
    entregue se reintenta desde la bandeja de salida (drain_notification_outbox en el bucle de los escáneres).
    `result` (dict opcional) recibe el desenlace: queued | delivered | notified_elsewhere | digest | lost.
    Devuelve True si Discord confirmó la entrega en esta llamada."""
    plat = platform.upper()
    deal_id = f"{plat[:3]}_{item_id}"[:40]
    mode = target.get("mode", "resale")
    ai_data.pop("_ntfy_dispatched", None)  # un veredicto reutilizado no debe arrastrar la marca
    result = result if isinstance(result, dict) else {}

    clean_item_url, clean_checkout_url = normalize_and_build_links(plat, item_id, item_url, checkout_url)
    clean_item_url = sanitize_item_url(clean_item_url, plat) or clean_item_url
    clean_checkout_url = sanitize_item_url(clean_checkout_url, plat) or clean_checkout_url

    score = int(ai_data.get("deal_score", 8))
    deal_type = ai_data.get("deal_type", "direct_chollo")
    recommended_offer = int(round(float(ai_data.get("recommended_offer", 0) or 0)))
    offer_landed_cost = float(ai_data.get("offer_landed_cost", landed_cost) or landed_cost)
    offer_disc_pct = int(ai_data.get("offer_discount_pct", 0) or 0)

    # Generar siempre el mensaje de oferta en el idioma del vendedor
    haggle_target_price = recommended_offer if recommended_offer > 0 else max(15, int(round(price * 0.84)))
    haggle_msg = generate_multilingual_haggle_msg(
        title, description, country_tag, haggle_target_price, ai_data.get("identified_model", title)
    )
    ai_data["haggle_message"] = haggle_msg

    s_id = seller_id or (str(seller.get("id") or seller.get("user_id") or "") if isinstance(seller, dict) else (str(seller) if seller else ""))
    should_push, quiet_reason = decide_alert_push(conn, plat, deal_type, net_profit, mode=mode, seller=seller,
                                                valuation_confidence=ai_data.get("valuation_confidence"),
                                                score=score, price_cap_hit=bool(ai_data.get("price_cap_hit")))
    ai_data["_alert_push"] = should_push
    top_deal = is_top_deal(deal_type, score, mode)
    silent_mode = str(get_notification_policy().get("silent_mode", "individual")).strip().lower()
    digest = not should_push and silent_mode == "digest"

    identified_model = ai_data.get("identified_model", title)
    vis_conf = str(ai_data.get("visual_confidence", "alta")).upper()
    vis_notes = ai_data.get("visual_notes") or "Producto verificado visualmente en fotos."
    case_penalty = float(ai_data.get("case_penalty", 0.0) or 0.0)

    loc_badge = f"📍 **{seller_city}** 🔥 *(¡EN MANO SEVILLA!)*" if is_local else f"📍 {seller_city} ({country_tag})"
    ship_badge = f"{shipping_label}: +{fees:.1f}€" if fees > 0 else "🤝 Trato en mano / Envío Gratis (0€)"

    search_term_used = re.sub(r"\(.*?\)", "", ai_data.get("cex_search_query", identified_model[:35])).strip()
    if cex_data and cex_data.get("box_id"):
        cex_link = f"https://es.webuy.com/product-detail?id={urllib.parse.quote(cex_data['box_id'])}"
    else:
        cex_link = f"https://es.webuy.com/search?stext={urllib.parse.quote(search_term_used)}"

    base_cost_for_cex = (offer_landed_cost if deal_type == "offer_opportunity" else landed_cost) + charger_penalty + case_penalty

    seller_line = format_seller_line(seller)

    # T1.13: ya no se pide a la IA; el mensaje rápido sale siempre de la plantilla
    fast_msg = "Hola! Me interesa, funciona todo bien? Si está disponible te lo compro ahora mismo por la aplicación."

    # Si es un 10/10, el enlace principal lleva directo al Checkout 1-Tap; en caso contrario lleva directo al anuncio
    primary_action_url = clean_checkout_url if (score == 10 and deal_type not in ("offer_opportunity", "high_risk_opportunity")) else clean_item_url

    location_label = seller_city if (seller_city and seller_city != "España") else (country_tag or seller_city or "")
    line1 = format_alert_headline(
        model=identified_model,
        price=price,
        net_profit=net_profit,
        platform=plat,
        location=location_label,
        deal_type=deal_type,
        recommended_offer=recommended_offer,
        score=score,
        mode=mode,
    )

    if deal_type == "offer_opportunity":
        color = PLATFORM_COLORS["OFFER_OPPORTUNITY"]
    elif deal_type == "high_risk_opportunity":
        color = 0xE67E22
    elif mode == "personal":
        color = PLATFORM_COLORS["PERSONAL"]
    else:
        color = 0xFFAA00 if score == 10 else (0x2ECC71 if is_local else PLATFORM_COLORS.get(plat, 0x3498DB))

    msg_flags = {} if should_push else {"flags": DISCORD_SILENT_FLAG}
    content_lines = [line1]
    if _valid_http(clean_item_url):
        content_lines.append(clean_item_url)
    if should_push and ALERT_USER_ID:
        content_lines.append(f"<@{ALERT_USER_ID}>")
    elif not should_push:
        content_lines.append(f"🔕 *Sin aviso sonoro: {quiet_reason}*")
    push_notification_content = "\n".join(content_lines)

    clean_embed_desc = _compact_text(html.unescape(description or "Sin descripción."), 200)
    footer_text = _compact_text(f"Boti Sniper · {target['name']} · ID: {deal_id} · {datetime.now().strftime('%H:%M:%S')}", 90)

    p2p_net = float(ai_data.get("p2p_net_profit", net_profit))
    p2p_roi = float(ai_data.get("p2p_roi_pct", round((p2p_net / max(1.0, landed_cost)) * 100.0, 1)))
    p2p_market = float(optimal_price)
    sign_p = "+" if p2p_net >= 0 else ""

    verdict_parts = [f"⭐ {score}/10 · Confianza {vis_conf}"]
    if ai_data.get("valuation_confidence"):
        verdict_parts.append(f"Valoración P2P: confianza {ai_data['valuation_confidence']}")
    if price_drop_info:
        verdict_parts.append(f"📉 Bajada -{price_drop_info['drop_eur']:.0f} € (antes {price_drop_info['old_price']:.0f} €)")
    if deal_type == "high_risk_opportunity" or ai_data.get("is_anomalously_low"):
        verdict_parts.append("⚠️ Precio anómalo: pagar SOLO con protección dentro de la app.")
    if fraud_banner:
        verdict_parts.append(_compact_text(fraud_banner, 140))
    verdict_parts.append(_compact_text(vis_notes, 180))
    if charger_penalty > 0:
        verdict_parts.append("⚠️ Sin cargador (-12€)")
    if case_penalty > 0:
        verdict_parts.append("⚠️ Sin caja (-12€)")
    verdict_val = (" | ".join(verdict_parts[:2]) + ("\n" + "\n".join(verdict_parts[2:]) if len(verdict_parts) > 2 else ""))[:450]

    if cex_data and cex_data.get("cash", 0) > 0:
        net_cash = cex_data["cash"] - base_cost_for_cex
        net_voucher = cex_data["voucher"] - base_cost_for_cex
        sc = "+" if net_cash >= 0 else ""
        sv = "+" if net_voucher >= 0 else ""
        extras_tag = f" (+{len(ai_data['bundled_matches'])} extras)" if ai_data.get("bundled_matches") else ""
        cex_summary = (
            f"🏷️ `{_compact_text(cex_data.get('box_name', ''), 65)}`{extras_tag}\n"
            f"💵 Efectivo: **{cex_data['cash']:.0f} €** (`{sc}{net_cash:.0f} €` neto) · "
            f"🎟️ Vale: **{cex_data['voucher']:.0f} €** (`{sv}{net_voucher:.0f} €`)\n"
            f"📈 Reventa P2P: **{p2p_market:.0f} €** (`{sign_p}{p2p_net:.0f} €`, ROI {p2p_roi:.0f}%) · [Ficha CeX]({cex_link})"
        )[:450]
    else:
        cex_summary = (
            f"{_compact_text(target.get('cex_cash_ref', 'Sin referencia CeX'), 80)}\n"
            f"📈 Reventa P2P: **{p2p_market:.0f} €** (`{sign_p}{p2p_net:.0f} €`, ROI {p2p_roi:.0f}%) · [Buscar en CeX]({cex_link})"
        )[:450]

    if ai_data.get("price_cap_hit"):  # radares por tope: el criterio del usuario, antes que CeX
        cex_summary = (f"🎯 Tope de chollo: **{float(ai_data.get('price_cap') or 0):.0f} €** · "
                       f"precio habitual **{float(ai_data.get('ref_price') or 0):.0f} €**\n{cex_summary}")[:450]

    seller_val = f"{_compact_text(seller_line.strip(), 170)}\n{loc_badge} · {ship_badge}"[:320]

    if deal_type == "offer_opportunity":
        action_val = (
            f"🤝 Ofertar **{recommended_offer} €** (-{offer_disc_pct}%, puesto ~{offer_landed_cost:.0f} €)\n"
            f"```text\n{_compact_text(haggle_msg, 240)}\n```"
        )[:380]
    else:
        action_val = (
            f"💳 Puesto en casa: **{landed_cost:.0f} €** (anuncio {price:.0f} €)\n"
            f"```text\n{_compact_text(fast_msg, 200)}\n```"
        )[:380]

    fields = [
        {"name": "Veredicto IA", "value": verdict_val, "inline": False},
        {"name": "CeX", "value": cex_summary, "inline": False},
        {"name": "Vendedor", "value": seller_val, "inline": False},
        {"name": "Acción", "value": action_val, "inline": False},
    ]

    embed = {
        "title": line1,
        "color": color,
        "description": clean_embed_desc,
        "fields": fields,
        "footer": {"text": footer_text}
    }
    if _valid_http(primary_action_url):
        embed["url"] = primary_action_url

    if not enhanced_cover_bytes and _valid_http(image_url):
        embed["image"] = {"url": image_url}

    has_distinct_checkout = bool(clean_checkout_url and clean_checkout_url != clean_item_url)
    row1_buttons = []
    if deal_type == "offer_opportunity":
        row1_buttons.append({"type": 2, "style": 5, "label": f"🤝 Abrir y Ofertar {recommended_offer}€", "url": clean_item_url})
        if has_distinct_checkout:
            row1_buttons.append({"type": 2, "style": 5, "label": f"⚡ Checkout Directo ({price:.0f}€)", "url": clean_checkout_url})
    elif deal_type == "high_risk_opportunity":
        row1_buttons.append({"type": 2, "style": 5, "label": "⚠️ Inspeccionar Anuncio (Precaución)", "url": clean_item_url})
        if has_distinct_checkout:
            row1_buttons.append({"type": 2, "style": 5, "label": f"🛒 Pago Protegido ({price:.0f}€)", "url": clean_checkout_url})
    else:
        if has_distinct_checkout:
            row1_buttons.append({"type": 2, "style": 5, "label": f"⚡ Pago Directo 1-Tap ({price:.0f}€)", "url": clean_checkout_url})
            row1_buttons.append({"type": 2, "style": 5, "label": "💬 Abrir Anuncio / Chat", "url": clean_item_url})
        else:
            row1_buttons.append({"type": 2, "style": 5, "label": f"⚡ Comprar en {plat.capitalize()} ({price:.0f}€)", "url": clean_item_url})

    row1_buttons.append({"type": 2, "style": 5, "label": "🏪 Ficha CeX", "url": cex_link})
    # Un botón de enlace sin URL válida hace que Discord rechace todo el mensaje (400)
    row1_buttons = [b for b in row1_buttons if b.get("style") != 5 or _valid_http(b.get("url"))]

    components = [
        {"type": 1, "components": row1_buttons},
        {
            "type": 1,
            "components": [
                {"type": 2, "style": 3, "label": "¡Comprado! -> Reventa", "emoji": {"name": "✅"}, "custom_id": f"deal:buy:{deal_id}"},
                {"type": 2, "style": 1, "label": "Mensajes / Regateo 1-Clic", "emoji": {"name": "📋"}, "custom_id": f"deal:msg:{deal_id}"},
                {"type": 2, "style": 2, "label": "Grados CeX", "emoji": {"name": "📊"}, "custom_id": f"deal:cex:{deal_id}"},
                {"type": 2, "style": 2, "label": "Calificar", "emoji": {"name": "📝"}, "custom_id": f"deal:rate:{deal_id}"},
                {"type": 2, "style": 4, "label": "Descartar", "emoji": {"name": "🚫"}, "custom_id": f"deal:hide:{deal_id}"}
            ]
        }
    ]

    # ---- Mensaje (puro). Se guarda en la bandeja de salida: un reintento tras reiniciar no necesita memoria. ----
    bot_payload = {"content": push_notification_content, "embeds": [embed], "components": components, **msg_flags}
    wh_payload = {"content": push_notification_content, "embeds": [embed], **msg_flags}
    discord_job_payload = {
        "deal_id": deal_id, "bot": bot_payload, "webhook": wh_payload, "fallback": push_notification_content,
        "flags": msg_flags, "components": components,
        # Si había un mensaje Flash previo (Fase 1) se borra justo antes del aviso final, que es un POST NUEVO
        # para que salte la 2.ª notificación en el móvil con el veredicto de la IA
        "flash": flash_message if isinstance(flash_message, dict) else None,
        "cover_b64": base64.b64encode(enhanced_cover_bytes).decode("ascii") if enhanced_cover_bytes else None,
    }
    ntfy_payload = None
    if should_push and NTFY_TOPIC_URL and not digest:
        ntfy_payload = build_ntfy_publish(
            {"title": title, "price": price, "platform": plat, "url": clean_item_url,
             # En Vinted seller_city es una etiqueta ("Vinted (Sony)"): para el titular vale el país
             "seller_city": "" if (plat == "VINTED" or seller_city in ("", "España")) else seller_city,
             "country_tag": country_tag, "seller": seller if isinstance(seller, dict) else {}},
            build_ntfy_analysis_payload(ai_data, cex_data, net_profit, target=target, score=score))

    # ---- Transacción: reclamación + oportunidad + decisión + trabajos (todo o nada; sin red dentro) ----
    owner = owner or _outbox_owner()
    radar_id = radar_id or target.get("id") or "radar"
    try:
        status, job_ids = _commit_alert(
            conn, evaluation=evaluation, plat=plat, item_id=item_id, radar_id=radar_id, owner=owner, deal_id=deal_id,
            price=price, register=lambda tx: register_deal_in_db(
                tx, deal_id, plat, item_id, target, title, description, price, landed_cost, fees,
                optimal_price, net_profit, ai_data, cex_data, clean_item_url, clean_checkout_url, image_url,
                kit_folder, seller_city=seller_city, is_local=is_local, image_urls=image_urls,
                item_vec=item_vec, seller_id=s_id),
            context=lambda tx: save_alert_context(
                tx, deal_id, seller=seller, ai_data=ai_data, fraud_banner=fraud_banner, country_tag=country_tag,
                extra={"seller_id": s_id, "listing_age_text": str(listing_age_text or "")[:60],
                       "published_at_utc": _to_utc_iso(listing_published_at),
                       "push": should_push, "quiet_reason": quiet_reason, "top_deal": top_deal}),
            discord_payload=None if digest else discord_job_payload, ntfy_payload=ntfy_payload)
    except Exception as e:
        print(f"[ALERTA] {deal_id}: no se pudo registrar la oportunidad ({type(e).__name__}: {_redact(e)}); "
              "la evaluación vuelve a quedar pendiente")
        result["status"] = "lost"
        return False
    result["status"] = status
    if status == "notified_elsewhere":
        return False
    if digest:
        _delete_flash_message(flash_message)
        print(f"[SILENT DIGEST] {deal_id} ({plat}) guardado para resumen diario ({quiet_reason})")
        return False
    if ntfy_payload is not None:
        ai_data["_ntfy_dispatched"] = True  # el escáner no debe repetir el push

    # ---- Entrega inmediata (fuera de la transacción): Discord y ntfy en paralelo ----
    states = dispatch_notification_jobs(conn, job_ids, owner=owner)
    delivered = any(st == "delivered" for jid, st in states.items() if ":discord:" in jid)
    result["status"] = "delivered" if delivered else "queued"
    result["jobs"] = states
    if not delivered:
        detail = ", ".join(f"{k.split(':')[-2]}={v}" for k, v in states.items())
        print(f"[DISCORD ERROR] Alerta {deal_id} no entregada aún ({detail}); queda en la bandeja de salida")
    return delivered


# ==================== BANDEJA DE SALIDA DE AVISOS (4A.2) ====================

class _AlertLost(Exception):
    """La reclamación de la evaluación ya no es de este proceso: se deshace la transacción."""


_OUTBOX_LAST_DRAIN = 0.0
OUTBOX_DRAIN_INTERVAL_S = 15.0
OUTBOX_JOIN_TIMEOUT_S = 75.0   # < concesión de la bandeja (90 s): lo que no termine se recupera como ambiguo


def _outbox_owner():
    return f"outbox:{socket.gethostname()}:{os.getpid()}"


def _commit_alert(conn, *, evaluation, plat, item_id, radar_id, owner, deal_id, price, register, context,
                  discord_payload, ntfy_payload, now=None):
    """Una transacción BEGIN IMMEDIATE: reclamación del aviso, deals, contexto, decisión y trabajos.
    Devuelve (estado, job_ids). Lanza si algo falla (rollback: no queda nada a medias)."""
    now = time.time() if now is None else float(now)
    _outbox.ensure_schema(conn)
    saved_rv = evaluation.decision.row_version if evaluation is not None else None
    try:
        with _outbox.atomic(conn) as tx:
            generation = now
            if evaluation is not None:
                if not _evs.claim_notification(tx, plat, item_id, radar_id, price, owner, now=now):
                    print(f"[{plat} AVISO YA ENVIADO] {deal_id} aprobado por {radar_id}; otro radar ya avisó.")
                    if not evaluation.approve("notified_elsewhere", conn=tx):
                        raise _AlertLost("reclamación perdida")
                    return "notified_elsewhere", []
            register(tx)
            if tx.execute("SELECT 1 FROM deals WHERE deal_id = ?", (deal_id,)).fetchone() is None:
                raise RuntimeError("deals sin la oportunidad")
            context(tx)
            if evaluation is not None and not evaluation.approve("alerted", conn=tx):
                raise _AlertLost("reclamación perdida")
            jobs = []
            if discord_payload is not None:
                jobs.append(dict(job_id=_outbox.job_id("alert", plat, item_id, "discord", generation), kind="alert",
                                 channel="discord", platform=plat, item_id=item_id, radar_id=radar_id,
                                 deal_id=deal_id, payload=discord_payload))
            if ntfy_payload is not None:
                jobs.append(dict(job_id=_outbox.job_id("alert", plat, item_id, "ntfy", generation), kind="alert",
                                 channel="ntfy", platform=plat, item_id=item_id, radar_id=radar_id,
                                 deal_id=deal_id, payload=ntfy_payload))
            _outbox.enqueue(tx, jobs, now=now)
            return ("digest" if discord_payload is None else "queued"), [j["job_id"] for j in jobs]
    except Exception:
        if evaluation is not None:  # rollback: la evaluación sigue reclamada en la BD; se devuelve como pendiente
            evaluation.decision.row_version = saved_rv
            evaluation.open = True
            try:
                evaluation.release()
            except Exception:
                pass
        raise


def _outbox_discord_transport(job):
    """Un intento de entrega a Discord (red, sin BD). Bot con nonce + enforce_nonce; webhook solo si no hay bot o el
    bot falla de forma definitiva y no ambigua."""
    p = job.get("payload") or {}
    if not _outbox.resend_allowed(job):
        return _outbox.Result("ambiguous", error="entrega ambigua previa: no se reenvía (política)")
    if p.get("flash") and int(job.get("attempts") or 1) <= 1:
        _delete_flash_message(p["flash"])
    cover = base64.b64decode(p["cover_b64"]) if p.get("cover_b64") else None

    def _mp(payload, field):
        def _build():
            mp = CurlMime()
            mp.addpart(name="payload_json", content_type="application/json", data=json.dumps(payload).encode("utf-8"))
            mp.addpart(name=field, content_type="image/jpeg", filename="portada_chollo.jpg", data=cover)
            return mp
        return _build

    flags = p.get("flags") or {}
    timeout = 15 if cover else 10
    last = None
    route_locked = job.get("route") if int(job.get("ambiguous") or 0) else None  # tras un ambiguo, misma ruta
    if BOT_TOKEN and ALERTS_CHANNEL_ID and route_locked in (None, "bot"):
        nonce = {"nonce": _outbox.discord_nonce(job["job_id"]), "enforce_nonce": True}
        payload = {**(p.get("bot") or {}), **nonce}
        if cover:
            payload.setdefault("embeds", [{}])[0]["image"] = {"url": "attachment://portada_chollo.jpg"}
        headers = {"Authorization": f"Bot {BOT_TOKEN}"}
        if not cover:
            headers["Content-Type"] = "application/json"
        st = {}
        ok, status, mid = _discord_post_with_fallback(
            f"https://discord.com/api/v10/channels/{ALERTS_CHANNEL_ID}/messages", headers=headers, payload=payload,
            fallback_content=p.get("fallback", ""), flags=flags, timeout=timeout, state=st, attempts=1,
            multipart=_mp(payload, "files[0]") if cover else None, fallback_extra=nonce)
        last = _discord_result(ok, status, mid, st, "bot")
        if last.outcome in ("delivered", "ambiguous", "retry") or route_locked == "bot":
            return last
    if WEBHOOK_URL and "http" in WEBHOOK_URL and route_locked in (None, "webhook"):
        sep = "&" if "?" in WEBHOOK_URL else "?"
        payload = dict(p.get("webhook") or {})
        if cover:
            payload.setdefault("embeds", [{}])[0]["image"] = {"url": "attachment://portada_chollo.jpg"}
        st = {}
        ok, status, mid = _discord_post_with_fallback(
            f"{WEBHOOK_URL}{sep}wait=true", payload=payload, fallback_content=p.get("fallback", ""), flags=flags,
            timeout=timeout, state=st, attempts=1, multipart=_mp(payload, "file") if cover else None)
        return _discord_result(ok, status, mid, st, "webhook")
    return last or _outbox.Result("permanent", error="sin bot ni webhook de Discord configurados")


def _discord_result(ok, status, mid, st, route):
    if ok:
        return _outbox.Result("delivered", status=status, provider_ref=mid, route=route)
    err = _redact(st.get("err", ""))[:200]
    if st.get("ambiguous"):
        return _outbox.Result("ambiguous", status=status, error=err, route=route)
    if status == 429:
        return _outbox.Result("retry", status=429, retry_after=st.get("retry_after"), error=err, route=route)
    if status is None or status >= 500 or st.get("connect_error"):
        return _outbox.Result("retry", status=status, error=err, route=route)
    return _outbox.Result("permanent", status=status, error=err, route=route)


def _ntfy_reconcile(payload, since_s):
    """¿Publicó ntfy ya este aviso? Consulta la caché del tema (`poll=1&since=`) y busca el mismo título y enlace.
    Devuelve el id del mensaje, False si la caché responde y no está, o None si no se puede comprobar (sin permiso de
    lectura, caché desactivada, error)."""
    try:
        topic = payload.get("topic") or NTFY_TOPIC_URL.rstrip("/").rsplit("/", 1)[1]
        url = f"{_ntfy_base()}/{topic}/json?poll=1&since={max(60, int(since_s))}s"
        resp = HTTP_SESSION.get(url, headers=_ntfy_headers(), timeout=4)
        if resp.status_code != 200:
            return None
        for line in (resp.text or "").splitlines():
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if (msg.get("event") == "message" and msg.get("title") == payload.get("title")
                    and msg.get("click") == payload.get("click")):
                return str(msg.get("id") or "ok")
        return False
    except Exception:
        return None


def _outbox_ntfy_transport(job):
    """Un intento de push ntfy (red, sin BD). Tras un intento ambiguo, primero reconcilia con la caché del tema."""
    p = job.get("payload") or {}
    since = time.time() - float(job.get("created_at") or time.time()) + 60
    if int(job.get("ambiguous") or 0):
        found = _ntfy_reconcile(p, since)
        if found:
            return _outbox.Result("delivered", provider_ref=found, reconciled=True)
        if found is None and not _outbox.resend_allowed(job):
            return _outbox.Result("ambiguous", error="entrega ambigua no comprobable: no se reenvía (política)")
    try:
        resp = HTTP_SESSION.post(_ntfy_base(), json=p, headers=_ntfy_headers(), timeout=3)
    except std_requests.exceptions.ConnectTimeout as e:
        return _outbox.Result("retry", error=f"{type(e).__name__}")
    except Exception as e:
        found = _ntfy_reconcile(p, since)  # timeout o corte tras enviar: puede haber llegado
        if found:
            return _outbox.Result("delivered", provider_ref=found, reconciled=True)
        return _outbox.Result("ambiguous", error=_redact(f"{type(e).__name__}: {e}")[:200])
    status = resp.status_code
    if status in (200, 201):
        try:
            ref = str((resp.json() or {}).get("id") or "")
        except Exception:
            ref = ""
        return _outbox.Result("delivered", status=status, provider_ref=ref or None)
    if status == 429:
        ra = None
        try:
            ra = float((getattr(resp, "headers", None) or {}).get("Retry-After"))
        except (TypeError, ValueError):
            ra = None
        return _outbox.Result("retry", status=429, retry_after=ra)
    if status >= 500:
        return _outbox.Result("retry", status=status)
    return _outbox.Result("permanent", status=status, error=_redact(getattr(resp, "text", "") or "")[:200])


def _outbox_transports():
    return {"discord": _outbox_discord_transport, "ntfy": _outbox_ntfy_transport}


def _outbox_parallel(calls):
    """Ejecuta los envíos en hilos (solo red; ninguna conexión SQLite cruza de hilo). ntfy no espera a Discord."""
    results = [None] * len(calls)

    def _run(i, job, fn):
        results[i] = _outbox._safe_call(fn, job)

    threads = []
    for i, (job, fn) in enumerate(calls):
        th = threading.Thread(target=_run, args=(i, job, fn), daemon=True,
                              name="ntfy-push" if job["channel"] == "ntfy" else f"{job['channel']}-alert")
        th.start()
        threads.append(th)
    deadline = time.monotonic() + OUTBOX_JOIN_TIMEOUT_S
    for th in threads:
        th.join(timeout=max(0.0, deadline - time.monotonic()))
    return results


def _outbox_on_result(conn, job, res):
    """Tras registrar: message_id de Discord (lo usa el ciclo de vida de la alerta) y métricas."""
    p = job.get("payload") or {}
    if job["channel"] == "discord" and res.outcome == "delivered" and res.provider_ref:
        if res.route == "webhook":
            _save_discord_message_id(conn, p.get("deal_id") or job.get("deal_id"), res.provider_ref, "", "webhook",
                                     content=p.get("fallback"))
        else:
            _save_discord_message_id(conn, p.get("deal_id") or job.get("deal_id"), res.provider_ref,
                                     ALERTS_CHANNEL_ID, "bot", content=p.get("fallback"),
                                     components=p.get("components"))
    if job.get("status") in ("uncertain", "failed") or res.reconciled:
        print(f"[OUTBOX] {job['job_id']} -> {job.get('status')} ({res.outcome}, {res.status}, {res.error[:120]})")
        try:
            from logger import log_metric
            log_metric("outbox_" + ("reconciled" if res.reconciled else job.get("status")), service="core_engine",
                       channel=job["channel"], kind=job.get("kind"), status=res.status, detail=res.error[:200])
        except Exception:
            pass


def dispatch_notification_jobs(conn, job_ids=None, *, owner=None, limit=10, quick_retry_s=5.0, max_rounds=3):
    """Entrega trabajos de la bandeja de salida. Con job_ids (justo tras encolar) repite en el acto los que vencen en
    menos de quick_retry_s (5xx, 429 corto, ambiguo con nonce), como hacían los reintentos de _discord_send.
    Devuelve {job_id: estado}."""
    owner = owner or _outbox_owner()
    states = {}
    pending = list(job_ids) if job_ids is not None else None
    run_at = None
    for _ in range(max_rounds):
        out = _outbox.run(conn, owner, _outbox_transports(), job_ids=pending, limit=limit, now=run_at,
                          run_parallel=_outbox_parallel, on_result=_outbox_on_result)
        for job, _res, state in out:
            states[job["job_id"]] = state
        if job_ids is None:
            break
        pending = [j for j, st in states.items() if st == "deferred"]
        if not pending:
            break
        row = conn.execute(f"SELECT MIN(next_attempt_at) FROM notification_outbox WHERE job_id IN "
                           f"({', '.join('?' for _ in pending)})", pending).fetchone()
        wait = (row[0] or 0) - time.time() if row else quick_retry_s + 1
        if wait > quick_retry_s:
            break
        time.sleep(max(0.0, wait))
        run_at = max(time.time(), row[0] or 0)  # ya se esperó hasta el vencimiento
    return states


def health_report(conn, now=None):
    """Salud funcional (4A.2): servicios, bandeja de avisos, espejo CeX y aplazados. Solo lectura de la BD."""
    return _svc.report(conn, outbox=_outbox.health(conn, now=now), cex=cex_sync_health(conn, now=now), now=now)


def drain_notification_outbox(conn, *, force=False):
    """Barrido periódico desde los escáneres (como mucho cada 15 s): reintentos vencidos y reclamaciones abandonadas.
    Una consulta indexada cuando no hay nada que hacer."""
    global _OUTBOX_LAST_DRAIN
    now = time.time()
    if not force and now - _OUTBOX_LAST_DRAIN < OUTBOX_DRAIN_INTERVAL_S:
        return {}
    _OUTBOX_LAST_DRAIN = now
    try:
        return dispatch_notification_jobs(conn, None)
    except Exception as e:  # el barrido nunca tumba el escáner; lo pendiente sigue en la BD
        if "no such table" not in str(e):
            print(f"[OUTBOX] barrido: {type(e).__name__}: {e}")
        return {}
