#!/usr/bin/env python3
"""Sniper Vision Evals (5A): comparar modelos y configuraciones de imagen contra referencias HUMANAS.

Sustituye a tools/ab_image_resolution.py (A/B 384/768 con REST propio, fuera del gateway). Todo pasa ahora por
`core_engine.ai_gateway_call` (reserva atómica por intento, ai_cost_log, topes diario y mensual) en modo estricto:
modelo y proveedor explícitos, sin cadena por defecto, sin respaldos ni sustituciones, sin caché de prompts.

    python3 -I tools/vision_eval.py inventory [--db RUTA] [--kits DIR ...] [--emit-candidates F]   solo lectura
    tools/run_isolated.sh tools/vision_eval.py candidates                                           tabla de modelos
    tools/run_isolated.sh tools/vision_eval.py plan --round 1 --cases 50 | --cases-file C          análisis y coste máx.
    tools/run_isolated.sh tools/vision_eval.py run --cases-file C --out DIR [--round 1|2 ...]     SIMULADO
    ... run ... --live --approve <run_id> --max-usd 0.30                                           real (autorizado)
    tools/run_isolated.sh tools/vision_eval.py score --out DIR                                      métricas

- Simulado por defecto: `run` sin `--live` no abre la red; escribe filas `simulated: true` (coste 0) para probar el
  circuito y las métricas. `--live` exige además `--approve` igual al identificador de la ejecución y `--max-usd`.
- Cada ejecución tiene su identificador (`run_id`), un `run.json` (modelos, configuraciones, versión y huella del
  prompt, huella del fichero de casos, versión del código) y `results.jsonl` (una línea por caso, modelo y
  configuración). Reanudable: lo ya hecho no se repite (`--retry-errors` repite solo los errores). Reproducible:
  temperatura 0, mismo prompt, mismas fotos (huella SHA-256 de cada imagen enviada).
- Resultados fuera de Git y fuera de las tablas comerciales: solo el coste queda en ai_cost_log (platform «EVAL»,
  call_type «vision_eval», request_id «ve<run>-<n>») porque cuenta en los topes globales.
- 5B.1: tope conjunto de EXPERIMENT_CAP_USD para todas las ejecuciones (coste anotado + reservas pendientes + cota
  del siguiente intento, con holgura; registro `vision_eval_gasto.json` junto a la BD), tope diario de evaluación,
  margen mínimo para producción y una sola evaluación real a la vez.
- Verdad: SOLO la referencia humana de cada caso (`human`). El acuerdo entre modelos nunca se usa como verdad; un
  caso sin referencia cuenta como «sin referencia» y no entra en el acierto.
"""
import argparse
import base64
import collections
import datetime as _dt
import hashlib
import io
import json
import math
import os
import re
import sqlite3
import subprocess
import sys
import time
import uuid

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(_ROOT, "app") if os.path.isdir(os.path.join(_ROOT, "app")) else _ROOT)

EVAL_PROMPT_VERSION = "veval-v1-2026.12.11"
CALL_TYPE = "vision_eval"
PLATFORM = "EVAL"
IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp")
CATEGORIES = ("consola", "juego", "componente", "lote", "accesorio", "ambiguo")

# 5B.1: límites del experimento, en código para que ningún argumento los amplíe.
EXPERIMENT_CAP_USD = 1.00        # autorizado para las DOS rondas juntas (todas las ejecuciones, para siempre)
EVAL_DAILY_CAP_USD = 0.10        # gasto de evaluación por día de Madrid: la producción tiene prioridad
MIN_KEEP_DAILY_USD = 0.12        # margen diario que se deja a producción (--keep-daily-usd solo puede subirlo)
MIN_KEEP_MONTHLY_USD = 1.0       # margen mensual que se deja a producción (--keep-monthly-usd solo puede subirlo)
BOUND_SAFETY = 1.25              # holgura sobre la cota del siguiente intento, por si el proveedor cuenta de más

# Candidatos (identificadores exactos verificados el 11/12/2026: documentación de Gemini y catálogo de OpenRouter).
CANDIDATES = {
    "gemini-3.5-flash-lite": {"provider": "gemini", "image": True, "json": "structured_outputs",
                              "note": "producción; estable desde el 21/07/2026"},
    "gemini-3.8-flash": {"provider": "gemini", "image": True, "json": "structured_outputs",
                         "note": "estable desde el 02/09/2026; 0,75/3,75 hasta el 31/12/2026 y 1,50/7,50 desde el 01/01/2027; "
                                 "razonamiento obligatorio (salida máx. 2048 en el gateway)"},
    "qwen/qwen3.7-flash": {"provider": "openrouter", "image": True, "json": "response_format (sin structured_outputs)",
                           "note": "OpenRouter, creado el 27/07/2026"},
    "qwen/qwen3.8-flash": {"provider": "openrouter", "image": True, "json": "structured_outputs",
                           "note": "OpenRouter, creado el 26/08/2026"},
}
ROUND1_MODELS = list(CANDIDATES)
ROUND1_CONFIGS = ["d512-n3-full"]
ROUND2_CONFIGS = ["d384-n3-full", "d512-n3-full", "d768-n3-full", "d512-n1-full", "d512-n1-crop"]
HIRES_CONFIG = "d1024-n3-full"

# Tokens por imagen (cota): Gemini 3 cobra por `media_resolution` y no por píxeles (por defecto 1.120 por imagen,
# docs «media-resolution»; en producción se miden ≈ 1.064 a 384 px). Qwen: ≈ 1 token por parche de 28×28 px; se
# asume la foto 4:3 y un 25 % de margen.
GEMINI_IMAGE_TOKENS = 1120
PROMPT_CHARS_PER_TOKEN = 3
TYPICAL_OUTPUT_TOKENS = {"lite": 250, "thinking": 1000}

