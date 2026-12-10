"""F0.3: histórico de costes sin duplicidades (ai_cost_daily + filas sin agregar), recálculo separado, cambios de
día y mes, agregaciones repetidas, purgas, filas escritas durante el mantenimiento, migración desde una BD
anterior, coherencia informe/presupuesto, conciliación y ausencia de secretos en el informe."""
import io
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from unittest import mock
from zoneinfo import ZoneInfo

import _harness  # noqa: F401  (debe ir primero)

import ai_accounting as acct
import core_engine as ce

MADRID = ZoneInfo("Europe/Madrid")


def ago(days=0, hours=0):
    """Fecha UTC relativa a hoy: las pruebas que pasan por el mantenimiento no deben caducar con la purga a 60 días."""
    return (datetime.now(timezone.utc) - timedelta(days=days, hours=hours)).strftime("%Y-%m-%d %H:%M:%S")


class HistoryBase(unittest.TestCase):
    def setUp(self):
        fd, self.path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        self.conn = sqlite3.connect(self.path)
        with mock.patch("core_engine.threading.Thread"), redirect_stdout(io.StringIO()):
            ce.init_db(self.conn)

    def tearDown(self):
        self.conn.close()
        for suffix in ("", "-wal", "-shm"):
            if os.path.exists(self.path + suffix):
                os.unlink(self.path + suffix)

    def legacy(self, usd, created_at, model="gemini-3.5-flash-lite", tin=1000, tout=100, call_type="prescreen"):
        """Fila como las anteriores a F0.3 (sin cost_status; tokens_out ya incluye el razonamiento)."""
        self.conn.execute(
            "INSERT INTO ai_cost_log (platform, radar_id, model, call_type, tokens_in, tokens_out, usd, created_at)"
            " VALUES ('VINTED', 'r1', ?, ?, ?, ?, ?, ?)", (model, call_type, tin, tout, usd, created_at))
        self.conn.commit()

    def v2(self, created_at, model="gemini-3.5-flash-lite", tin=1000, tout=100, thoughts=0, item="VINTED:1",
           price=None, call_type="vision"):
        with redirect_stdout(io.StringIO()):
            p = ce.log_ai_cost(self.conn, "VINTED", "r1", model, call_type, tin, tout, thoughts, item_key=item,
                               price=price, request_id="req", attempt=1, outcome="ok")
        self.conn.execute("UPDATE ai_cost_log SET created_at = ? WHERE id = (SELECT MAX(id) FROM ai_cost_log)",
                          (created_at,))
        self.conn.commit()
        return p

    def maintain(self):
        with redirect_stdout(io.StringIO()):
            return ce.run_db_maintenance(self.conn)

    def all_usd(self):
        return self.conn.execute("SELECT COALESCE(SUM(usd), 0) FROM ai_cost_log").fetchone()[0]

    def hist_total(self):
        return acct._totals(acct.history_rows(self.conn))


