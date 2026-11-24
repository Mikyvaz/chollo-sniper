#!/usr/bin/env python3
"""Copia de seguridad de data/sniper.db (S0.3 de la auditoría del 18/11).

Uso, en el host y sin Docker (solo biblioteca estándar):
    python3 -I tools/backup_db.py                                # copia diaria (cron a las 04:00)
    python3 -I tools/backup_db.py --label pre-v2026.11.18-2      # copia previa a un despliegue
    python3 -I tools/backup_db.py --verify data/backups/daily/sniper_20261118.db.gz
    python3 -I tools/backup_db.py --verify <copia.db.gz> --restore-to /tmp/restaurada.db

Qué hace:
  1. Copia con la API de backup de SQLite, que incluye lo que sigue en el WAL, y deja la copia en un solo
     archivo (journal_mode=DELETE).
  2. Exige PRAGMA integrity_check = ok. Una copia que falla nunca sustituye a una buena.
  3. Comprime, rota y deja constancia:
     - 7 copias diarias, 4 semanales (la primera de cada semana ISO) y 5 con etiqueta;
     - copia también el config.json en vivo si se indica;
     - escribe last_backup.json y una línea en backup.log.
"""
import argparse
import contextlib
import fcntl
import gzip
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import time
import zlib
from datetime import date, datetime
from urllib.parse import quote

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_DB = os.path.join(ROOT, "data", "sniper.db")
DEFAULT_DEST = os.path.join(ROOT, "data", "backups")
COUNT_TABLES = ("deals", "alert_outcomes", "alert_feedback", "price_history", "market_seen_items", "ai_cost_log")
KEEP_DAILY, KEEP_WEEKLY, KEEP_MANUAL = 7, 4, 5

# Patrones de rotación: el grupo 1 es la clave de orden cronológico
_DAILY_DB = r"sniper_(\d{8})\.db\.gz"
_DAILY_CFG = r"config_(\d{8})\.json"
_WEEKLY_DB = r"sniper_(\d{4}-W\d{2})\.db\.gz"
_MANUAL_DB = r"sniper_.+_(\d{8}T\d{6})\.db\.gz"
_MANUAL_CFG = r"config_.+_(\d{8}T\d{6})\.json"


class BackupError(Exception):
    pass


def _stamp():
    return datetime.now().strftime("%Y%m%dT%H%M%S")


def _now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _safe_label(label):
    s = re.sub(r"[^A-Za-z0-9.-]+", "_", str(label))
    s = re.sub(r"\.{2,}", "_", s)
    s = re.sub(r"_+", "_", s).strip("._-")
    return s[:60] or "manual"


def integrity(path):
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        return conn.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        conn.close()


def _counts(conn):
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    return {t: conn.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0] for t in COUNT_TABLES if t in tables}


def snapshot(db_path, out_path):
    """Copia consistente de db_path en out_path, en un solo archivo y sin WAL. Devuelve los recuentos."""
    if not os.path.isfile(db_path):
        raise BackupError(f"no existe la base de datos de origen: {db_path}")
    src = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=30)
    try:
        dst = sqlite3.connect(out_path)
        try:
            src.backup(dst)
            dst.execute("PRAGMA journal_mode=DELETE")
            return _counts(dst)
        finally:
            dst.close()
    finally:
        src.close()


