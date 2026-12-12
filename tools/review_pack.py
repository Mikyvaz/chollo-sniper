#!/usr/bin/env python3
"""5B.1: prepara la muestra de revisión humana y el ZIP del visor. Herramienta temporal (no es la web de Sniper).

    python3 -I tools/review_pack.py vision --selection SEL.json --db RUTA --kits DIR --pause-dir DIR --out DIR
    python3 -I tools/review_pack.py text   --sample review_sample.jsonl [--preanalysis F] --out DIR
    python3 -I tools/review_pack.py zip    --out DIR

- Todo lo que escribe va a --out, fuera de Git, con permisos 0700/0600. La BD se abre en solo lectura.
- Fotos: como máximo MAX_DOWNLOADS descargas y MAX_CASES anuncios en total (registro en `descargas.jsonl`, así que
  repetir la orden no vuelve a pedir nada ni supera el cupo). Solo los CDN de imágenes de ALLOWED_HOSTS, en serie,
  con el User-Agent del proyecto, sin proxies ni suplantación; respeta la pausa compartida de la plataforma y para
  una plataforma al primer 401/403/429. Se recodifican a JPEG sin metadatos.
- El paquete no lleva URL, identificadores de anuncio, vendedor, ciudad ni ninguna respuesta de modelos en la parte
  visual. La relación caso → alerta queda en `privado_mapa.json`, que NO entra en el ZIP.
"""
import argparse
import hashlib
import io
import json
import os
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(_ROOT, "app") if os.path.isdir(os.path.join(_ROOT, "app")) else _ROOT)

from text_rules import anonymize_listing_text  # noqa: E402

MAX_DOWNLOADS = 150
MAX_CASES = 50
PHOTOS_PER_CASE = 3
MAX_SIDE = 1280
MAX_BYTES = 8 * 1024 * 1024
USER_AGENT = "wallapop-sniper/1.0"
ALLOWED_HOSTS = re.compile(r"^(images\d*\.vinted\.net|cdn\.wallapop\.com)$")
# Cuotas de la muestra (encargo 5B.1)
QUOTAS = {"consola": 10, "variante": 8, "lote": 15, "juego": 7, "accesorio": 5, "ambiguo": 5}
# Categoría de tools/vision_eval.py para cada estrato
CATEGORY = {"consola": "consola", "variante": "consola", "lote": "lote", "juego": "juego", "accesorio": "accesorio",
            "ambiguo": "ambiguo"}


def _private_dir(path):
    os.makedirs(path, mode=0o700, exist_ok=True)
    os.chmod(path, 0o700)


def _write(path, text):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)


def _jsonl(rows):
    return "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)


