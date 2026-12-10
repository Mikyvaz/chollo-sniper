"""4A.1: reserva atómica del presupuesto de IA entre procesos, liquidación sin doble contabilidad, reservas
abandonadas, cambios de día y mes, histórico infravalorado y política de errores sin uso."""
import _harness  # noqa: F401  (debe ir primero)

import io
import json
import multiprocessing
import os
import shutil
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from unittest import mock
from zoneinfo import ZoneInfo

import ai_accounting as acct
import core_engine as ce

MADRID = ZoneInfo("Europe/Madrid")
OK_JSON = '{"decision": "proceed", "reject_reason": "", "confidence": "alta"}'


def resp(payload=None, status=200):
    r = mock.Mock()
    r.status_code = status
    r.json.return_value = payload if payload is not None else {}
    r.text = json.dumps(payload or {})
    r.headers = {}
    return r


def gemini_ok(prompt=1000, out=20):
    return {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": OK_JSON}]}}],
            "modelVersion": "gemini-3.5-flash-lite",
            "usageMetadata": {"promptTokenCount": prompt, "candidatesTokenCount": out}}


def new_db(path):
    conn = sqlite3.connect(path, timeout=30)
    conn.execute("PRAGMA journal_mode=WAL")
    with mock.patch("core_engine.threading.Thread"):
        ce.init_db(conn)
    return conn


def _contender(path, barrier, results, idx):
    """Proceso independiente: intenta reservar 0,06 USD con 0,10 de tope mensual."""
    conn = sqlite3.connect(path, timeout=30)
    conn.execute("PRAGMA busy_timeout=30000")
    barrier.wait()
    ok, _ = acct.reserve_budget(conn, f"p{idx}", 0.06, 10.0, 0.10, datetime.now(MADRID),
                                meta={"call_type": "prescreen"})
    results.put((idx, ok))
    conn.close()


class ReservationBase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "b.db")
        self.conn = new_db(self.path)
        ce._today_cost_cache.clear()
        ce._month_cost_cache.clear()

    def tearDown(self):
        self.conn.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    def month(self, local=None):
        return acct.budget_spend(self.conn, acct.local_month_bounds_utc(local or datetime.now(MADRID)))

    def log(self, rid, usd_tokens=1000):
        with redirect_stdout(io.StringIO()):
            return ce.log_ai_cost(self.conn, "WALLAPOP", "r", "gemini-3.5-flash-lite", "prescreen", usd_tokens, 10,
                                  usage=acct.Usage(input_tokens=usd_tokens, output_tokens=10), reservation_id=rid,
                                  outcome="ok")


class ReserveAndSettleTest(ReservationBase):
    def test_pending_counts_then_settled_row_replaces_it_once(self):
        ok, _ = acct.reserve_budget(self.conn, "r1", 0.01, 1.0, 3.0, datetime.now(MADRID))
        self.assertTrue(ok)
        self.assertAlmostEqual(self.month(), 0.01, places=12)
        price = self.log("r1")
        self.assertAlmostEqual(self.month(), price.usd, places=12)  # la cota deja de contar; cuenta la fila
        # Anotar otra vez el mismo intento no duplica
        self.log("r1")
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM ai_cost_log").fetchone()[0], 1)
        self.assertEqual(self.conn.execute("SELECT status FROM ai_budget_reservations").fetchone()[0], "settled")

    def test_retries_reserve_and_settle_each_attempt_separately(self):
        for attempt in (1, 2):
            self.assertTrue(acct.reserve_budget(self.conn, f"req:{attempt}", 0.01, 1.0, 3.0, datetime.now(MADRID))[0])
            self.log(f"req:{attempt}")
        rows = self.conn.execute("SELECT reservation_id, usd FROM ai_cost_log ORDER BY id").fetchall()
        self.assertEqual([r[0] for r in rows], ["req:1", "req:2"])
        self.assertAlmostEqual(self.month(), sum(r[1] for r in rows), places=12)
        self.assertEqual(acct.pending_reserved(self.conn, acct.local_month_bounds_utc(datetime.now(MADRID))), 0.0)

    def test_refuses_when_pending_plus_bound_exceeds_limit(self):
        self.assertTrue(acct.reserve_budget(self.conn, "a", 0.06, 1.0, 0.10, datetime.now(MADRID))[0])
        ok, why = acct.reserve_budget(self.conn, "b", 0.06, 1.0, 0.10, datetime.now(MADRID))
        self.assertFalse(ok)
        self.assertIn("mensual", why)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM ai_budget_reservations").fetchone()[0], 1)

    def test_daily_limit_is_checked_too(self):
        self.assertTrue(acct.reserve_budget(self.conn, "a", 0.04, 0.05, 3.0, datetime.now(MADRID))[0])
        ok, why = acct.reserve_budget(self.conn, "b", 0.02, 0.05, 3.0, datetime.now(MADRID))
        self.assertFalse(ok)
        self.assertIn("diario", why)


