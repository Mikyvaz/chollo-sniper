"""4A.2: sincronización del espejo CeX programada por la última sincronización correcta (resistente a reinicios),
sin sincronizaciones simultáneas y conservando el espejo ante errores. Sin red: cex_client simulado."""
import _harness  # noqa: F401  (debe ir primero)

import io
import json
import os
import shutil
import sqlite3
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from unittest import mock

import core_engine as ce

QUERIES = ["Switch", "3DS", "PSP"]


class Resp:
    def __init__(self, status, hits=None):
        self.status_code = status
        self._hits = hits or []

    def json(self):
        return {"hits": self._hits}


def hit(box, name, cash=50.0):
    return {"boxId": box, "boxName": name, "categoryFriendlyName": "Consolas", "cashPriceCalculated": cash,
            "exchangePriceCalculated": cash * 1.3, "sellPrice": cash * 2}


class CexSyncBase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "c.db")
        self.conn = sqlite3.connect(self.path, timeout=30)
        with mock.patch("core_engine.threading.Thread"), redirect_stdout(io.StringIO()):
            ce.init_db(self.conn)
        self.calls = []
        self.answers = {q: Resp(200, [hit(f"{q}-{i}", f"{q} consola {i}") for i in range(3)]) for q in QUERIES}
        p = mock.patch("core_engine.cex_client.post", side_effect=self.fake_post)
        p.start()
        self.addCleanup(p.stop)
        ce._cex_sync_last_check = 0.0

    def tearDown(self):
        self.conn.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    def fake_post(self, url, json=None, **_k):
        # Ninguna transacción abierta durante la red
        self.assertFalse(self.conn.in_transaction, "transacción abierta durante la petición a CeX")
        q = json["query"]
        self.calls.append(q)
        a = self.answers[q]
        if isinstance(a, BaseException):
            raise a
        return a

    def sync(self, **kw):
        with redirect_stdout(io.StringIO()):
            return ce.sync_cex_catalog_mirror(self.conn, master_queries=QUERIES, **kw)

    def runs(self):
        cur = self.conn.execute("SELECT * FROM cex_sync_runs ORDER BY id")
        return [dict(zip([d[0] for d in cur.description], r)) for r in cur.fetchall()]

    def age_runs(self, seconds):
        """Mueve el reloj: las ejecuciones registradas pasan a ser `seconds` más antiguas."""
        self.conn.execute("UPDATE cex_sync_runs SET started_at = started_at - ?, finished_at = finished_at - ?, "
                          "heartbeat_at = heartbeat_at - ?", (seconds, seconds, seconds))
        self.conn.commit()


class ScheduleTest(CexSyncBase):
    def test_first_sync_then_restarts_do_not_trigger_or_delay_it(self):
        self.assertEqual(self.sync(), 9)
        run = self.runs()[-1]
        self.assertEqual((run["status"], run["mode"], run["queries_ok"], run["rows_written"]), ("ok", "full", 3, 9))
        self.assertIsNotNone(run["duration_s"])
        self.calls.clear()
        # Tres «reinicios»: conexiones nuevas e init_db; ninguno sincroniza
        for _ in range(3):
            conn = sqlite3.connect(self.path, timeout=30)
            with mock.patch("core_engine.threading.Thread"), redirect_stdout(io.StringIO()):
                ce.init_db(conn)
            self.assertEqual(ce.cex_sync_plan(conn, master_queries=QUERIES), (None, []))
            ce._cex_sync_last_check = 0.0
            self.assertFalse(ce.maybe_sync_cex_mirror(conn))
            conn.close()
        self.assertEqual(self.calls, [])
        # La siguiente toca 12 h después de la última correcta, se reinicie o no
        now = time.time()
        self.assertEqual(ce.cex_sync_plan(self.conn, now=now + ce.CEX_SYNC_INTERVAL_S - 60,
                                          master_queries=QUERIES)[0], None)
        self.assertEqual(ce.cex_sync_plan(self.conn, now=now + ce.CEX_SYNC_INTERVAL_S + 1,
                                          master_queries=QUERIES)[0], "full")

    def test_bootstrap_from_existing_mirror_does_not_resync_after_deploy(self):
        for i in range(120):
            self.conn.execute("INSERT INTO cex_catalog_mirror (box_id, box_name, category_name, cash_price, "
                              "voucher_price, sell_price, last_synced) VALUES (?, 'x', 'c', 1, 1, 1, "
                              "datetime('now', '-1 hours'))", (f"b{i}",))
        self.conn.commit()
        self.assertEqual(ce.cex_sync_plan(self.conn, master_queries=QUERIES), (None, []))
        self.assertEqual(self.sync(), 0)
        self.assertEqual(self.calls, [])

    def test_maybe_sync_runs_in_a_thread_when_due_and_checks_at_most_every_5_min(self):
        started = []
        with mock.patch("core_engine.threading.Thread") as th:
            th.return_value.start.side_effect = lambda: started.append(1)
            self.assertTrue(ce.maybe_sync_cex_mirror(self.conn))
            ce._cex_sync_running.release()  # el hilo simulado no llegó a ejecutarse
            self.assertFalse(ce.maybe_sync_cex_mirror(self.conn))  # < 5 min desde la última comprobación
        self.assertEqual(started, [1])