SCHEMA = {
    "main_product_present": "bool: ¿se ve o se describe el producto principal del radar?",
    "product": "producto principal identificado (p. ej. «Nintendo Switch Lite»)",
    "variant": "modelo/variante exactos (p. ej. «HDH-001 turquesa», «PSP-3004»), o «»",
    "items": "lista [{\"name\": str, \"qty\": int}] con TODO lo que se vende, producto principal incluido",
    "authenticity": "original | dudosa | falsa | no_verificable",
    "condition": "ok | defecto | no_evaluable",
    "confidence": "alta | media | baja",
    "evaluable": "bool: false si las fotos no permiten identificar",
    "notes": "≤ 25 palabras",
}
SCHEMA_TYPES = {"main_product_present": bool, "product": str, "variant": str, "items": list, "authenticity": str,
                "condition": str, "confidence": str, "evaluable": bool, "notes": str}
ENUMS = {"authenticity": {"original", "dudosa", "falsa", "no_verificable"},
         "condition": {"ok", "defecto", "no_evaluable"}, "confidence": {"alta", "media", "baja"}}


# ==================== PROMPT Y ESQUEMA ====================

def build_prompt(case):
    """Mismo prompt y mismos criterios para todos los modelos y configuraciones (solo cambian las fotos)."""
    keys = ", ".join(f'"{k}": {v}' for k, v in SCHEMA.items())
    return (
        "Evaluación de identificación visual de un anuncio de segunda mano (España/UE).\n"
        f"Tipo de radar: {case.get('radar_kind') or case.get('category') or 'desconocido'}\n"
        f"Título: {case.get('title') or ''}\nDescripción: {(case.get('description') or 'Sin descripción')[:800]}\n"
        f"Fotos adjuntas: {case.get('_n_images', 0)}\n\n"
        "INSTRUCCIONES: identifica con las FOTOS como prueba principal qué se vende exactamente. Enumera cada artículo "
        "con su cantidad; no inventes artículos que no se vean ni se describan. Autenticidad solo si se puede "
        "verificar en las fotos; si no, «no_verificable». Si las fotos no permiten identificar, evaluable=false y "
        "confidence=«baja».\n"
        f"Responde SOLO un JSON válido con estas claves exactas: {{{keys}}}"
    )


def prompt_sha(prompt_template_case=None):
    return hashlib.sha256(build_prompt(prompt_template_case or {"title": "", "description": ""}).encode()).hexdigest()


def validate_output(out):
    """Errores de esquema de una salida (lista vacía = válida)."""
    if not isinstance(out, dict):
        return ["no_es_objeto"]
    errs = []
    for k, typ in SCHEMA_TYPES.items():
        if k not in out:
            errs.append(f"falta:{k}")
        elif not isinstance(out[k], typ):
            errs.append(f"tipo:{k}")
        elif k in ENUMS and out[k] not in ENUMS[k]:
            errs.append(f"valor:{k}")
    for it in out.get("items") or [] if isinstance(out.get("items"), list) else []:
        if not (isinstance(it, dict) and isinstance(it.get("name"), str)):
            errs.append("items:formato")
            break
    return errs


# ==================== CONFIGURACIONES DE IMAGEN ====================

def parse_config(name):
    """«d512-n3-full» → {dim: 512, photos: 3, crop: full|center|bbox}."""
    m = re.fullmatch(r"d(\d{3,4})-n(\d)-(full|center|crop|bbox)", name)
    if not m:
        raise ValueError(f"configuración no válida: {name}")
    crop = {"crop": "center"}.get(m.group(3), m.group(3))
    return {"name": name, "dim": int(m.group(1)), "photos": int(m.group(2)), "crop": crop}


def _crop(img, mode, box=None):
    w, h = img.size
    if mode == "center":
        return img.crop((int(w * .15), int(h * .15), int(w * .85), int(h * .85)))
    if mode == "bbox" and box and len(box) == 4:  # recorte selectivo marcado por el humano (fracciones 0-1)
        x0, y0, x1, y1 = [float(v) for v in box]
        return img.crop((int(w * x0), int(h * y0), int(w * x1), int(h * y1)))
    return img


def build_images(case, cfg, base_dir):
    """Fotos del caso según la configuración: (lista b64, huellas SHA-256 de lo enviado, tamaños)."""
    from PIL import Image
    import core_engine as ce
    out, shas, sizes = [], [], []
    crops = case.get("crops") or {}
    for rel in (case.get("photos") or [])[:cfg["photos"]]:
        path = rel if os.path.isabs(rel) else os.path.join(base_dir, rel)
        with Image.open(path) as im:
            im = _crop(im.convert("RGB"), cfg["crop"], crops.get(rel))
            buf = io.BytesIO()
            im.save(buf, format="JPEG", quality=95)
        jpeg = bytes(ce.compress_image_to_jpeg_640(buf.getvalue(), max_dim=cfg["dim"]))
        with Image.open(io.BytesIO(jpeg)) as chk:
            sizes.append(chk.size)
        out.append(base64.b64encode(jpeg).decode("ascii"))
        shas.append(hashlib.sha256(jpeg).hexdigest())
    return out, shas, sizes


# ==================== COSTE MÁXIMO ====================

def _image_tokens(model, dim):
    if CANDIDATES.get(model, {}).get("provider", "gemini") == "gemini":
        return GEMINI_IMAGE_TOKENS
    return math.ceil(dim * dim * 0.75 / (28 * 28) * 1.25) + 16