class AbandonedReservationTest(ReservationBase):
    def test_failure_before_logging_charges_the_bound_once(self):
        now = datetime.now(MADRID)
        self.assertTrue(acct.reserve_budget(self.conn, "lost", 0.02, 1.0, 3.0, now)[0])
        # El proceso muere tras la llamada y antes de anotar: al caducar se carga la cota como 'unknown'
        later = now.timestamp() + acct.RESERVATION_TTL_S + 1
        self.assertTrue(acct.reserve_budget(self.conn, "next", 0.001, 1.0, 3.0, now, now_epoch=later)[0])
        row = self.conn.execute("SELECT usd, cost_status, outcome FROM ai_cost_log WHERE reservation_id = 'lost'"
                                ).fetchone()
        self.assertEqual(row, (0.02, acct.COST_UNKNOWN, "abandoned"))
        self.assertAlmostEqual(self.month(now), 0.02 + 0.001, places=12)
        # Un segundo barrido no vuelve a cargarla
        self.conn.execute("BEGIN IMMEDIATE")
        self.assertEqual(acct.sweep_expired_reservations(self.conn, later + 10), 0)
        self.conn.commit()
        self.assertAlmostEqual(self.month(now), 0.021, places=12)

    def test_late_settlement_only_adds_the_difference(self):
        now = datetime.now(MADRID)
        acct.reserve_budget(self.conn, "slow", 0.00001, 1.0, 3.0, now)
        self.conn.execute("BEGIN IMMEDIATE")
        acct.sweep_expired_reservations(self.conn, now.timestamp() + acct.RESERVATION_TTL_S + 1)
        self.conn.commit()
        price = self.log("slow", usd_tokens=100000)  # coste real mayor que la cota
        self.assertAlmostEqual(self.month(now), price.usd, places=12)
        self.assertEqual(self.conn.execute("SELECT status FROM ai_budget_reservations").fetchone()[0], "settled_late")

    def test_failure_while_logging_keeps_reservation_pending(self):
        now = datetime.now(MADRID)
        acct.reserve_budget(self.conn, "boom", 0.03, 1.0, 3.0, now)
        self.conn.execute("CREATE TRIGGER fail BEFORE INSERT ON ai_cost_log BEGIN SELECT RAISE(ABORT, 'disco'); END")
        failed_before = set(ce._ai_accounting_failed)
        self.log("boom")
        self.assertEqual(self.conn.execute("SELECT status FROM ai_budget_reservations").fetchone()[0], "pending")
        self.assertAlmostEqual(self.month(now), 0.03, places=12)  # sigue contando por su cota
        # Con reserva no hace falta pausar todo el proceso: el gasto no se ha perdido
        self.assertEqual(ce._ai_accounting_failed, failed_before)

    def test_failure_after_logging_does_not_double_count(self):
        now = datetime.now(MADRID)
        acct.reserve_budget(self.conn, "ok", 0.03, 1.0, 3.0, now)
        price = self.log("ok")
        # Tras anotar, el proceso cae: no queda nada pendiente que caducar
        self.conn.execute("BEGIN IMMEDIATE")
        self.assertEqual(acct.sweep_expired_reservations(self.conn, now.timestamp() + 10 * acct.RESERVATION_TTL_S), 0)
        self.conn.commit()
        self.assertAlmostEqual(self.month(now), price.usd, places=12)

    def test_maintenance_sweeps_abandoned_reservations(self):
        acct.reserve_budget(self.conn, "old", 0.02, 1.0, 3.0, datetime.now(MADRID), now_epoch=0)
        with redirect_stdout(io.StringIO()):
            res = ce.run_db_maintenance(self.conn)
        self.assertEqual(res["preserved"]["reservations_swept"], 1)
        self.assertEqual(self.conn.execute("SELECT status FROM ai_budget_reservations").fetchone()[0], "expired")