class FailureTest(CexSyncBase):
    def seed_mirror(self):
        self.conn.execute("INSERT INTO cex_catalog_mirror (box_id, box_name, category_name, cash_price, voucher_price,"
                          " sell_price, last_synced) VALUES ('OLD', 'Vieja', 'c', 10, 12, 20, "
                          "datetime('now', '-8 days'))")
        self.conn.execute("INSERT INTO cex_catalog_mirror (box_id, box_name, category_name, cash_price, voucher_price,"
                          " sell_price, last_synced) VALUES ('PSP-0', 'PSP previa', 'c', 33, 40, 66, "
                          "datetime('now', '-13 hours'))")
        self.conn.commit()

    def mirror(self):
        return dict(self.conn.execute("SELECT box_id, cash_price FROM cex_catalog_mirror").fetchall())

    def test_total_error_preserves_previous_mirror(self):
        self.seed_mirror()
        before = self.mirror()
        for q in QUERIES:
            self.answers[q] = Resp(503)
        self.assertEqual(self.sync(), 0)
        self.assertEqual(self.mirror(), before)  # ni escritura ni purga de lo antiguo
        run = self.runs()[-1]
        self.assertEqual((run["status"], run["queries_failed"]), ("error", 3))
        self.assertIn("HTTP 503", run["error"])

    def test_partial_sync_keeps_failed_rows_and_retries_only_failed_queries_with_limit(self):
        self.seed_mirror()
        self.answers["PSP"] = TimeoutError("lento")
        self.assertEqual(self.sync(), 6)
        run = self.runs()[-1]
        self.assertEqual((run["status"], json.loads(run["failed_queries"])), ("partial", ["PSP"]))
        m = self.mirror()
        self.assertEqual(m["PSP-0"], 33)  # la ficha anterior de la consulta fallida se conserva
        self.assertIn("OLD", m)           # sin purga tras una parcial
        now = time.time()
        self.assertEqual(ce.cex_sync_plan(self.conn, now=now + 60, master_queries=QUERIES), (None, []))
        self.assertEqual(ce.cex_sync_plan(self.conn, now=now + ce.CEX_SYNC_RETRY_S[0] + 1, master_queries=QUERIES),
                         ("retry", ["PSP"]))
        # Reintento que vuelve a fallar
        self.age_runs(ce.CEX_SYNC_RETRY_S[0] + 1)
        self.calls.clear()
        self.sync()
        self.assertEqual(self.calls, ["PSP"])
        self.age_runs(ce.CEX_SYNC_RETRY_S[1] + 1)
        self.calls.clear()
        self.sync()
        self.assertEqual(self.calls, ["PSP"])
        # Reintentos agotados: nada hasta 12 h después del primer fallo del ciclo
        self.age_runs(ce.CEX_SYNC_RETRY_S[1] + 1)
        self.assertEqual(ce.cex_sync_plan(self.conn, master_queries=QUERIES), (None, []))
        self.age_runs(ce.CEX_SYNC_INTERVAL_S)
        self.assertEqual(ce.cex_sync_plan(self.conn, master_queries=QUERIES)[0], "full")
        self.assertEqual(ce.cex_sync_health(self.conn)["consecutive_failures"], 3)

    def test_retry_that_succeeds_closes_the_cycle(self):
        self.answers["PSP"] = Resp(500)
        self.sync()
        self.age_runs(ce.CEX_SYNC_RETRY_S[0] + 1)
        self.answers["PSP"] = Resp(200, [hit("PSP-9", "PSP 3000")])
        self.assertEqual(self.sync(), 1)
        self.assertEqual(self.runs()[-1]["status"], "ok")
        self.assertEqual(ce.cex_sync_plan(self.conn, master_queries=QUERIES), (None, []))
        h = ce.cex_sync_health(self.conn)
        self.assertEqual((h["consecutive_failures"], h["last_status"], h["due"]), (0, "ok", None))
        self.assertLess(h["last_ok_age_h"], 0.1)


class ConcurrencyTest(CexSyncBase):
    def test_lease_prevents_simultaneous_syncs_and_recovers_abandoned_ones(self):
        now = time.time()
        self.conn.execute("INSERT INTO cex_sync_runs (owner, mode, status, started_at, heartbeat_at) VALUES "
                          "('otro', 'full', 'running', ?, ?)", (now - 30, now - 30))
        self.conn.commit()
        self.assertEqual(self.sync(force=True), 0)
        self.assertEqual(self.calls, [])
        # Sin latido durante más de la concesión: abandonada, se cierra como error y se sincroniza
        self.conn.execute("UPDATE cex_sync_runs SET heartbeat_at = ?", (now - ce.CEX_SYNC_LEASE_S - 5,))
        self.conn.commit()
        self.assertEqual(self.sync(force=True), 9)
        statuses = [(r["owner"], r["status"], r["error"]) for r in self.runs()]
        self.assertEqual(statuses[0], ("otro", "error", "abandonada"))
        self.assertEqual(statuses[1][1], "ok")


if __name__ == "__main__":
    unittest.main()