def _output_cap(model):
    import core_engine as ce
    if CANDIDATES.get(model, {}).get("provider") == "gemini" and "lite" not in model:
        return ce.GEMINI_NON_LITE_MAX_OUTPUT_TOKENS
    return 500


def call_bound_usd(model, cfg, prompt_chars=2200, at=None, typical=False):
    """(usd, tarifa verificada?) de UNA llamada: cota (salida al máximo) o típica."""
    import ai_accounting as acct
    provider = CANDIDATES.get(model, {}).get("provider") or acct.provider_of(model)
    t_in = math.ceil(prompt_chars / PROMPT_CHARS_PER_TOKEN) + cfg["photos"] * _image_tokens(model, cfg["dim"])
    if typical:
        t_out = TYPICAL_OUTPUT_TOKENS["thinking" if _output_cap(model) > 500 else "lite"]
    else:
        t_out = _output_cap(model)
    tariff, _priced, _why = acct.resolve_tariff(provider, model, None, at)
    usd, _parts = acct.estimate_cost(tariff or acct.ceiling_tariff(at), acct.Usage(input_tokens=t_in, output_tokens=t_out))
    return usd, tariff is not None


def gateway_bound_usd(model, prompt_chars, n_images, at=None):
    """Cota que reserva el gateway para un intento (misma función y mismos argumentos que ai_gateway_call)."""
    import ai_accounting as acct
    provider = CANDIDATES.get(model, {}).get("provider") or acct.provider_of(model)
    return acct.unknown_usage_bound(provider, model, prompt_chars, n_images, _output_cap(model), at).usd


def attempt_bound_usd(model, cfg, prompt, n_images, at=None):
    """La mayor de las dos cotas (la de imagen de este fichero y la de la reserva del gateway) para UN intento."""
    own, _ = call_bound_usd(model, dict(cfg, photos=n_images), prompt_chars=len(prompt), at=at)
    return max(own, gateway_bound_usd(model, len(prompt), n_images, at))


def plan_sample(cases, models, configs, at=None):
    """Coste máximo con la muestra real: fotos y longitud del prompt de cada caso."""
    rows = []
    for m in models:
        for name in configs:
            cfg = parse_config(name)
            calls, mx, ty = 0, 0.0, 0.0
            for c in cases:
                n = min(cfg["photos"], len(c.get("photos") or []))
                if not n:
                    continue
                prompt = build_prompt(dict(c, _n_images=n))
                calls += 1
                mx += attempt_bound_usd(m, cfg, prompt, n, at)
                ty += call_bound_usd(m, dict(cfg, photos=n), prompt_chars=len(prompt), at=at, typical=True)[0]
            rows.append({"model": m, "config": name, "analyses": calls, "usd_max": round(mx, 4),
                         "usd_typical": round(ty, 4)})
    return {"analyses": sum(r["analyses"] for r in rows), "usd_max": round(sum(r["usd_max"] for r in rows), 4),
            "usd_typical": round(sum(r["usd_typical"] for r in rows), 4), "rows": rows}


def plan_round(models, configs, n_cases, hires_cases=0, at=None):
    rows, total_max, total_typ = [], 0.0, 0.0
    for m in models:
        for name in configs + ([HIRES_CONFIG] if hires_cases else []):
            cfg = parse_config(name)
            n = hires_cases if name == HIRES_CONFIG else n_cases
            mx, verified = call_bound_usd(m, cfg, at=at)
            ty, _ = call_bound_usd(m, cfg, at=at, typical=True)
            rows.append({"model": m, "config": name, "analyses": n, "usd_max_per_call": round(mx, 6),
                         "usd_max": round(mx * n, 4), "usd_typical": round(ty * n, 4), "tariff_verified": verified})
            total_max += mx * n
            total_typ += ty * n
    return {"analyses": sum(r["analyses"] for r in rows), "usd_max": round(total_max, 4),
            "usd_typical": round(total_typ, 4), "rows": rows}


# ==================== GASTO ACUMULADO DEL EXPERIMENTO ====================

def _ledger_path(db_path):
    return os.path.join(os.path.dirname(os.path.abspath(db_path)), "vision_eval_gasto.json")


def _lock_experiment(ledger):
    """Un solo proceso de evaluación a la vez: así comprobar el tope y gastar no compiten entre sí."""
    import fcntl
    fh = open(ledger + ".lock", "a")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        raise SystemExit("Ya hay otra evaluación real en marcha: espera a que termine.")
    return fh


def _read_ledger(ledger):
    if not os.path.exists(ledger):
        return {}
    try:
        with open(ledger, encoding="utf-8") as fh:
            return {str(k): float(v) for k, v in json.load(fh).items()}
    except (ValueError, TypeError, AttributeError):
        raise SystemExit(f"{ledger} está dañado: no se puede saber lo ya gastado. Revísalo antes de continuar.")


def experiment_spent(conn, ledger, since_utc=None, until_utc=None):
    """USD de TODAS las evaluaciones (call_type «vision_eval»): coste anotado y reservas pendientes. Con `ledger`
    (fuera de la retención de 60 días de ai_cost_log) se toma, por ejecución, la cifra mayor."""
    window = " AND created_at >= ? AND created_at < ?" if since_utc else ""
    args = (since_utc, until_utc) if since_utc else ()
    by_run = collections.defaultdict(float)
    for rid, usd in conn.execute("SELECT COALESCE(request_id, ''), usd FROM ai_cost_log WHERE call_type = ?" + window,
                                 (CALL_TYPE, *args)):
        by_run[rid.split("-")[0]] += float(usd or 0)
    if ledger is not None:
        for run_short, usd in ledger.items():
            by_run[run_short] = max(by_run[run_short], usd)
    pending = conn.execute("SELECT COALESCE(SUM(usd_reserved), 0) FROM ai_budget_reservations WHERE call_type = ? "
                           "AND status = 'pending'" + window, (CALL_TYPE, *args)).fetchone()
    return sum(by_run.values()) + float(pending[0] or 0)