class CalendarBoundaryTest(ReservationBase):
    def test_pending_reservation_counts_in_its_own_day(self):
        before_midnight = datetime(2026, 12, 14, 23, 59, 30, tzinfo=MADRID)
        after_midnight = datetime(2026, 12, 15, 0, 0, 10, tzinfo=MADRID)
        self.assertTrue(acct.reserve_budget(self.conn, "d1", 0.05, 0.05, 3.0, before_midnight)[0])
        self.assertFalse(acct.reserve_budget(self.conn, "d1b", 0.01, 0.05, 3.0, before_midnight)[0])
        self.assertTrue(acct.reserve_budget(self.conn, "d2", 0.05, 0.05, 3.0, after_midnight)[0])
        # El mes cuenta las dos
        self.assertAlmostEqual(self.month(after_midnight), 0.10, places=12)

    def test_month_change_resets_monthly_window(self):
        end_dec = datetime(2026, 12, 31, 23, 59, 50, tzinfo=MADRID)
        jan = datetime(2027, 1, 1, 0, 0, 5, tzinfo=MADRID)
        self.assertTrue(acct.reserve_budget(self.conn, "m1", 0.10, 1.0, 0.10, end_dec)[0])
        self.assertFalse(acct.reserve_budget(self.conn, "m1b", 0.01, 1.0, 0.10, end_dec)[0])
        self.assertTrue(acct.reserve_budget(self.conn, "m2", 0.10, 1.0, 0.10, jan)[0])


class LegacyHistoryTest(ReservationBase):
    def test_undervalued_legacy_rows_do_not_enlarge_remaining_budget(self):
        created = datetime.now(MADRID).astimezone(ZoneInfo("UTC")).strftime("%Y-%m-%d %H:%M:%S")
        # Fila legacy (cost_status NULL) con la tarifa antigua de 0,10/0,40: 1 M de entrada = 0,10 registrado
        self.conn.execute("INSERT INTO ai_cost_log (platform, radar_id, model, call_type, tokens_in, tokens_out, usd,"
                          " created_at) VALUES ('W', 'r', 'gemini-3.5-flash-lite', 'prescreen', 1000000, 0, 0.10, ?)",
                          (created,))
        self.conn.commit()
        bounds = acct.local_month_bounds_utc(datetime.now(MADRID))
        self.assertAlmostEqual(acct.logged_spend(self.conn, bounds), 0.10, places=9)
        self.assertAlmostEqual(acct.committed_spend(self.conn, bounds), 0.30, places=9)  # 0,30 USD/M verificada
        ok, _ = acct.reserve_budget(self.conn, "x", 0.05, 10.0, 0.32, datetime.now(MADRID))
        self.assertFalse(ok)  # con lo registrado (0,10) habría cabido

    def test_core_and_readonly_snapshots_use_the_same_figure(self):
        acct.reserve_budget(self.conn, "x", 0.02, 1.0, 3.0, datetime.now(MADRID))
        ro = acct.readonly_budget_snapshot(self.conn, datetime.now(MADRID), 1.0, 3.0)
        fw = ce.ai_budget_snapshot(self.conn)
        self.assertAlmostEqual(ro["month"], fw["month"], places=12)
        self.assertAlmostEqual(ro["reserved_pending"], 0.02, places=12)
        self.assertIn("reservas pendientes", acct.render_cost_report(acct.build_cost_report(self.conn, budget=ro)))


class MultiProcessTest(ReservationBase):
    def test_only_one_process_gets_the_last_budget(self):
        ctx = multiprocessing.get_context("fork")
        for round_no in range(3):
            self.conn.execute("DELETE FROM ai_budget_reservations")
            self.conn.commit()
            n = 6
            barrier, results = ctx.Barrier(n), ctx.Queue()
            procs = [ctx.Process(target=_contender, args=(self.path, barrier, results, i)) for i in range(n)]
            for p in procs:
                p.start()
            for p in procs:
                p.join(60)
            outcomes = [results.get(timeout=5) for _ in range(n)]
            self.assertEqual(sum(1 for _, ok in outcomes if ok), 1, f"ronda {round_no}: {outcomes}")
            self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM ai_budget_reservations").fetchone()[0], 1)