class HistoryNoDuplicatesTest(HistoryBase):
    def test_history_equals_everything_logged_before_and_after_rollup(self):
        self.legacy(0.001, ago(20))
        self.v2(ago(1))
        expected = self.all_usd()
        self.assertAlmostEqual(self.hist_total()["usd"], expected, places=12)  # todo pendiente
        self.maintain()
        self.assertAlmostEqual(self.hist_total()["usd"], expected, places=12)  # todo agregado
        self.v2(ago(0, hours=1))  # escrita después del mantenimiento: pendiente
        expected = self.all_usd()
        h = acct.history_rows(self.conn)
        self.assertEqual({r["source"] for r in h}, {"daily", "pending"})
        self.assertAlmostEqual(self.hist_total()["usd"], expected, places=12)

    def test_repeated_rollups_and_purge_keep_history(self):
        self.legacy(0.002, ago(130))  # > 60 días: se purgará tras agregarse
        self.v2(ago(1))
        expected = self.all_usd()
        for _ in range(3):
            self.maintain()
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM ai_cost_log WHERE created_at < ?", (ago(61),))
                         .fetchone()[0], 0)
        self.assertAlmostEqual(self.hist_total()["usd"], expected, places=12)
        self.assertEqual(self.hist_total()["calls"], 2)

    def test_rows_written_during_maintenance_are_counted_once(self):
        self.v2(ago(1))
        original = acct.rollup_insert_sql

        def insert_then_write(cols):
            # Otra fila llega en mitad de la agregación (tras fijar el tope de id): queda pendiente
            self.conn.execute("INSERT INTO ai_cost_log (platform, model, call_type, tokens_in, tokens_out, usd,"
                              " created_at, cost_status) VALUES ('W', 'gemini-3.5-flash-lite', 'x', 1, 1, 0.5,"
                              " ?, 'estimated')", (ago(1),))
            return original(cols)
        with mock.patch.object(acct, "rollup_insert_sql", side_effect=insert_then_write):
            self.maintain()
        pending = self.conn.execute("SELECT COUNT(*) FROM ai_cost_log WHERE COALESCE(rolled_up, 0) = 0").fetchone()[0]
        self.assertEqual(pending, 1)
        self.assertAlmostEqual(self.hist_total()["usd"], self.all_usd(), places=12)
        self.maintain()
        self.assertAlmostEqual(self.hist_total()["usd"], self.all_usd(), places=12)

    def test_failed_attempts_are_not_calls_but_bounds_are_money(self):
        self.v2(ago(1), price=acct.unbilled_price("HTTP 429"))
        bound = acct.unknown_usage_bound("gemini", "gemini-3.5-flash-lite", 900, 1, 450)
        self.v2(ago(1, hours=-0.001), price=bound)
        self.v2(ago(1, hours=-0.002))
        self.maintain()
        (row,) = [r for r in acct.history_rows(self.conn) if r["model"] == "gemini-3.5-flash-lite"]
        self.assertEqual((row["calls"], row["calls_failed"], row["calls_unknown"], row["calls_v2"]), (1, 1, 1, 1))
        self.assertAlmostEqual(row["usd_v2_unknown"], bound.usd, places=12)
        self.assertAlmostEqual(row["usd"], self.all_usd(), places=12)


class RecalculationTest(HistoryBase):
    def test_legacy_rows_recalculated_separately_without_touching_usd(self):
        # Legacy con la tarifa antigua por subcadena (0,10 / 0,40): 1000 * 0,10 + 100 * 0,40 por millón
        self.legacy(0.00014, ago(5), tin=1000, tout=100)
        self.v2(ago(5, hours=-1), tin=1000, tout=100)
        self.maintain()
        stored = self.conn.execute("SELECT SUM(usd) FROM ai_cost_daily").fetchone()[0]
        t = self.hist_total()
        verified_one = (1000 * 0.30 + 100 * 2.50) / 1e6
        self.assertAlmostEqual(t["usd"], 0.00014 + verified_one, places=12)
        self.assertAlmostEqual(t["usd_recalc"], 2 * verified_one, places=12)
        self.assertAlmostEqual(stored, t["usd"], places=12)  # el registro no se reescribe

    def test_legacy_tokens_out_already_include_reasoning(self):
        # tokens_out legacy = candidatos + razonamiento: el recálculo no vuelve a sumar tokens_thoughts
        self.conn.execute("INSERT INTO ai_cost_log (platform, model, call_type, tokens_in, tokens_out, tokens_thoughts,"
                          " usd, created_at) VALUES ('W', 'gemini-3.8-flash', 'vision', 1000, 500, 400, 0.001,"
                          " '2026-11-20 10:00:00')")
        self.conn.commit()
        self.assertAlmostEqual(self.hist_total()["usd_recalc"], (1000 * 0.75 + 500 * 3.75) / 1e6, places=12)

    def test_models_without_tariff_keep_original_amount(self):
        self.legacy(0.0042, "2026-11-20 10:00:00", model="gemini-flash-latest")
        t = self.hist_total()
        self.assertAlmostEqual(t["usd_recalc"], 0.0042, places=12)
        self.assertAlmostEqual(t["usd_no_tariff"], 0.0042, places=12)