def _save_ledger(ledger_path, ledger, conn, run_short):
    ledger[run_short] = max(ledger.get(run_short, 0.0), _run_spent(conn, run_short))
    tmp = ledger_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(ledger, fh, indent=1)
    os.replace(tmp, ledger_path)


def cap_reason(conn, ledger, bound, args, snap, run_short):
    """Motivo para no hacer el siguiente intento (None = cabe). `bound` es la cota de ese intento."""
    import ai_accounting as acct
    import core_engine as ce
    need = bound * BOUND_SAFETY
    spent_run = _run_spent(conn, run_short)
    if spent_run + need > args.max_usd:
        return f"presupuesto de la ejecución: {spent_run:.4f} $ + cota {need:.4f} $ > {args.max_usd} $"
    total = experiment_spent(conn, ledger)
    if total + need > EXPERIMENT_CAP_USD:
        return f"tope conjunto del experimento: {total:.4f} $ + cota {need:.4f} $ > {EXPERIMENT_CAP_USD:.2f} $"
    day = acct.local_day_bounds_utc(ce._ai_budget_now().astimezone(ce.ZoneInfo("Europe/Madrid")))[1]
    today_eval = experiment_spent(conn, None, *day)
    if today_eval + need > EVAL_DAILY_CAP_USD:
        return f"tope diario de evaluación: {today_eval:.4f} $ + cota {need:.4f} $ > {EVAL_DAILY_CAP_USD:.2f} $"
    keep_day = max(args.keep_daily_usd, MIN_KEEP_DAILY_USD)
    keep_month = max(args.keep_monthly_usd, MIN_KEEP_MONTHLY_USD)
    if snap["today"] + need > snap["daily_limit"] - keep_day or snap["month"] + need > snap["monthly_limit"] - keep_month:
        return (f"margen para producción: hoy {snap['today']:.4f}/{snap['daily_limit']} $, mes "
                f"{snap['month']:.4f}/{snap['monthly_limit']} $ (se reservan {keep_day} $ diarios y {keep_month} $ mensuales)")
    return None


# ==================== EJECUCIÓN ====================

def load_cases(path):
    cases = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                c = json.loads(line)
                if not c.get("case_id"):
                    raise ValueError("caso sin case_id")
                cases.append(c)
    return sorted(cases, key=lambda c: str(c["case_id"]))