class GatewayReservationTest(ReservationBase):
    def call(self, routes, models=("gemini-3.5-flash-lite",)):
        def fake_post(url, json=None, **_k):
            r = routes[url.split("/models/")[1].split(":")[0]]
            return r.pop(0) if isinstance(r, list) else r
        with mock.patch.object(ce, "GEMINI_API_KEY", "k"), mock.patch.object(ce, "OPENROUTER_API_KEY", ""), \
                mock.patch.object(ce, "AI_DAILY_BUDGET_USD", 1.0), mock.patch.object(ce, "AI_MONTHLY_BUDGET_USD", 3.0), \
                mock.patch.object(ce, "_MODEL_BREAKER", ce.ModelBreaker()), \
                mock.patch("core_engine._AI_HTTP_SESSION.post", side_effect=fake_post), redirect_stdout(io.StringIO()):
            return ce.ai_gateway_call(prompt="p " + "x" * 300, candidate_models=list(models), openrouter_models=[],
                                      conn=self.conn, platform="WALLAPOP", radar_id="r", call_type="prescreen",
                                      item_key="WALLAPOP:1")

    def rows(self):
        return self.conn.execute("SELECT outcome, cost_status, usd, reservation_id FROM ai_cost_log ORDER BY id").fetchall()

    def test_every_attempt_is_reserved_and_settled(self):
        self.call({"gemini-3.5-flash-lite": resp({}, status=503), "gemini-flash-lite-latest": resp(gemini_ok())},
                  models=("gemini-3.5-flash-lite", "gemini-flash-lite-latest"))
        rows = self.rows()
        self.assertEqual([r[0] for r in rows], ["http_503", "ok"])
        self.assertTrue(all(r[3] for r in rows))
        statuses = self.conn.execute("SELECT status FROM ai_budget_reservations").fetchall()
        self.assertEqual(statuses, [("settled",), ("settled",)])
        self.assertAlmostEqual(self.month(), sum(r[2] for r in rows), places=12)

    def test_200_without_usage_is_charged_at_the_bound(self):
        payload = gemini_ok()
        del payload["usageMetadata"]
        self.call({"gemini-3.5-flash-lite": resp(payload)})
        outcome, status, usd, _rid = self.rows()[0]
        self.assertEqual((outcome, status), ("ok", acct.COST_UNKNOWN))
        self.assertGreater(usd, 0)

    def test_only_documented_4xx_are_unbilled(self):
        self.assertEqual(acct.classify_http_failure(400), acct.COST_UNBILLED)
        self.assertEqual(acct.classify_http_failure(429), acct.COST_UNBILLED)
        self.assertEqual(acct.classify_http_failure(408), acct.COST_UNKNOWN)
        self.assertEqual(acct.classify_http_failure(499), acct.COST_UNKNOWN)
        self.call({"gemini-3.5-flash-lite": resp({}, status=408)})
        self.assertEqual(self.rows()[0][1], acct.COST_UNKNOWN)

    def test_refused_reservation_stops_before_network(self):
        with mock.patch.object(ce, "AI_MONTHLY_BUDGET_USD", 0.0000001), \
                mock.patch("core_engine._AI_HTTP_SESSION.post") as post, \
                mock.patch.object(ce, "GEMINI_API_KEY", "k"), redirect_stdout(io.StringIO()):
            with self.assertRaises(ce.BudgetExceededError):
                ce.ai_gateway_call(prompt="p", candidate_models=["gemini-3.5-flash-lite"], openrouter_models=[],
                                   conn=self.conn, call_type="prescreen")
        post.assert_not_called()


class RollbackCompatibilityTest(ReservationBase):
    def test_previous_code_can_still_write_and_read_costs(self):
        # Código anterior: INSERT sin reservation_id y presupuesto como SUM(usd)
        self.conn.execute("INSERT INTO ai_cost_log (platform, radar_id, model, call_type, tokens_in, tokens_out, usd,"
                          " created_at, cost_status) VALUES ('W', 'r', 'm', 'prescreen', 1, 1, 0.01, CURRENT_TIMESTAMP,"
                          " 'estimated')")
        self.conn.execute("INSERT INTO ai_cost_log (platform, radar_id, model, call_type, tokens_in, tokens_out, usd,"
                          " created_at, cost_status) VALUES ('W', 'r', 'm', 'prescreen', 1, 1, 0.01, CURRENT_TIMESTAMP,"
                          " 'estimated')")  # dos NULL en el índice único parcial: permitido
        self.conn.commit()
        total = self.conn.execute("SELECT SUM(usd) FROM ai_cost_log").fetchone()[0]
        self.assertAlmostEqual(total, 0.02, places=12)


if __name__ == "__main__":
    unittest.main()
