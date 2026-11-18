#!/usr/bin/env python3
"""Diferencias entre la configuración del repositorio y la que usa producción (S0.1 de la auditoría del 18/11).

Producción lee data/config.json: es estado, sin versionar, y el bot lo edita con /radares (cada guardado deja una
versión en data/config_history/). El config.json del repositorio es la versión revisada. Este script compara las
dos y las sincroniza solo cuando se le pide:

    python3 -I tools/config_diff.py            # resumen por radar y por clave; sale 1 si hay diferencias
    python3 -I tools/config_diff.py --full     # además, diff unificado (claves ordenadas)
    python3 -I tools/config_diff.py --apply    # repositorio -> producción (config.json debe estar en un commit)
    python3 -I tools/config_diff.py --pull     # producción -> repositorio, para revisarlo y hacer commit

Por defecto, --repo es el config.json del repositorio que contiene este script (desarrollo si se lanza desde allí)
y --live es /opt/wallapop-sniper/data/config.json. Los escáneres recargan en caliente lo que se aplica.
Códigos de salida: 0 iguales o hecho, 1 hay diferencias, 2 error.
"""
import argparse
import difflib
import hashlib
import json
import os
import subprocess
import sys
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_REPO = os.path.join(ROOT, "config.json")
DEFAULT_LIVE = "/opt/wallapop-sniper/data/config.json"
MAX_VALUE_CHARS = 80


class ConfigDiffError(Exception):
    pass


def read_text(path):
    if not os.path.isfile(path):
        raise ConfigDiffError(f"no existe {path}")
    with open(path, encoding="utf-8") as f:
        return f.read()


def parse(text, path):
    try:
        cfg = json.loads(text)
    except json.JSONDecodeError as e:
        raise ConfigDiffError(f"{path} no es JSON válido: {e}") from None
    if not isinstance(cfg, dict):
        raise ConfigDiffError(f"{path} no es un objeto JSON")
    return cfg


def radar_key(cfg):
    return "targets" if "targets" in cfg else "searches"


def validate(cfg):
    """Comprobaciones mínimas antes de aplicar (el esquema completo es S3.3)."""
    errors = []
    radars = cfg.get(radar_key(cfg))
    if not isinstance(radars, list) or not radars:
        return ["no hay radares (targets) o la lista está vacía"]
    seen = set()
    for i, t in enumerate(radars):
        rid = t.get("id") if isinstance(t, dict) else None
        if not rid:
            errors.append(f"el radar n.º {i + 1} no tiene id")
        elif rid in seen:
            errors.append(f"id de radar repetido: {rid}")
        seen.add(rid)
    return errors


def _fmt(value):
    s = json.dumps(value, ensure_ascii=False, sort_keys=True)
    return s if len(s) <= MAX_VALUE_CHARS else s[:MAX_VALUE_CHARS - 1] + "…"


def _flatten(obj, prefix=""):
    """Dicts anidados a rutas con puntos y listas de objetos a ruta[i]; una lista de valores simples es un valor."""
    out = {}
    items = obj.items() if isinstance(obj, dict) else ((f"[{i}]", v) for i, v in enumerate(obj))
    for k, v in items:
        path = f"{prefix}{k}" if isinstance(obj, list) or not prefix else f"{prefix}.{k}"
        if isinstance(v, dict) and v:
            out.update(_flatten(v, path))
        elif isinstance(v, list) and v and all(isinstance(x, dict) for x in v):
            out.update(_flatten(v, path))
        else:
            out[path] = v
    return out


def _is_scalar_list(v):
    return isinstance(v, list) and all(not isinstance(x, (dict, list)) for x in v)


def _describe_change(key, old, new, sep=" "):
    if _is_scalar_list(old) and _is_scalar_list(new):
        added = [x for x in new if x not in old]
        removed = [x for x in old if x not in new]
        if added or removed:
            parts = []
            if added:
                parts.append(f"añadidas en prod={_fmt(added)}")
            if removed:
                parts.append(f"quitadas en prod={_fmt(removed)}")
            return f"{key}{sep}" + " ".join(parts)
        return f"{key}{sep}mismo contenido en otro orden"
    return f"{key}{sep}repo={_fmt(old)} prod={_fmt(new)}"


def _compare(a, b, sep=" "):
    """Líneas de diferencia entre dos dicts planos. Devuelve (cambiadas, solo_repo, solo_prod)."""
    changed = [_describe_change(k, a[k], b[k], sep) for k in sorted(a.keys() & b.keys()) if a[k] != b[k]]
    only_repo = sorted(a.keys() - b.keys())
    only_prod = sorted(b.keys() - a.keys())
    return changed, only_repo, only_prod


def _radars_by_id(cfg):
    out = {}
    for i, t in enumerate(cfg.get(radar_key(cfg)) or []):
        if isinstance(t, dict):
            out[str(t.get("id") or t.get("name") or f"#{i + 1}")] = t
    return out


def summarize(repo_cfg, live_cfg):
    lines = []
    repo_rest = {k: v for k, v in repo_cfg.items() if k not in ("targets", "searches")}
    live_rest = {k: v for k, v in live_cfg.items() if k not in ("targets", "searches")}
    changed, only_repo, only_prod = _compare(_flatten(repo_rest), _flatten(live_rest), sep=": ")
    lines += [f"~ {c}" for c in changed]
    lines += [f"- {k} (solo en el repositorio)" for k in only_repo]
    lines += [f"+ {k} (solo en producción)" for k in only_prod]

    ra, rb = _radars_by_id(repo_cfg), _radars_by_id(live_cfg)
    for rid in sorted(ra.keys() & rb.keys()):
        changed, only_repo, only_prod = _compare(_flatten(ra[rid]), _flatten(rb[rid]))
        parts = changed + [f"{k} solo en el repositorio" for k in only_repo] + [f"{k} solo en producción" for k in only_prod]
        if parts:
            lines.append(f"~ radar {rid}: " + "; ".join(parts))
    lines += [f"- radar {rid} (solo en el repositorio)" for rid in sorted(ra.keys() - rb.keys())]
    lines += [f"+ radar {rid} (solo en producción)" for rid in sorted(rb.keys() - ra.keys())]
    return lines