def _file_sha(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def _code_version():
    try:
        return subprocess.run(["git", "-C", _ROOT, "describe", "--tags", "--always", "--dirty"], capture_output=True,
                              text=True, timeout=5).stdout.strip() or "sin git"
    except Exception:
        return "sin git"


def _read_results(path):
    done = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    r = json.loads(line)
                    done[r["key"]] = r
    return done


def _simulated_output(case, model, cfg):
    """Salida simulada determinista (para probar el circuito y las métricas): NUNCA cuenta como resultado real."""
    h = int(hashlib.sha256(f"{case['case_id']}|{model}|{cfg['name']}".encode()).hexdigest(), 16)
    title = str(case.get("title") or "")
    return {"main_product_present": h % 5 != 0, "product": title[:40], "variant": "", "items": [{"name": title[:40], "qty": 1}],
            "authenticity": "no_verificable", "condition": "ok", "confidence": ("alta", "media", "baja")[h % 3],
            "evaluable": h % 7 != 0, "notes": "simulado"}


def _cost_rows(conn, request_id):
    cols = ("outcome, usd, cost_status, tokens_in, tokens_out, tokens_img, tokens_thoughts, latency_ms, model, "
            "model_resolved, http_status, finish_reason")
    rows = conn.execute(f"SELECT {cols} FROM ai_cost_log WHERE request_id = ? ORDER BY id", (request_id,)).fetchall()
    return [dict(zip([c.strip() for c in cols.split(",")], r)) for r in rows]


def _run_spent(conn, run_short):
    row = conn.execute("SELECT COALESCE(SUM(usd), 0) FROM ai_cost_log WHERE request_id LIKE ?",
                       (f"ve{run_short}-%",)).fetchone()
    pend = conn.execute("SELECT COALESCE(SUM(usd_reserved), 0) FROM ai_budget_reservations WHERE status = 'pending' "
                        "AND request_id LIKE ?", (f"ve{run_short}-%",)).fetchone()
    return float(row[0] or 0) + float(pend[0] or 0)


def run(args):
    live = bool(args.live)
    if live:
        if os.environ.get("SNIPER_ISOLATED") == "1":
            raise SystemExit("--live no se ejecuta en el contenedor aislado (sin red ni claves).")
        if not args.max_usd or not 0 < args.max_usd <= EXPERIMENT_CAP_USD:
            raise SystemExit(f"--live exige 0 < --max-usd ≤ {EXPERIMENT_CAP_USD:.2f} (presupuesto de la ejecución).")
    cases = load_cases(args.cases_file)
    base_dir = os.path.dirname(os.path.abspath(args.cases_file))
    models = args.models or (ROUND1_MODELS if args.round == 1 else [])
    if not models:
        raise SystemExit("La ronda 2 exige --models con los finalistas.")
    unknown = [m for m in models if m not in CANDIDATES]
    if unknown and not args.allow_model:
        raise SystemExit(f"Modelos fuera de la lista de candidatos: {unknown} (usa --allow-model si es a propósito)")
    configs = args.configs or (ROUND1_CONFIGS if args.round == 1 else ROUND2_CONFIGS)
    cfgs = [parse_config(c) for c in configs]
    os.makedirs(args.out, exist_ok=True)
    run_path, res_path = os.path.join(args.out, "run.json"), os.path.join(args.out, "results.jsonl")
    if os.path.exists(run_path):
        info = json.load(open(run_path, encoding="utf-8"))
        if info["mode"] != ("live" if live else "simulated"):
            raise SystemExit(f"{args.out} es una ejecución {info['mode']}: usa otro --out")
    else:
        info = {"run_id": f"{_dt.datetime.utcnow():%Y%m%d}-{uuid.uuid4().hex[:6]}", "mode": "live" if live else "simulated",
                "created_utc": _dt.datetime.utcnow().isoformat(timespec="seconds"), "round": args.round,
                "models": {m: CANDIDATES.get(m, {"provider": "openrouter" if "/" in m else "gemini"})["provider"]
                           for m in models},
                "configs": configs, "prompt_version": EVAL_PROMPT_VERSION, "prompt_sha": prompt_sha(),
                "cases_file": os.path.abspath(args.cases_file), "cases_sha256": _file_sha(args.cases_file),
                "n_cases": len(cases), "code_version": _code_version(), "max_usd": args.max_usd,
                "temperature": 0.0, "cache": "off", "fallbacks": "ninguno (strict_models)"}
        with open(run_path, "w", encoding="utf-8") as fh:
            json.dump(info, fh, ensure_ascii=False, indent=1)
    if info["cases_sha256"] != _file_sha(args.cases_file):
        raise SystemExit("El fichero de casos cambió desde el inicio de la ejecución: no es reproducible; usa otro --out")
    run_id = info["run_id"]
    if live and args.approve != run_id:
        raise SystemExit(f"Ejecución real no autorizada: repite con --approve {run_id} (identificador de esta ejecución)")
    run_short = run_id.replace("-", "")

    import core_engine as ce
    conn = ce.get_db() if live else None
    lock, ledger_path, ledger = None, None, {}
    if live:
        ledger_path = _ledger_path(ce.DB_PATH)
        lock = _lock_experiment(ledger_path)
        ledger = _read_ledger(ledger_path)
    done = _read_results(res_path)
    seq = len(done)
    plan = [(c, m, cfg) for c in cases for m in models for cfg in cfgs]
    stop_reason = None
    try:
        for case, model, cfg in plan:
            key = f"{case['case_id']}|{model}|{cfg['name']}"
            prev = done.get(key)
            if prev and not (args.retry_errors and prev["status"] in ("error", "budget")):
                continue
            try:
                images, shas, sizes = build_images(case, cfg, base_dir)
            except Exception as e:
                row = {"key": key, "status": "no_photos", "error": f"{type(e).__name__}: {e}"[:200]}
                images = None
            if images is not None and not images:
                row, images = {"key": key, "status": "no_photos", "error": "el caso no tiene fotos"}, None
            if images is None:
                row.update(run_id=run_id, case_id=case["case_id"], model_requested=model, config=cfg["name"],
                           simulated=not live, ts=_dt.datetime.utcnow().isoformat(timespec="seconds"))
                _append(res_path, row)
                continue
            prompt = build_prompt(dict(case, _n_images=len(images)))
            provider = CANDIDATES.get(model, {}).get("provider") or ("openrouter" if "/" in model else "gemini")
            seq += 1
            rid = f"ve{run_short}-{seq:05d}-{uuid.uuid4().hex[:4]}"  # único aunque se repita un error
            row = {"key": key, "run_id": run_id, "case_id": case["case_id"], "category": case.get("category"),
                   "model_requested": model, "provider_requested": provider, "config": cfg["name"],
                   "image_sha256": shas, "image_sizes": sizes, "prompt_sha": hashlib.sha256(prompt.encode()).hexdigest(),
                   "request_id": rid, "simulated": not live, "ts": _dt.datetime.utcnow().isoformat(timespec="seconds")}
            if not live:
                out = _simulated_output(case, model, cfg)
                row.update(status="ok", output=out, schema_errors=validate_output(out), model_used=model,
                           provider_used=provider, model_resolved=None, usd=0.0, wall_ms=0, attempts=[])
                _append(res_path, row)
                continue
            bound = attempt_bound_usd(model, cfg, prompt, len(images))  # un modelo, un proveedor: un intento
            stop_reason = cap_reason(conn, ledger, bound, args, ce.ai_budget_snapshot(conn), run_short)
            if stop_reason:
                break
            meta, t0, out, status = {}, time.monotonic(), None, "error"
            try:
                out = ce.ai_gateway_call(
                    prompt=prompt, images_b64=images,
                    candidate_models=[model] if provider == "gemini" else [],
                    openrouter_models=[model] if provider == "openrouter" else [],
                    max_tokens=500, temperature=0.0, conn=conn, platform=PLATFORM, radar_id=case.get("radar_id") or "",
                    call_type=CALL_TYPE, timeout=12, deadline_s=30, enforce_budget=True, schema_defaults=None,
                    item_key=f"EVAL:{run_id}:{case['case_id']}", cache_mode="off", strict_models=True,
                    request_id=rid, meta=meta)
            except ce.BudgetExceededError as e:
                status, meta["errors"] = "budget", (meta.get("errors") or []) + [str(e)[:160]]
            attempts = _cost_rows(conn, rid)
            _save_ledger(ledger_path, ledger, conn, run_short)
            outcomes = [a["outcome"] for a in attempts]
            if out is not None:
                status = "ok"
            elif status != "budget":
                status = ("truncated" if "max_tokens" in outcomes else "invalid_json" if "unparsable" in outcomes
                          else "error")
            resolved = meta.get("model_resolved")
            row.update(status=status, output=out, schema_errors=validate_output(out) if out is not None else [],
                       model_used=meta.get("model_used"), provider_used=meta.get("provider_used"), model_resolved=resolved,
                       upstream_provider=meta.get("upstream_provider"),
                       substitution=bool(meta.get("model_used") and meta.get("model_used") != model),
                       errors=meta.get("errors") or [], attempts=attempts,
                       usd=round(sum(float(a["usd"] or 0) for a in attempts), 8),
                       wall_ms=int((time.monotonic() - t0) * 1000))
            _append(res_path, row)
            if status == "budget":
                stop_reason = "tope global de IA (diario o mensual)"
                break
    finally:
        if conn is not None:
            conn.close()
        if lock is not None:
            lock.close()
    final = _read_results(res_path)
    print(f"Ejecución {run_id} ({info['mode']}): {len(final)} de {len(plan)} análisis en {res_path}")
    if stop_reason:
        print(f"PARADA: {stop_reason}. Se reanuda con la misma orden (no repite lo hecho).")
    return info


def _append(path, row):
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


# ==================== MÉTRICAS (solo contra la referencia humana) ====================

def _n(s):
    from text_rules import norm
    return " ".join(re.findall(r"[a-z0-9]+", norm(str(s or ""))))


def _same(a, b, aliases=()):
    na = _n(a)
    return bool(na) and (na == _n(b) or na in {_n(x) for x in aliases})


def _tok_sim(a, b):
    ta, tb = set(_n(a).split()), set(_n(b).split())
    return len(ta & tb) / len(ta | tb) if ta and tb else 0.0


def match_items(pred, truth, thr=0.5):
    """Emparejamiento voraz por similitud de nombre: (pares, inventados, omitidos)."""
    pairs, used = [], set()
    for t in truth:
        best, best_s = None, thr
        for i, p in enumerate(pred):
            if i in used:
                continue
            s = 1.0 if _same(p.get("name"), t.get("name"), t.get("aliases") or ()) else _tok_sim(p.get("name"), t.get("name"))
            if s >= best_s:
                best, best_s = i, s
        if best is not None:
            used.add(best)
            pairs.append((pred[best], t))
    invented = [p for i, p in enumerate(pred) if i not in used]
    omitted = [t for t in truth if not any(t is pt for _pp, pt in pairs)]
    return pairs, invented, omitted


def _pct(vals, q):
    vals = sorted(v for v in vals if v is not None)
    if not vals:
        return None
    k = (len(vals) - 1) * q
    lo, hi = math.floor(k), math.ceil(k)
    return round(vals[lo] + (vals[hi] - vals[lo]) * (k - lo), 1)


def score_rows(rows, cases):
    by_case = {str(c["case_id"]): c for c in cases}
    groups = collections.defaultdict(list)
    for r in rows:
        groups[(r.get("model_requested"), r.get("config"))].append(r)
    out = []
    for (model, cfg), rs in sorted(groups.items(), key=lambda kv: (str(kv[0][0]), str(kv[0][1]))):
        m = collections.Counter()
        qty_err, econ, lat, usd = [], [], [], 0.0
        for r in rs:
            usd += float(r.get("usd") or 0)
            m["analyses"] += 1
            m[f"status_{r.get('status')}"] += 1
            if r.get("substitution"):
                m["substitutions"] += 1
            ok_att = [a.get("latency_ms") for a in (r.get("attempts") or []) if a.get("outcome") == "ok"]
            lat.extend(ok_att or ([r.get("wall_ms")] if r.get("status") == "ok" and not r.get("simulated") else []))
            case = by_case.get(str(r.get("case_id")))
            human = (case or {}).get("human")
            out_ = r.get("output") if r.get("status") == "ok" else None
            if out_ is not None and r.get("schema_errors"):
                m["schema_invalid"] += 1
            if out_ is not None and (out_.get("confidence") == "baja" or out_.get("evaluable") is False):
                m["uncertain"] += 1
            if not human:
                m["no_reference"] += 1
                continue
            if human.get("evaluable") is False:
                m["human_not_evaluable"] += 1
                continue
            m["with_reference"] += 1
            if out_ is None:  # sin respuesta cuenta como fallo de lo que la referencia sí sabe
                m["with_product"] += bool(human.get("product"))
                m["with_variant"] += bool(human.get("product")) and not human.get("variant_unknown")
                continue
            known_product = bool(human.get("product"))
            prod_ok = known_product and _same(out_.get("product"), human.get("product"),
                                              human.get("product_aliases") or ())
            known_variant = known_product and not human.get("variant_unknown")
            var_ok = known_variant and prod_ok and (not human.get("variant") or
                                                    _same(out_.get("variant"), human.get("variant"),
                                                          human.get("variant_aliases") or ()))
            m["with_product"] += known_product
            m["with_variant"] += known_variant
            m["product_ok"] += prod_ok
            m["product_variant_ok"] += var_ok
            pred_items = [i for i in (out_.get("items") or []) if isinstance(i, dict)]
            if human.get("items_unknown"):
                pred_items = []
            pairs, invented, omitted = match_items(pred_items, [] if human.get("items_unknown")
                                                   else human.get("items") or [])
            m["items_pred"] += len(pred_items)
            m["items_true"] += 0 if human.get("items_unknown") else len(human.get("items") or [])
            m["items_matched"] += len(pairs)
            m["items_invented"] += len(invented)
            m["items_omitted"] += len(omitted)
            for p, t in pairs:
                try:
                    qty_err.append(abs(int(p.get("qty") or 1) - int(t.get("qty") or 1)))
                except (TypeError, ValueError):
                    qty_err.append(None)
            if human.get("authenticity") in ("original", "falsa"):
                m["auth_evaluable"] += 1
                m["auth_ok"] += (out_.get("authenticity") == "original") == (human["authenticity"] == "original")
            values = human.get("value_by_variant") or {}
            if human.get("ref_value_eur") is not None and values:
                v = next((float(val) for k, val in values.items() if _same(out_.get("variant") or out_.get("product"), k)),
                         None)
                if v is None:
                    m["econ_not_evaluable"] += 1
                else:
                    econ.append(abs(v - float(human["ref_value_eur"])))
        out.append({
            "model": model, "config": cfg, "simulated": any(r.get("simulated") for r in rs), **dict(m),
            "product_acc": round(m["product_ok"] / m["with_product"], 3) if m["with_product"] else None,
            "product_variant_acc": round(m["product_variant_ok"] / m["with_variant"], 3) if m["with_variant"] else None,
            "items_precision": round(m["items_matched"] / m["items_pred"], 3) if m["items_pred"] else None,
            "items_recall": round(m["items_matched"] / m["items_true"], 3) if m["items_true"] else None,
            "qty_mae": round(sum(q for q in qty_err if q is not None) / len([q for q in qty_err if q is not None]), 3)
            if any(q is not None for q in qty_err) else None,
            "auth_acc": round(m["auth_ok"] / m["auth_evaluable"], 3) if m["auth_evaluable"] else None,
            "econ_mae_eur": round(sum(econ) / len(econ), 2) if econ else None,
            "usd_total": round(usd, 6),
            "usd_per_correct_id": round(usd / m["product_variant_ok"], 6) if m["product_variant_ok"] else None,
            "latency_p50_ms": _pct(lat, .5), "latency_p95_ms": _pct(lat, .95),
            "invalid_json": m["status_invalid_json"], "truncated": m["status_truncated"],
        })
    return out


def score(args):
    info = json.load(open(os.path.join(args.out, "run.json"), encoding="utf-8"))
    rows = list(_read_results(os.path.join(args.out, "results.jsonl")).values())
    cases = load_cases(args.cases_file or info["cases_file"])
    res = score_rows(rows, cases)
    with open(os.path.join(args.out, "score.json"), "w", encoding="utf-8") as fh:
        json.dump({"run": info, "metrics": res}, fh, ensure_ascii=False, indent=1)
    if info["mode"] != "live":
        print("AVISO: ejecución SIMULADA: las cifras solo prueban el circuito, no miden ningún modelo.")
    print(f"Ejecución {info['run_id']} · {len(rows)} análisis · verdad = referencia humana (sin acuerdo entre modelos)")
    for r in res:
        print(f"  {r['model']:26s} {r['config']:14s} ref={r.get('with_reference', 0):3d} prod={r['product_acc']} "
              f"var={r['product_variant_acc']} inv P/R={r['items_precision']}/{r['items_recall']} "
              f"cant={r['qty_mae']} auth={r['auth_acc']} €={r['econ_mae_eur']} $/acierto={r['usd_per_correct_id']} "
              f"p50/p95={r['latency_p50_ms']}/{r['latency_p95_ms']} ms json✗={r['invalid_json']} trunc={r['truncated']} "
              f"dudas={r.get('uncertain', 0)} sin_ref={r.get('no_reference', 0)}")
    return res


# ==================== INVENTARIO (solo lectura, sin descargas) ====================

def _category_guess(title, radar_id):
    t = (title or "").lower()
    if any(w in t for w in ("lote", "pack", "lot ", "lotto", "+", " con ", " avec ", "bundle")):
        return "lote"
    if radar_id in ("pokemon_ds_gba",):
        return "juego"
    if radar_id in ("rtx_gpus", "personal_gpus", "pc_ram", "hdd_server_storage"):
        return "componente"
    return "consola" if radar_id else "ambiguo"


def inventory(args):
    """Fotos disponibles en local y evidencia que habría que descargar (con aprobación). No abre la red."""
    kits = []
    for d in args.kits:
        if os.path.isdir(d):
            for sub in sorted(os.listdir(d)):
                p = os.path.join(d, sub)
                if os.path.isdir(p):
                    photos = [f for f in sorted(os.listdir(p)) if f.lower().endswith(IMAGE_EXTS)]
                    kits.append({"kit": sub, "photos": len(photos)})
    db = args.db or os.getenv("DB_PATH") or "./data/sniper.db"
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=10)
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    fb_sql = ("(SELECT group_concat(f.verdict || ':' || f.reasons, ';') FROM alert_feedback f WHERE f.deal_id = d.deal_id)"
              if "alert_feedback" in tables else "NULL")
    deals = conn.execute("SELECT d.deal_id, d.radar_id, d.title, d.image_urls_json, d.status, d.identified_model, "
                         f"{fb_sql} FROM deals d").fetchall()
    strata = collections.Counter()
    cands = []
    for deal_id, radar_id, title, urls, status, ident, fb in deals:
        try:
            n_urls = len(json.loads(urls or "[]"))
        except ValueError:
            n_urls = 0
        cat = _category_guess(title, radar_id)
        strata[(cat, "con_feedback" if fb else "sin_feedback", "fotos_remotas" if n_urls else "sin_fotos")] += 1
        if n_urls and (fb or status in ("bought", "sold")):
            from text_rules import anonymize_listing_text
            cands.append({"case_id": deal_id, "radar_id": radar_id, "category": cat,
                          "title": anonymize_listing_text(title or ""), "photos": [], "remote_photos": min(n_urls, 3),
                          "source": "alerta calificada" if fb else f"compra ({status})", "feedback": fb,
                          "pipeline_identification": ident, "human": None})
    vv = conn.execute("SELECT stage, COUNT(*), COUNT(DISTINCT item_key) FROM vision_verdicts GROUP BY 1").fetchall() \
        if "vision_verdicts" in tables else []
    conn.close()
    report = {"kits_locales": kits, "fotos_locales": sum(k["photos"] for k in kits),
              "alertas": len(deals), "alertas_con_fotos_remotas": sum(1 for d in deals if (d[3] or "[]") not in ("", "[]")),
              "estratos": {" · ".join(k): v for k, v in sorted(strata.items())},
              "candidatas_con_referencia_parcial": len(cands),
              "vision_verdicts_sin_fotos": {s: {"filas": n, "anuncios": u} for s, n, u in vv},
              "nota": "Ninguna foto se ha descargado. vision_verdicts no guarda fotos ni URL; deals guarda URL de las "
                      "alertas (máx. 3 por caso se descargarían con aprobación). Las candidatas no tienen todavía "
                      "referencia humana (human=null): la etiqueta la pone el propietario."}
    print(json.dumps(report, ensure_ascii=False, indent=1))
    if args.emit_candidates:
        with open(args.emit_candidates, "w", encoding="utf-8") as fh:
            for c in cands:
                fh.write(json.dumps(c, ensure_ascii=False) + "\n")
        print(f"{len(cands)} candidatas en {args.emit_candidates} (sin URL ni vendedor; human=null)")
    return report