def _gzip(src, dst):
    with open(src, "rb") as fi, open(dst, "wb") as raw:
        with gzip.GzipFile(filename="sniper.db", mode="wb", fileobj=raw, compresslevel=6, mtime=0) as gz:
            shutil.copyfileobj(fi, gz, 1 << 20)
        raw.flush()
        os.fsync(raw.fileno())
    h = hashlib.sha256()
    with open(dst, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest(), os.path.getsize(dst)


def _rotate(folder, pattern, keep):
    rx = re.compile(pattern)
    found = sorted((m.group(1), n) for n in os.listdir(folder) if (m := rx.fullmatch(n)))
    removed = [n for _, n in found[:-keep]] if len(found) > keep else []
    for n in removed:
        os.remove(os.path.join(folder, n))
    return removed


def _write_atomic(path, text):
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _log(dest, line):
    with open(os.path.join(dest, "backup.log"), "a", encoding="utf-8") as f:
        f.write(f"{_now_iso()} {line}\n")


@contextlib.contextmanager
def _lock(dest):
    with open(os.path.join(dest, ".backup.lock"), "w") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BackupError("ya hay una copia en curso") from None
        yield


def run(db_path, dest, today=None, label=None, config=None,
        keep_daily=KEEP_DAILY, keep_weekly=KEEP_WEEKLY, keep_manual=KEEP_MANUAL):
    """Hace una copia (diaria o, con label, con etiqueta) y devuelve el manifiesto. Lanza BackupError si falla."""
    t0 = time.monotonic()
    os.makedirs(dest, exist_ok=True)
    with _lock(dest):
        tmp_db = tmp_gz = None
        try:
            if label:
                kind, core = "manual", f"{_safe_label(label)}_{_stamp()}"
            else:
                today = today or date.today()
                kind, core = "daily", today.strftime("%Y%m%d")
            folder = os.path.join(dest, kind)
            os.makedirs(folder, exist_ok=True)

            fd, tmp_db = tempfile.mkstemp(prefix=".tmp-", suffix=".db", dir=dest)
            os.close(fd)
            counts = snapshot(db_path, tmp_db)
            ok = integrity(tmp_db)
            if ok != "ok":
                raise BackupError(f"integrity_check de la copia: {str(ok)[:200]}")

            fd, tmp_gz = tempfile.mkstemp(prefix=".tmp-", suffix=".db.gz", dir=dest)
            os.close(fd)
            sha, size = _gzip(tmp_db, tmp_gz)
            name = f"sniper_{core}.db.gz"
            final = os.path.join(folder, name)
            os.replace(tmp_gz, final)
            tmp_gz = None

            cfg_rel = None
            if config and os.path.isfile(config):
                cfg_name = f"config_{core}.json"
                tmp_cfg = os.path.join(folder, f".tmp-{cfg_name}")
                shutil.copyfile(config, tmp_cfg)
                os.replace(tmp_cfg, os.path.join(folder, cfg_name))
                cfg_rel = f"{kind}/{cfg_name}"

            if kind == "daily":
                iso_year, iso_week, _ = today.isocalendar()
                weekly_dir = os.path.join(dest, "weekly")
                os.makedirs(weekly_dir, exist_ok=True)
                weekly = os.path.join(weekly_dir, f"sniper_{iso_year}-W{iso_week:02d}.db.gz")
                if not os.path.exists(weekly):
                    try:
                        os.link(final, weekly)
                    except OSError:
                        shutil.copy2(final, weekly)
                _rotate(folder, _DAILY_DB, keep_daily)
                _rotate(folder, _DAILY_CFG, keep_daily)
                _rotate(weekly_dir, _WEEKLY_DB, keep_weekly)
            else:
                _rotate(folder, _MANUAL_DB, keep_manual)
                _rotate(folder, _MANUAL_CFG, keep_manual)

            manifest = {
                "at": _now_iso(),
                "kind": kind,
                "file": f"{kind}/{name}",
                "bytes": size,
                "sha256": sha,
                "integrity": ok,
                "counts": counts,
                "config": cfg_rel,
                "source": os.path.abspath(db_path),
                "duration_s": round(time.monotonic() - t0, 2),
            }
            _write_atomic(os.path.join(dest, "last_backup.json"), json.dumps(manifest, ensure_ascii=False, indent=2))
            _log(dest, f"OK {manifest['file']} {size} bytes sha256={sha[:12]} {manifest['duration_s']}s "
                       f"counts={json.dumps(counts, separators=(',', ':'))}")
            return manifest
        except BackupError as e:
            _log(dest, f"ERROR {e}")
            raise
        except (sqlite3.Error, OSError) as e:
            _log(dest, f"ERROR {type(e).__name__}: {e}")
            raise BackupError(f"{type(e).__name__}: {e}") from e
        finally:
            for p in (tmp_db, tmp_gz):
                if p and os.path.exists(p):
                    os.remove(p)


def verify(gz_path, restore_to=None):
    """Descomprime una copia, pasa integrity_check y cuenta filas. Con restore_to deja la BD restaurada allí."""
    if restore_to and os.path.lexists(restore_to):
        raise BackupError(f"no se sobrescribe un archivo existente: {restore_to}")
    parent = os.path.dirname(os.path.abspath(restore_to)) if restore_to else None
    try:
        with tempfile.TemporaryDirectory(dir=parent) as td:
            out = os.path.join(td, "restaurada.db")
            with gzip.open(gz_path, "rb") as fi, open(out, "wb") as fo:
                shutil.copyfileobj(fi, fo, 1 << 20)
                if not fo.tell():
                    raise BackupError("la copia descomprimida está vacía")
                if restore_to:
                    fo.flush()
                    os.fsync(fo.fileno())
            db_path = quote(out)
            ok = integrity(db_path)
            if ok != "ok":
                raise BackupError(f"integrity_check de la copia: {str(ok)[:200]}")
            with contextlib.closing(sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)) as conn:
                counts = _counts(conn)
            if restore_to:
                try:
                    os.link(out, restore_to)
                except FileExistsError:
                    raise BackupError(f"no se sobrescribe un archivo existente: {restore_to}") from None
    except (OSError, EOFError, zlib.error, sqlite3.Error) as e:
        raise BackupError(f"error verificando la copia: {e}") from e
    return {"file": gz_path, "integrity": ok, "counts": counts, "restored_to": restore_to}


def main(argv=None):
    p = argparse.ArgumentParser(description="Copia de seguridad verificada de la base de datos del sniper.")
    p.add_argument("--db", default=DEFAULT_DB, help=f"BD de origen (por defecto {DEFAULT_DB})")
    p.add_argument("--dest", default=DEFAULT_DEST, help=f"carpeta de copias (por defecto {DEFAULT_DEST})")
    p.add_argument("--config", help="config en vivo que se copia junto a la BD (por defecto, config.json junto a la BD)")
    p.add_argument("--label", help="copia con etiqueta (p. ej. pre-<etiqueta> antes de desplegar), fuera de la rotación diaria")
    p.add_argument("--verify", metavar="COPIA.db.gz", help="comprueba una copia en lugar de hacer una nueva")
    p.add_argument("--restore-to", metavar="RUTA.db", help="con --verify, deja la BD restaurada en esa ruta")
    args = p.parse_args(argv)
    try:
        if args.verify:
            res = verify(args.verify, restore_to=args.restore_to)
            print(json.dumps(res, ensure_ascii=False))
            return 0 if res["integrity"] == "ok" else 1
        config = args.config
        if config is None:
            candidate = os.path.join(os.path.dirname(os.path.abspath(args.db)), "config.json")
            config = candidate if os.path.isfile(candidate) else None
        man = run(args.db, args.dest, label=args.label, config=config)
        print(f"OK {man['file']} ({man['bytes'] // 1024} KB, integrity={man['integrity']}, {man['duration_s']} s)")
        return 0
    except BackupError as e:
        print(f"[BACKUP ERROR] {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
