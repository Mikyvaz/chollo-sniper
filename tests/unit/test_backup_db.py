"""S0.3: copia diaria de la base de datos con comprobación de integridad, rotación y copia previa a cada despliegue."""
import tests.unit._harness  # noqa: F401
import gzip
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import date
from unittest import mock

from tools import backup_db as bk


def make_wal_db(path, n_deals=3):
    """BD en modo WAL con filas que siguen solo en el WAL (sin checkpoint), como en producción."""
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA wal_autocheckpoint=0")
    conn.execute("CREATE TABLE deals (deal_id TEXT PRIMARY KEY, price REAL)")
    conn.execute("CREATE TABLE alert_outcomes (deal_id TEXT PRIMARY KEY)")
    conn.executemany("INSERT INTO deals VALUES (?, ?)", [(f"d{i}", 10.0 * i) for i in range(n_deals)])
    conn.commit()
    return conn  # abierta: el WAL no se vuelca al cerrar otra conexión


def read_gz_db(gz_path, tmpdir):
    out = os.path.join(tmpdir, "restored.db")
    with gzip.open(gz_path, "rb") as src, open(out, "wb") as dst:
        dst.write(src.read())
    conn = sqlite3.connect(out)
    try:
        return (conn.execute("PRAGMA integrity_check").fetchone()[0],
                conn.execute("SELECT count(*) FROM deals").fetchone()[0],
                conn.execute("PRAGMA journal_mode").fetchone()[0])
    finally:
        conn.close()