def candidates(_args):
    import ai_accounting as acct
    print(f"Candidatos (verificados el 11/12/2026) · prompt {EVAL_PROMPT_VERSION}")
    for m, c in CANDIDATES.items():
        t = acct.lookup_tariff(c["provider"], m)
        rate = f"{t.input_usd_mtok}/{t.output_usd_mtok} $/M" if t else "SIN TARIFA (cota máxima)"
        print(f"  {m:24s} {c['provider']:10s} imagen={c['image']} json={c['json']:38s} {rate} · {c['note']}")


def plan_cmd(args):
    models = args.models or ROUND1_MODELS
    configs = args.configs or (ROUND1_CONFIGS if args.round == 1 else ROUND2_CONFIGS)
    if args.cases_file:
        cases = load_cases(args.cases_file)
        p = plan_sample(cases, models, configs, at=args.at)
        print(f"Ronda {args.round} con la muestra real ({len(cases)} casos, "
              f"{sum(len(c.get('photos') or []) for c in cases)} fotos) = {p['analyses']} análisis · coste MÁXIMO "
              f"{p['usd_max']} $ (típico {p['usd_typical']} $) · tope conjunto autorizado {EXPERIMENT_CAP_USD:.2f} $")
        for r in p["rows"]:
            print(f"  {r['model']:24s} {r['config']:14s} {r['analyses']:4d} análisis · ≤{r['usd_max']:.4f} $ "
                  f"(típico {r['usd_typical']:.4f} $)")
        return p
    p = plan_round(models, configs, args.cases, hires_cases=args.hires_cases if args.round == 2 else 0, at=args.at)
    print(f"Ronda {args.round}: {args.cases} casos × {len(models)} modelos × {len(configs)} configuraciones"
          + (f" + {args.hires_cases} casos a 1024 px" if args.round == 2 and args.hires_cases else "")
          + f" = {p['analyses']} análisis · coste MÁXIMO {p['usd_max']} $ (típico {p['usd_typical']} $)")
    for r in p["rows"]:
        print(f"  {r['model']:24s} {r['config']:14s} {r['analyses']:4d} × ≤{r['usd_max_per_call']:.6f} $ = "
              f"≤{r['usd_max']:.4f} $ (típico {r['usd_typical']:.4f} $){'' if r['tariff_verified'] else ' · SIN TARIFA'}")
    return p