class MigrationTest(unittest.TestCase):
    def test_pre_f03_database_migrates_additively_and_idempotently(self):
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            conn = sqlite3.connect(path)
            conn.execute("""CREATE TABLE ai_cost_log (id INTEGER PRIMARY KEY AUTOINCREMENT, platform TEXT, radar_id TEXT,
                            model TEXT, call_type TEXT, tokens_in INTEGER, tokens_out INTEGER, usd REAL,
                            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, finish_reason TEXT,
                            tokens_thoughts INTEGER DEFAULT 0, tokens_img INTEGER DEFAULT 0,
                            tokens_text INTEGER DEFAULT 0, rolled_up INTEGER DEFAULT 0)""")
            conn.execute("""CREATE TABLE ai_cost_daily (day TEXT NOT NULL, platform TEXT NOT NULL DEFAULT '',
                            radar_id TEXT NOT NULL DEFAULT '', model TEXT NOT NULL DEFAULT '',
                            call_type TEXT NOT NULL DEFAULT '', calls INTEGER NOT NULL DEFAULT 0,
                            tokens_in INTEGER NOT NULL DEFAULT 0, tokens_out INTEGER NOT NULL DEFAULT 0,
                            tokens_img INTEGER NOT NULL DEFAULT 0, usd REAL NOT NULL DEFAULT 0,
                            PRIMARY KEY (day, platform, radar_id, model, call_type))""")
            conn.execute("INSERT INTO ai_cost_daily VALUES ('2026-11-10', 'W', 'r', 'gemini-3.5-flash-lite', 'p', 3,"
                         " 3000, 300, 0, 0.00042)")
            conn.execute("INSERT INTO ai_cost_log (platform, radar_id, model, call_type, tokens_in, tokens_out, usd,"
                         " created_at, rolled_up) VALUES ('W', 'r', 'gemini-3.5-flash-lite', 'p', 10, 1, 0.000001,"
                         " '2026-12-01 10:00:00', 0)")
            conn.commit()
            before = conn.execute("SELECT * FROM ai_cost_daily").fetchall()
            for _ in range(2):  # reinicio: migración repetida
                with mock.patch("core_engine.threading.Thread"), redirect_stdout(io.StringIO()):
                    ce.init_db(conn)
            cols = {r[1] for r in conn.execute("PRAGMA table_info(ai_cost_daily)")}
            self.assertTrue({"calls_v2", "usd_v2", "usd_v2_unknown"} <= cols)
            row = conn.execute("SELECT day, calls, usd, calls_v2, usd_v2 FROM ai_cost_daily WHERE day = '2026-11-10'").fetchone()
            self.assertEqual(row[:3], before[0][:1] + before[0][5:6] + before[0][9:10])
            self.assertIsNone(row[3])  # NULL = agregado antes de la migración (todo legacy), no 0
            log_cols = {r[1] for r in conn.execute("PRAGMA table_info(ai_cost_log)")}
            self.assertTrue({"item_key", "cost_status", "tariff_id", "usd_estimated", "request_id"} <= log_cols)
            self.assertIsNotNone(conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'ai_tariffs'").fetchone())
            t = acct._totals(acct.history_rows(conn))
            self.assertAlmostEqual(t["usd"], 0.00042 + 0.000001, places=12)
            conn.close()
        finally:
            for suffix in ("", "-wal", "-shm"):
                if os.path.exists(path + suffix):
                    os.unlink(path + suffix)


class BudgetCoherenceTest(HistoryBase):
    def test_report_budget_matches_firewall_across_month_and_day_change(self):
        # 31/12 23:30 UTC = 1/1 00:30 en Madrid: es gasto de enero para el presupuesto (día UTC 31/12 en el histórico)
        self.v2("2026-12-31 23:30:00")
        self.v2("2026-12-31 22:30:00")  # 23:30 en Madrid: diciembre
        local = datetime(2027, 1, 1, 10, 0, tzinfo=MADRID)
        snap = acct.readonly_budget_snapshot(self.conn, local, 1.0, 3.0)
        with mock.patch.object(ce, "_ai_budget_now", return_value=local):
            ce._today_cost_cache.clear()
            ce._month_cost_cache.clear()
            fw = ce.ai_budget_snapshot(self.conn)
        jan_row = self.conn.execute("SELECT usd FROM ai_cost_log WHERE created_at = '2026-12-31 23:30:00'").fetchone()[0]
        self.assertAlmostEqual(snap["month"], jan_row, places=12)
        self.assertAlmostEqual(snap["today"], jan_row, places=12)
        self.assertAlmostEqual(fw["month"], snap["month"], places=12)
        self.assertAlmostEqual(fw["today"], snap["today"], places=12)
        self.assertEqual(fw["month_bounds_utc"], snap["month_bounds_utc"])
        days = {r["day"] for r in acct.history_rows(self.conn)}
        self.assertEqual(days, {"2026-12-31"})  # histórico en días UTC, documentado en el informe

    def test_budget_window_survives_rollup_and_purge(self):
        local = datetime.now(MADRID)
        self.v2(ago(0, hours=1 / 60))  # un minuto: dentro del mes salvo en su primer minuto
        before = acct.readonly_budget_snapshot(self.conn, local, 1, 3)["month"]
        self.maintain()
        self.maintain()
        self.assertAlmostEqual(acct.readonly_budget_snapshot(self.conn, local, 1, 3)["month"], before, places=12)

    def test_report_recalculates_month_separately(self):
        self.legacy(0.00014, "2026-12-05 10:00:00")
        local = datetime(2026, 12, 20, 12, 0, tzinfo=MADRID)
        budget = acct.readonly_budget_snapshot(self.conn, local, 1, 3)
        rep = acct.build_cost_report(self.conn, days=30, budget=budget, now=datetime(2026, 12, 20, 11, 0,
                                     tzinfo=ZoneInfo("UTC")))
        # 4A.1: el presupuesto carga el legacy infravalorado con la tarifa verificada; lo registrado va aparte
        self.assertAlmostEqual(rep["budget"]["month_logged"], 0.00014, places=12)
        self.assertAlmostEqual(rep["budget"]["month"], (1000 * 0.30 + 100 * 2.50) / 1e6, places=12)
        self.assertAlmostEqual(rep["budget"]["month_recalc"], (1000 * 0.30 + 100 * 2.50) / 1e6, places=12)
        text = acct.render_cost_report(rep)
        self.assertIn("Mes recalculado con tarifas verificadas", text)
        self.assertIn("Histórico conservado", text)


class ReportAndReconciliationTest(HistoryBase):
    def test_cli_report_readonly_json_and_no_secrets(self):
        from tools import cost_report
        self.v2(ago(1), item="WALLAPOP:9")
        self.maintain()
        self.conn.commit()
        mtime = os.path.getmtime(self.path)
        secret = "AIzaSy-test-secret-should-not-appear"
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": secret, "OPENROUTER_API_KEY": "sk-or-secret"}), \
                redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cost_report.main(["--db", self.path, "--days", "3650"]), 0)
            self.assertEqual(cost_report.main(["--db", self.path, "--days", "3650", "--json"]), 0)
        text = out.getvalue()
        self.assertNotIn(secret, text)
        self.assertNotIn("sk-or-secret", text)
        self.assertNotIn("x-goog-api-key", text)
        self.assertIn("Por tipo de análisis", text)
        self.assertIn("Coste por anuncio", text)
        self.assertEqual(os.path.getmtime(self.path), mtime)  # solo lectura
        with self.assertRaises(sqlite3.OperationalError):
            cost_report.open_readonly(self.path).execute("CREATE TABLE x (a)")

    def test_reconciliation_is_pending_for_all_keys_and_never_touches_budget(self):
        self.v2("2026-12-09 10:00:00")
        with tempfile.TemporaryDirectory() as d:
            billing = os.path.join(d, "ai_billing.json")
            acct.add_statement(billing, {"provider": "gemini", "scope": acct.SCOPE_ALL_KEYS, "period_start": "2026-09-12",
                                         "period_end": "2026-12-10", "currency": "EUR", "gross": "11.86",
                                         "credits": "11.86", "net": "0", "source": "captura"})
            with self.assertRaises(ValueError):
                acct.add_statement(billing, {"scope": "otra", "period_start": "2026-12-01", "period_end": "2026-12-02"})
            statements = acct.load_statements(billing)
            self.assertEqual(len(statements), 1)
            local = datetime(2026, 12, 10, 12, 0, tzinfo=MADRID)
            budget_before = acct.readonly_budget_snapshot(self.conn, local, 1, 3)
            rep = acct.build_cost_report(self.conn, days=30, budget=budget_before, statements=statements)
            (rec,) = rep["reconciliation"]
            self.assertEqual(rec["status"], "pendiente")
            self.assertTrue(any("todas las claves" in r for r in rec["reasons"]))
            self.assertTrue(any("tipo de cambio" in r for r in rec["reasons"]))
            self.assertTrue(any("empiezan" in r for r in rec["reasons"]))
            self.assertIsNone(rec["statement_gross_usd"])
            self.assertEqual(acct.readonly_budget_snapshot(self.conn, local, 1, 3), budget_before)
            with_fx = acct.reconcile(statements[0], acct.history_rows(self.conn), usd_per_eur=1.05, data_since="2026-09-01")
            self.assertAlmostEqual(with_fx["statement_gross_usd"], 11.86 * 1.05, places=4)
            self.assertEqual(with_fx["status"], "pendiente")  # sigue siendo toda la cuenta
            dedicated = dict(statements[0], scope=acct.SCOPE_SNIPER_KEY, currency="USD")
            self.assertEqual(acct.reconcile(dedicated, acct.history_rows(self.conn), data_since="2026-09-01")["status"],
                             "comparable")


if __name__ == "__main__":
    unittest.main()