def _read_jsonl(path):
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def fetch_image(url, timeout=12):
    """(bytes, "") o (None, motivo). Un único GET, sin redirecciones ni reintentos."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or not ALLOWED_HOSTS.match(parts.netloc or ""):
        return None, "host_no_permitido"
    opener = urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({}))
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "image/*"})
    try:
        with opener.open(req, timeout=timeout) as resp:
            if not str(resp.headers.get("Content-Type", "")).startswith("image/"):
                return None, "no_es_imagen"
            data = resp.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as e:
        return None, f"http_{e.code}"
    except Exception as e:
        return None, type(e).__name__
    return (data, "") if len(data) <= MAX_BYTES else (None, "demasiado_grande")


def clean_jpeg(data):
    """JPEG sin metadatos (EXIF, GPS, perfil), lado máximo MAX_SIDE."""
    from PIL import Image, ImageOps
    with Image.open(io.BytesIO(data)) as im:
        im = ImageOps.exif_transpose(im).convert("RGB")
        im.thumbnail((MAX_SIDE, MAX_SIDE))
        clean = Image.new("RGB", im.size)
        clean.paste(im)
        out = io.BytesIO()
        clean.save(out, format="JPEG", quality=92)
    return out.getvalue()


def paused_platforms(pause_dir):
    out = set()
    for plat in ("vinted", "wallapop"):
        try:
            if os.stat(os.path.join(pause_dir, f"http-pause-{plat}")).st_mtime > time.time():
                out.add(plat.upper())
        except FileNotFoundError:
            pass
    return out


def fix_mojibake(text):
    """«Ã©» → «é»: descripciones guardadas como UTF-8 leído como latin-1. Solo si la vuelta es exacta."""
    text = text or ""
    if "Ã" not in text:
        return text
    try:
        return text.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return text


def radar_kinds(config_path):
    from listing_classifier import radar_kind
    with open(config_path, encoding="utf-8") as fh:
        return {t["id"]: radar_kind(t) for t in json.load(fh)["targets"]}


def _case_order(key):
    return hashlib.sha256(f"5b1|{key}".encode()).hexdigest()


def load_listings(selection, db, kits_dir):
    """Anuncios elegidos (kits locales y alertas), ya con su estrato, ordenados sin agrupar por estrato."""
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=30)
    conn.row_factory = sqlite3.Row
    cols = "deal_id, platform, item_id, radar_id, title, description, price, image_urls_json, created_at, status"
    out = []
    for entry in selection.get("kits", []):
        with open(os.path.join(kits_dir, entry["kit"], "meta.json"), encoding="utf-8") as fh:
            meta = json.load(fh)
        row = conn.execute(f"SELECT {cols} FROM deals WHERE platform = ? AND item_id = ?",
                           (meta["platform"], str(meta["item_id"]))).fetchone()
        folder = os.path.join(kits_dir, entry["kit"])
        local = sorted(os.path.join(folder, f) for f in os.listdir(folder) if f.lower().endswith(".jpg"))
        out.append({"key": f"kit:{entry['kit']}", "stratum": entry["stratum"], "origin": "kit_local",
                    "platform": meta["platform"],
                    "radar_id": row["radar_id"] if row else entry.get("radar_id", ""),
                    "title": row["title"] if row else meta.get("title"),
                    "description": row["description"] if row else "", "price": row["price"] if row else None,
                    "local": local[:PHOTOS_PER_CASE], "urls": []})
    for entry in selection.get("cases", []):
        rows = conn.execute(f"SELECT {cols} FROM deals WHERE deal_id = ?", (entry["deal_id"],)).fetchall()
        if not rows:
            rows = conn.execute(f"SELECT {cols} FROM deals WHERE deal_id LIKE ?",
                                ("%" + entry["deal_id"],)).fetchall()
        if len(rows) != 1:
            raise SystemExit(f"selección ambigua o inexistente: {entry['deal_id']} ({len(rows)} filas)")
        r = rows[0]
        urls = [u for u in json.loads(r["image_urls_json"] or "[]") if u]
        out.append({"key": r["deal_id"], "stratum": entry["stratum"], "origin": "alerta_historica",
                    "platform": r["platform"], "radar_id": r["radar_id"], "title": r["title"],
                    "description": r["description"], "price": r["price"], "local": [],
                    "urls": urls[:PHOTOS_PER_CASE]})
    conn.close()
    captured = {}
    for path in selection.get("capture_files", []):
        for r in _read_jsonl(path):
            captured[f"{r['platform']}:{r['item_id']}"] = r
    for entry in selection.get("captured", []):  # rechazados anotados por los escáneres (eval_capture)
        r = captured.get(entry["ref"])
        if not r:
            raise SystemExit(f"no está en la muestra capturada: {entry['ref']}")
        out.append({"key": f"cap:{entry['ref']}", "stratum": entry["stratum"], "origin": "rechazado_capturado",
                    "platform": r["platform"], "radar_id": r["radar_id"], "title": r["title"],
                    "description": r["description"], "price": r["price"], "local": [],
                    "urls": [u for u in r["image_urls"] if u][:PHOTOS_PER_CASE]})
    keys = [c["key"] for c in out]
    if len(set(keys)) != len(keys):
        raise SystemExit("selección con anuncios repetidos")
    return sorted(out, key=lambda c: _case_order(c["key"]))


def build_vision(args, fetch=fetch_image, pause_s=1.5):
    with open(args.selection, encoding="utf-8") as fh:
        selection = json.load(fh)
    listings = load_listings(selection, args.db, args.kits)
    drop = selection.get("drop", {})  # clave del anuncio → {"posición": motivo} tras revisar las fotos a ojo
    _private_dir(args.out)
    photo_dir = os.path.join(args.out, "fotos")
    _private_dir(photo_dir)
    log_path = os.path.join(args.out, "descargas.jsonl")
    log = {r["ref"]: r for r in _read_jsonl(log_path)}
    paused, blocked = paused_platforms(args.pause_dir), set()
    kinds = radar_kinds(args.config)

    def refs(item):
        return [hashlib.sha256(f"{item['key']}|{i}|{s}".encode()).hexdigest()[:16]
                for i, s in enumerate(item["local"] or item["urls"], 1)]

    # El tope cuenta los anuncios que pueden aportar fotos (los ya comprobados como perdidos o excluidos, no)
    def dead(item):
        return bool(refs(item)) and all(str(i) in drop.get(item["key"], {}) or (r in log and not log[r]["ok"])
                                        for i, r in enumerate(refs(item), 1))

    alive = [x for x in listings if not dead(x)]
    if len(alive) > MAX_CASES:
        raise SystemExit(f"{len(alive)} anuncios: el máximo autorizado es {MAX_CASES}")
    cases, mapping, lost = [], {}, []
    for item in listings:
        cid = "V-" + _case_order(item["key"])[:6]  # estable aunque se añadan o quiten anuncios
        mapping[cid] = {"key": item["key"], "stratum": item["stratum"], "origin": item["origin"]}
        photos, sources = [], item["local"] or item["urls"]
        if not sources:
            lost.append({"case_id": cid, "foto": None, "motivo": "sin_url_de_fotos"})
        for i, (src, ref) in enumerate(zip(sources, refs(item)), 1):
            rel = f"fotos/{cid}_{i}.jpg"
            path = os.path.join(args.out, rel)
            excluded = drop.get(item["key"], {}).get(str(i))
            if excluded:
                lost.append({"case_id": cid, "foto": i, "motivo": f"excluida: {excluded}"})
                if os.path.exists(path):
                    os.remove(path)
                continue
            if not os.path.exists(path):
                if item["local"]:
                    with open(src, "rb") as fh:
                        data, why = fh.read(), ""
                elif ref in log and not log[ref]["ok"]:
                    data, why = None, log[ref]["motivo"]
                elif item["platform"] in paused or item["platform"] in blocked:
                    data, why = None, "plataforma_en_pausa"
                elif len(log) >= MAX_DOWNLOADS:
                    data, why = None, "cupo_de_descargas"
                else:
                    data, why = fetch(src)
                    log[ref] = {"ref": ref, "case_id": cid, "ok": data is not None, "motivo": why}
                    with open(log_path, "a", encoding="utf-8") as fh:
                        fh.write(json.dumps(log[ref], ensure_ascii=False) + "\n")
                    if why in ("http_401", "http_403", "http_429"):
                        blocked.add(item["platform"])
                    time.sleep(pause_s)
                if data is not None:
                    try:
                        data = clean_jpeg(data)
                    except Exception as e:
                        data, why = None, f"imagen_ilegible:{type(e).__name__}"
                if data is None:
                    lost.append({"case_id": cid, "foto": i, "motivo": why})
                    continue
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "wb") as fh:
                    fh.write(data)
            photos.append(rel)
        cases.append({
            "case_id": cid, "stratum": item["stratum"], "category": CATEGORY[item["stratum"]],
            "platform": item["platform"], "radar_id": item["radar_id"],
            "radar_kind": kinds.get(item["radar_id"], "other"),  # sin esto el prompt llevaría la categoría (pista)
            "origin": item["origin"],
            "title": anonymize_listing_text(fix_mojibake(item["title"])),
            "description": anonymize_listing_text(fix_mojibake(item["description"]), max_len=800),
            "price": item["price"], "photos": photos, "human": None,
        })
    for c in [c for c in cases if not c["photos"]]:
        lost.append({"case_id": c["case_id"], "foto": None, "motivo": "caso_sin_ninguna_foto"})
    cases = [c for c in cases if c["photos"]]
    _write(os.path.join(args.out, "casos_vision.jsonl"), _jsonl(cases))
    _write(os.path.join(args.out, "evidencia_no_recuperada.jsonl"), _jsonl(lost))
    _write(os.path.join(args.out, "privado_mapa.json"), json.dumps(mapping, ensure_ascii=False, indent=1))
    inv = inventory_of(cases, lost, len(log), sum(1 for r in log.values() if r["ok"]))
    _write(os.path.join(args.out, "inventario.json"), json.dumps(inv, ensure_ascii=False, indent=1))
    print(json.dumps(inv, ensure_ascii=False, indent=1))
    return inv


def inventory_of(cases, lost, requests_made, downloaded):
    def count(key, rows):
        out = {}
        for c in rows:
            out[c[key]] = out.get(c[key], 0) + 1
        return dict(sorted(out.items()))
    by = count("stratum", cases)
    return {
        "casos": len(cases), "fotos": sum(len(c["photos"]) for c in cases),
        "fotos_locales": sum(len(c["photos"]) for c in cases if c["origin"] == "kit_local"),
        "peticiones_de_descarga": requests_made, "descargas_correctas": downloaded,
        "cobertura": {k: {"objetivo": v, "preparados": by.get(k, 0)} for k, v in QUOTAS.items()},
        "por_origen": count("origin", cases), "por_plataforma": count("platform", cases),
        "por_radar": count("radar_id", cases),
        "fotos_por_caso": {str(n): sum(1 for c in cases if len(c["photos"]) == n) for n in (1, 2, 3)},
        "no_recuperada_o_excluida": len(lost),
    }


# ==================== REVISIÓN TEXTUAL ====================

_PRIORITY = ("posible_perdida", "rechazo_vs_p1_pasa", "lote", "rechazo_psp_switch")


def text_priority(row):
    s = row.get("stratum")
    if s in _PRIORITY:
        return _PRIORITY.index(s)
    clf = row.get("classifier") or {}
    if clf.get("action") == "reject" and str(row.get("radar_id", "")).startswith(("psp", "switch")):
        return _PRIORITY.index("rechazo_psp_switch")
    return len(_PRIORITY)


def build_text(args):
    """Casos textuales: la fila original intacta (incluido human_label), más case_id, prioridad y, si se aporta el
    preanálisis, sus campos en `assistant_review` (observaciones, nunca etiquetas)."""
    rows = _read_jsonl(args.sample)
    extra = {}
    if args.preanalysis:
        for r in _read_jsonl(args.preanalysis):
            extra[(r.get("ts"), r.get("radar_id"), r.get("title_anon"))] = r.get("assistant_review")
    out = []
    for n, r in enumerate(rows, 1):
        row = dict(r, case_id=f"T{n:03d}", priority=text_priority(r))
        review = extra.get((r.get("ts"), r.get("radar_id"), r.get("title_anon")))
        if review is not None:
            row["assistant_review"] = review
        out.append(row)
    out.sort(key=lambda r: (r["priority"], r["case_id"]))
    _private_dir(args.out)
    _write(os.path.join(args.out, "casos_texto.jsonl"), _jsonl(out))
    print(f"{len(out)} casos de texto · con preanálisis: {sum(1 for r in out if 'assistant_review' in r)}")
    return out


# ==================== ZIP ====================

def build_zip(args):
    text = _read_jsonl(os.path.join(args.out, "casos_texto.jsonl"))
    vision = _read_jsonl(os.path.join(args.out, "casos_vision.jsonl"))
    payload = json.dumps({"texto": text, "vision": vision}, ensure_ascii=False)
    data_js = "window.DATOS = " + payload.replace("<", "\\u003c") + ";\n"
    pack = hashlib.sha256(data_js.encode()).hexdigest()[:10]
    dest = os.path.join(args.out, f"sniper_revision_5b1_{pack}.zip")
    photos = sorted({p for c in vision for p in c["photos"]})
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
        base = "sniper_revision_5b1/"
        z.write(os.path.join(_ROOT, "tools", "review_viewer.html"), base + "visor.html")
        z.writestr(base + "datos.js", data_js)
        for name in ("casos_texto.jsonl", "casos_vision.jsonl", "evidencia_no_recuperada.jsonl", "inventario.json"):
            path = os.path.join(args.out, name)
            if os.path.exists(path):
                z.write(path, base + name)
        for rel in photos:
            z.write(os.path.join(args.out, rel), base + rel)
    os.chmod(dest, 0o600)
    print(f"{dest} · {len(text)} casos de texto, {len(vision)} visuales, {len(photos)} fotos")
    return dest


def main(argv=None):
    ap = argparse.ArgumentParser(prog="review_pack.py", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("vision")
    v.add_argument("--selection", required=True)
    v.add_argument("--db", required=True)
    v.add_argument("--kits", required=True)
    v.add_argument("--pause-dir", required=True, help="carpeta de los ficheros http-pause-<plataforma>")
    v.add_argument("--config", default=os.path.join(_ROOT, "config.json"))
    v.add_argument("--out", required=True)
    t = sub.add_parser("text")
    t.add_argument("--sample", required=True)
    t.add_argument("--preanalysis")
    t.add_argument("--out", required=True)
    z = sub.add_parser("zip")
    z.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    return {"vision": build_vision, "text": build_text, "zip": build_zip}[args.cmd](args)


if __name__ == "__main__":
    main()