def main(argv=None):
    ap = argparse.ArgumentParser(prog="vision_eval.py", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("inventory")
    i.add_argument("--db")
    i.add_argument("--kits", nargs="*", default=["kits"])
    i.add_argument("--emit-candidates")
    sub.add_parser("candidates")
    p = sub.add_parser("plan")
    p.add_argument("--round", type=int, choices=(1, 2), default=1)
    p.add_argument("--cases", type=int, default=50)
    p.add_argument("--cases-file", default=None, help="calcula con las fotos y textos de la muestra real")
    p.add_argument("--models", nargs="*")
    p.add_argument("--configs", nargs="*")
    p.add_argument("--hires-cases", type=int, default=10)
    p.add_argument("--at", default=None, help="fecha UTC de las tarifas (p. ej. 2027-01-02)")
    r = sub.add_parser("run")
    r.add_argument("--cases-file", required=True)
    r.add_argument("--out", required=True, help="directorio de la ejecución, fuera de Git")
    r.add_argument("--round", type=int, choices=(1, 2), default=1)
    r.add_argument("--models", nargs="*")
    r.add_argument("--configs", nargs="*")
    r.add_argument("--allow-model", action="store_true")
    r.add_argument("--live", action="store_true", help="llamadas reales (exige --approve y --max-usd)")
    r.add_argument("--approve", default=None, help="identificador de la ejecución autorizada")
    r.add_argument("--max-usd", type=float, default=0.0)
    r.add_argument("--keep-daily-usd", type=float, default=0.12, help="margen diario que se deja a producción")
    r.add_argument("--keep-monthly-usd", type=float, default=1.0, help="margen mensual que se deja a producción")
    r.add_argument("--retry-errors", action="store_true")
    s = sub.add_parser("score")
    s.add_argument("--out", required=True)
    s.add_argument("--cases-file", default=None)
    args = ap.parse_args(argv)
    return {"inventory": inventory, "candidates": candidates, "plan": plan_cmd, "run": run, "score": score}[args.cmd](args)


if __name__ == "__main__":
    main()