def unified(repo_cfg, live_cfg):
    a = json.dumps(repo_cfg, ensure_ascii=False, sort_keys=True, indent=2).splitlines(keepends=True)
    b = json.dumps(live_cfg, ensure_ascii=False, sort_keys=True, indent=2).splitlines(keepends=True)
    return "".join(difflib.unified_diff(a, b, fromfile="repositorio", tofile="producción"))


def write_atomic(path, text):
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def archive(text, history_dir, reason):
    """Misma convención que core_engine._archive_config_version: config_<UTC>_<sha256[:12]>_<motivo>.json."""
    os.makedirs(history_dir, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]
    path = os.path.join(history_dir, f"config_{stamp}_{digest}_{reason}.json")
    write_atomic(path, text)
    return path


def committed_revision(path):
    """SHA corto de HEAD si config.json no tiene cambios sin commit. Lanza ConfigDiffError si no se puede asegurar."""
    folder, name = os.path.dirname(os.path.abspath(path)), os.path.basename(path)
    try:
        dirty = subprocess.run(["git", "-C", folder, "status", "--porcelain", "--", name],
                               capture_output=True, text=True, timeout=15)
        head = subprocess.run(["git", "-C", folder, "rev-parse", "--short", "HEAD"],
                              capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError) as e:
        raise ConfigDiffError(f"no se puede comprobar en git que {path} esté en un commit ({e}); usa --force si es intencionado") from None
    if dirty.returncode != 0 or head.returncode != 0:
        raise ConfigDiffError(f"{path} no está en un repositorio git; usa --force si es intencionado")
    if dirty.stdout.strip():
        raise ConfigDiffError(f"{path} tiene cambios sin commit; haz commit primero o usa --force")
    return head.stdout.strip()


def main(argv=None):
    p = argparse.ArgumentParser(description="Compara y sincroniza la configuración del repositorio con la de producción.")
    p.add_argument("--repo", default=DEFAULT_REPO, help=f"config.json del repositorio (por defecto {DEFAULT_REPO})")
    p.add_argument("--live", default=DEFAULT_LIVE, help=f"configuración en vivo de producción (por defecto {DEFAULT_LIVE})")
    p.add_argument("--history", help="carpeta de versiones (por defecto, config_history junto a --live)")
    p.add_argument("--full", action="store_true", help="muestra también el diff unificado")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="copia el repositorio a producción, guardando antes la versión en vivo")
    mode.add_argument("--pull", action="store_true", help="copia producción al repositorio para revisarla y hacer commit")
    p.add_argument("--force", action="store_true", help="con --apply, aplica aunque no se pueda asegurar que config.json está en un commit")
    args = p.parse_args(argv)
    history = args.history or os.path.join(os.path.dirname(os.path.abspath(args.live)), "config_history")

    try:
        print(f"Configuración: repo={args.repo} · prod={args.live}")
        if args.pull:
            live_text = read_text(args.live)
            live_cfg = parse(live_text, args.live)
            repo_cfg = parse(read_text(args.repo), args.repo) if os.path.isfile(args.repo) else {}
            if repo_cfg == live_cfg:
                print("sin diferencias: nada que traer")
                return 0
            for line in summarize(repo_cfg, live_cfg):
                print(line)
            write_atomic(args.repo, live_text)
            print(f"Copiado a {args.repo}. Revisa con git diff y haz commit.")
            return 0

        repo_text = read_text(args.repo)
        repo_cfg = parse(repo_text, args.repo)
        if args.apply:
            errors = validate(repo_cfg)
            if errors:
                raise ConfigDiffError("no se aplica: " + "; ".join(errors))
            rev = "sin comprobar (--force)" if args.force else committed_revision(args.repo)
            live_exists = os.path.isfile(args.live)
            live_text = read_text(args.live) if live_exists else ""
            live_cfg = parse(live_text, args.live) if live_exists else {}
            if live_exists and repo_cfg == live_cfg:
                print("sin diferencias: nada que aplicar")
                return 0
            for line in summarize(repo_cfg, live_cfg):
                print(line)
            if live_exists:
                print(f"Versión en vivo guardada en {archive(live_text, history, 'pre-apply')}")
            write_atomic(args.live, repo_text)
            archive(repo_text, history, "apply")
            with open(os.path.join(history, "changes.log"), "a", encoding="utf-8") as f:
                f.write(f"{datetime.now().astimezone().isoformat(timespec='seconds')} apply repo={args.repo}@{rev} "
                        f"sha256={hashlib.sha256(repo_text.encode('utf-8')).hexdigest()[:12]}\n")
            print("Aplicado en producción: los escáneres lo recargan en caliente.")
            return 0

        live_cfg = parse(read_text(args.live), args.live)
        if repo_cfg == live_cfg:
            print("sin diferencias")
            return 0
        for line in summarize(repo_cfg, live_cfg):
            print(line)
        if args.full:
            print(unified(repo_cfg, live_cfg), end="")
        return 1
    except (ConfigDiffError, OSError) as e:
        print(f"[CONFIG DIFF ERROR] {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