class TestDailyBackup(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.db = os.path.join(self.root, "sniper.db")
        self.dest = os.path.join(self.root, "backups")
        self.live = make_wal_db(self.db)

    def tearDown(self):
        self.live.close()
        self.tmp.cleanup()

    def test_copy_includes_rows_only_in_wal_and_passes_integrity(self):
        manifest = bk.run(self.db, self.dest, today=date(2026, 11, 18))
        gz = os.path.join(self.dest, "daily", "sniper_20261118.db.gz")
        self.assertTrue(os.path.isfile(gz))
        self.assertEqual(manifest["integrity"], "ok")
        self.assertEqual(manifest["counts"]["deals"], 3)
        integrity, n, mode = read_gz_db(gz, self.root)
        self.assertEqual((integrity, n), ("ok", 3))
        # Un solo archivo restaurable: la copia no depende de un -wal aparte
        self.assertEqual(mode, "delete")

    def test_manifest_and_log_are_written(self):
        bk.run(self.db, self.dest, today=date(2026, 11, 18))
        with open(os.path.join(self.dest, "last_backup.json"), encoding="utf-8") as f:
            man = json.load(f)
        self.assertEqual(man["file"], "daily/sniper_20261118.db.gz")
        self.assertEqual(len(man["sha256"]), 64)
        self.assertGreater(man["bytes"], 0)
        with open(os.path.join(self.dest, "backup.log"), encoding="utf-8") as f:
            self.assertIn("OK daily/sniper_20261118.db.gz", f.read())

    def test_config_is_copied_next_to_the_db(self):
        cfg = os.path.join(self.root, "config.json")
        with open(cfg, "w", encoding="utf-8") as f:
            json.dump({"targets": [{"id": "x"}]}, f)
        bk.run(self.db, self.dest, today=date(2026, 11, 18), config=cfg)
        with open(os.path.join(self.dest, "daily", "config_20261118.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"targets": [{"id": "x"}]})

    def test_daily_rotation_keeps_newest_seven(self):
        for day in range(1, 12):
            bk.run(self.db, self.dest, today=date(2026, 11, day))
        names = sorted(n for n in os.listdir(os.path.join(self.dest, "daily")) if n.endswith(".db.gz"))
        self.assertEqual(names, [f"sniper_202611{d:02d}.db.gz" for d in range(5, 12)])

    def test_first_copy_of_each_iso_week_is_kept_four_weeks(self):
        # Del lunes 05/10 (W41) al sábado 14/11 (W46), una copia cada dos días: quedan las 4 últimas semanas ISO
        for offset in range(0, 42, 2):
            bk.run(self.db, self.dest, today=date.fromordinal(date(2026, 10, 5).toordinal() + offset))
        weekly = sorted(os.listdir(os.path.join(self.dest, "weekly")))
        self.assertEqual(weekly, ["sniper_2026-W43.db.gz", "sniper_2026-W44.db.gz",
                                  "sniper_2026-W45.db.gz", "sniper_2026-W46.db.gz"])

    def test_labelled_copy_for_deploys_keeps_last_five(self):
        for i in range(7):
            with mock.patch.object(bk, "_stamp", return_value=f"20261118T10000{i}"):
                bk.run(self.db, self.dest, label=f"pre-v2026.11.18-{i}")
        manual = sorted(os.listdir(os.path.join(self.dest, "manual")))
        self.assertEqual(len([n for n in manual if n.endswith(".db.gz")]), 5)
        self.assertIn("sniper_pre-v2026.11.18-6_20261118T100006.db.gz", manual)
        # Una copia con etiqueta no toca la rotación diaria
        self.assertFalse(os.path.exists(os.path.join(self.dest, "daily")))

    def test_label_is_sanitised(self):
        with mock.patch.object(bk, "_stamp", return_value="20261118T100000"):
            man = bk.run(self.db, self.dest, label="../../etc/x y")
        self.assertEqual(man["file"], "manual/sniper_etc_x_y_20261118T100000.db.gz")

    def test_corrupt_copy_never_replaces_a_good_one(self):
        bk.run(self.db, self.dest, today=date(2026, 11, 18))
        gz = os.path.join(self.dest, "daily", "sniper_20261118.db.gz")
        with open(gz, "rb") as f:
            good = f.read()
        with mock.patch.object(bk, "integrity", return_value="*** in database main ***"):
            with self.assertRaises(bk.BackupError):
                bk.run(self.db, self.dest, today=date(2026, 11, 18))
        with open(gz, "rb") as f:
            self.assertEqual(f.read(), good)
        leftovers = [n for n in os.listdir(self.dest) if n.startswith(".tmp")]
        self.assertEqual(leftovers, [])
        with open(os.path.join(self.dest, "backup.log"), encoding="utf-8") as f:
            self.assertIn("ERROR", f.read())

    def test_missing_source_fails_without_creating_an_empty_db(self):
        with self.assertRaises(bk.BackupError):
            bk.run(os.path.join(self.root, "no_existe.db"), self.dest, today=date(2026, 11, 18))
        self.assertFalse(os.path.exists(os.path.join(self.root, "no_existe.db")))

    def test_verify_restores_and_checks_a_copy(self):
        bk.run(self.db, self.dest, today=date(2026, 11, 18))
        res = bk.verify(os.path.join(self.dest, "daily", "sniper_20261118.db.gz"))
        self.assertEqual(res["integrity"], "ok")
        self.assertEqual(res["counts"]["deals"], 3)

    def test_main_returns_nonzero_on_failure(self):
        rc = bk.main(["--db", os.path.join(self.root, "no_existe.db"), "--dest", self.dest])
        self.assertEqual(rc, 1)

    def test_failed_restore_leaves_destination_free_for_retry(self):
        manifest = bk.run(self.db, self.dest)
        valid = os.path.join(self.dest, manifest["file"])
        with open(valid, "rb") as f:
            truncated = f.read()[:-4]
        damaged = os.path.join(self.root, "danada.db.gz")
        for label, content in (("truncada", truncated), ("vacía", gzip.compress(b"")),
                               ("SQLite inválido", gzip.compress(b"invalid sqlite data" * 20))):
            with self.subTest(label=label):
                target = os.path.join(self.root, f"{label}.db")
                with open(damaged, "wb") as f:
                    f.write(content)
                with self.assertRaises(bk.BackupError):
                    bk.verify(damaged, target)
                self.assertFalse(os.path.lexists(target))
                res = bk.verify(valid, target)
                self.assertEqual(res["counts"]["deals"], 3)
                with closing(sqlite3.connect(target)) as conn:
                    self.assertEqual(conn.execute("SELECT count(*) FROM deals").fetchone()[0], 3)

    def test_integrity_failure_does_not_publish(self):
        manifest = bk.run(self.db, self.dest)
        target = os.path.join(self.root, "restaurada.db")
        with mock.patch.object(bk, "integrity", return_value="árbol dañado"):
            with self.assertRaises(bk.BackupError):
                bk.verify(os.path.join(self.dest, manifest["file"]), target)
        self.assertFalse(os.path.lexists(target))

    def test_another_writer_winning_during_verification_is_preserved(self):
        manifest = bk.run(self.db, self.dest)
        target = os.path.join(self.root, "restaurada.db")
        counts = bk._counts

        def write_other_file(conn):
            result = counts(conn)
            with open(target, "wb") as f:
                f.write(b"destino de otro proceso")
            return result

        with mock.patch.object(bk, "_counts", side_effect=write_other_file):
            with self.assertRaises(bk.BackupError):
                bk.verify(os.path.join(self.dest, manifest["file"]), target)
        with open(target, "rb") as f:
            self.assertEqual(f.read(), b"destino de otro proceso")


if __name__ == "__main__":
    unittest.main()
