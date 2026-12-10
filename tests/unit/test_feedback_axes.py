"""F0.4: feedback en tres ejes con valores desconocidos, acciones rápidas, compatibilidad con calificaciones y
llamadas antiguas, historial de revisiones, características anonimizadas del momento de la alerta y estadísticas."""
import csv
import io
import json
import sqlite3
import unittest
from contextlib import redirect_stdout
from unittest import mock

import _harness  # noqa: F401  (debe ir primero)

import core_engine as ce

CTX = {"seller": {"name": "Pepe Vendedor", "rating": 4.8, "reviews": 31, "age_days": 400},
       "ai": {"visual_confidence": "alta", "deal_tier": 2, "model_used": "gemini-3.5-flash-lite"},
       "fraud_banner": "", "pipeline_version": "2026.11.17-v1", "pipeline_ms": {"total": 5400}}


class FeedbackBase(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:", check_same_thread=False)  # el bot usa la BD desde un hilo
        with mock.patch("core_engine.threading.Thread"), redirect_stdout(io.StringIO()):
            ce.init_db(self.conn)
        for deal_id, item, radar in (("WAL_1", "1", "switch_oled"), ("WAL_2", "2", "switch_oled"),
                                     ("VIN_3", "3", "psp_consoles")):
            plat = "VINTED" if deal_id.startswith("VIN") else "WALLAPOP"
            self.conn.execute(
                "INSERT INTO deals (deal_id, platform, item_id, title, identified_model, price, net_profit, item_url,"
                " radar_id, radar_name, alert_context_json, cex_cash) VALUES (?, ?, ?, ?, 'Switch OLED', 150, 40, ?, ?, ?, ?, 120)",
                (deal_id, plat, item, "Switch OLED llamar 612345678 pepe@example.com", f"https://es.wallapop.com/item/{item}",
                 radar, radar, json.dumps(CTX)))
        self.conn.commit()

    def tearDown(self):
        self.conn.close()


class FeedbackAxesTest(FeedbackBase):
    def test_legacy_call_signature_still_works(self):
        deal, fid = ce.save_alert_feedback(self.conn, "WAL_1", "good", ["good_price"], "nota")
        row = self.conn.execute("SELECT verdict, reasons, identification_ok, opportunity_real, on_time, label_source,"
                                " revision FROM alert_feedback WHERE id = ?", (fid,)).fetchone()
        self.assertEqual(row, ("good", "good_price", None, None, None, "verdict_only", 1))

    def test_quick_action_sets_verdict_axes_and_revisions(self):
        ce.save_alert_feedback(self.conn, "WAL_1", quick_action="good_deal")
        _deal, fid = ce.save_alert_feedback(self.conn, "WAL_1", quick_action="good_late", reasons=["already_sold"])
        row = self.conn.execute("SELECT verdict, identification_ok, opportunity_real, on_time, quick_action, revision,"
                                " item_key FROM alert_feedback WHERE id = ?", (fid,)).fetchone()
        self.assertEqual(row, ("good", "yes", "yes", "no", "good_late", 2, "WALLAPOP:1"))
        latest = ce.get_latest_feedback(self.conn, "WAL_1")
        self.assertEqual(latest["quick_action"], "good_late")
        self.assertEqual(latest["axes"], {"identification_ok": "yes", "opportunity_real": "yes", "on_time": "no"})
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM alert_feedback WHERE deal_id='WAL_1'").fetchone()[0], 2)

    def test_error_actions_keep_unknown_dimensions(self):
        ce.save_alert_feedback(self.conn, "WAL_2", quick_action="wrong_valuation", reasons=["bundle_wrong", "cex_wrong"])
        ce.save_alert_feedback(self.conn, "VIN_3", quick_action="suspicious", reasons=["evidence_insufficient"])
        rows = dict((r[0], r[1:]) for r in self.conn.execute(
            "SELECT deal_id, verdict, identification_ok, opportunity_real, on_time, reasons FROM alert_feedback"))
        self.assertEqual(rows["WAL_2"], ("bad", "no", "unknown", "unknown", "bundle_wrong,cex_wrong"))
        self.assertEqual(rows["VIN_3"], ("risky", "unknown", "unknown", "unknown", "evidence_insufficient"))

    def test_explicit_axes_override_and_validation(self):
        ce.save_alert_feedback(self.conn, "WAL_1", quick_action="good_deal", axes={"on_time": "unknown"})
        self.assertEqual(ce.get_latest_feedback(self.conn, "WAL_1")["axes"]["on_time"], "unknown")
        with self.assertRaises(ValueError):
            ce.save_alert_feedback(self.conn, "WAL_1", "good", axes={"on_time": "quizá"})
        with self.assertRaises(ValueError):
            ce.save_alert_feedback(self.conn, "WAL_1", quick_action="inventada")
        with self.assertRaises(ValueError):
            ce.save_alert_feedback(self.conn, "WAL_1")  # sin veredicto ni acción

    def test_features_are_anonymized_minimal_and_versioned(self):
        with redirect_stdout(io.StringIO()):
            ce.log_ai_cost(self.conn, "WALLAPOP", "switch_oled", "gemini-3.5-flash-lite", "vision", 100, 10,
                           item_key="WALLAPOP:1", model_resolved="gemini-3.5-flash-lite")
        ce.save_alert_feedback(self.conn, "WAL_1", quick_action="good_deal")
        feats_raw, version = self.conn.execute("SELECT features_json, features_version FROM alert_feedback").fetchone()
        feats = json.loads(feats_raw)
        self.assertEqual(version, ce.FEEDBACK_FEATURES_VERSION)
        self.assertEqual(feats["pipeline_version"], "2026.11.17-v1")  # la del momento de la alerta, no la actual
        self.assertEqual(feats["ai_models"], ["gemini-3.5-flash-lite"])
        self.assertEqual(feats["seller"], {"rating": 4.8, "reviews": 31, "age_days": 400})
        for forbidden in ("Pepe", "612345678", "pepe@example.com", "https://", "item_url"):
            self.assertNotIn(forbidden, feats_raw)
        self.assertEqual(feats["price"], 150.0)
        self.assertIn("minutes_since_alert", feats)


class LegacyCompatibilityTest(unittest.TestCase):
    def test_old_rows_survive_migration_untouched_and_are_not_relabelled(self):
        conn = sqlite3.connect(":memory:")
        conn.execute("""CREATE TABLE alert_feedback (id INTEGER PRIMARY KEY AUTOINCREMENT, deal_id TEXT NOT NULL,
                        verdict TEXT NOT NULL, reasons TEXT DEFAULT '', note TEXT DEFAULT '', platform TEXT,
                        radar_id TEXT, price REAL, net_profit REAL, deal_type TEXT, minutes_since_alert REAL,
                        snapshot_json TEXT DEFAULT '', source TEXT DEFAULT 'discord',
                        created_at DATETIME DEFAULT CURRENT_TIMESTAMP)""")
        conn.execute("INSERT INTO alert_feedback (deal_id, verdict, reasons) VALUES ('OLD_1', 'good', 'already_sold')")
        conn.execute("INSERT INTO alert_feedback (deal_id, verdict, reasons) VALUES ('OLD_2', 'bad', 'wrong_model')")
        conn.commit()
        before = conn.execute("SELECT id, deal_id, verdict, reasons, note, created_at FROM alert_feedback").fetchall()
        with mock.patch("core_engine.threading.Thread"), redirect_stdout(io.StringIO()):
            ce.init_db(conn)
            ce.init_db(conn)
        after = conn.execute("SELECT id, deal_id, verdict, reasons, note, created_at FROM alert_feedback").fetchall()
        self.assertEqual(before, after)
        axes = conn.execute("SELECT identification_ok, opportunity_real, on_time, label_source FROM alert_feedback").fetchall()
        self.assertEqual(axes, [(None, None, None, None)] * 2)
        s = ce.get_feedback_summary(conn)
        self.assertEqual((s["legacy_rated"], s["axes_rated"]), (2, 0))
        self.assertEqual(s["axes"]["identification_ok"], {"yes": 0, "no": 0, "unknown": 0})  # 'good' no se convierte
        self.assertIsNone(s["identification_ok_rate"])
        self.assertEqual(ce.get_latest_feedback(conn, "OLD_1")["axes"]["on_time"], None)
        conn.close()


class FeedbackStatsTest(FeedbackBase):
    def test_summary_coverage_errors_opportunity_and_speed(self):
        self.conn.execute("CREATE TABLE IF NOT EXISTS alert_outcomes (deal_id TEXT PRIMARY KEY, alert_delay_min REAL)")
        self.conn.execute("INSERT INTO alert_outcomes (deal_id, alert_delay_min) VALUES ('WAL_1', 4), ('WAL_2', 30)")
        self.conn.execute("INSERT INTO alert_feedback (deal_id, verdict) VALUES ('VIN_3', 'good')")  # legacy
        ce.save_alert_feedback(self.conn, "WAL_1", quick_action="good_deal")
        ce.save_alert_feedback(self.conn, "WAL_2", quick_action="good_late")
        ce.save_alert_feedback(self.conn, "WAL_2", quick_action="wrong_valuation", reasons=["wrong_model"])  # la última manda
        s = ce.get_feedback_summary(self.conn)
        self.assertEqual((s["rated"], s["axes_rated"], s["legacy_rated"]), (3, 2, 1))
        self.assertEqual(s["identification_ok_rate"], 0.5)
        self.assertEqual(s["opportunity_real_rate"], 1.0)  # 'unknown' fuera
        self.assertEqual(s["on_time_rate"], 1.0)
        self.assertEqual(s["identification_error_reasons"], {"wrong_model": 1})
        self.assertEqual(s["median_alert_delay_min"]["yes"], 4.0)
        self.assertEqual(s["coverage_by_radar"]["switch_oled"], {"rated": 2, "alerts": 2, "pct": 100.0})
        self.assertEqual(s["coverage_by_radar"]["psp_consoles"]["rated"], 1)

    def test_csv_export_keeps_old_columns_and_adds_axes(self):
        self.conn.execute("INSERT INTO alert_feedback (deal_id, verdict) VALUES ('VIN_3', 'risky')")
        ce.save_alert_feedback(self.conn, "WAL_1", quick_action="good_late")
        rows = list(csv.reader(io.StringIO(ce.export_feedback_csv(self.conn)), delimiter=";"))
        header = rows[0]
        self.assertEqual(header[:18][-1], "url")  # columnas antiguas en el mismo orden
        self.assertEqual(header[18:], ["identificacion_ok", "oportunidad_real", "a_tiempo", "accion_rapida",
                                       "origen_etiqueta", "revision"])
        self.assertEqual(rows[1][18:22], ["", "", "", ""])
        self.assertEqual(rows[1][22], "legacy")
        self.assertEqual(rows[2][18:23], ["yes", "yes", "no", "good_late", "quick"])

    def test_quick_actions_map_to_valid_legacy_verdicts_and_reasons(self):
        for code, qa in ce.FEEDBACK_QUICK_ACTIONS.items():
            self.assertIn(qa["verdict"], ce.FEEDBACK_VERDICTS, code)
            self.assertEqual(set(qa["axes"]), set(ce.FEEDBACK_AXES), code)
            for r in qa["reason_choices"]:
                self.assertIn(r, ce.FEEDBACK_REASON_LABELS, code)
            self.assertLessEqual(len(qa["reason_choices"]), 25)
        self.assertLessEqual(len(ce.FEEDBACK_REASONS), 25)  # menú clásico de Discord


class BotFeedbackFlowTest(FeedbackBase):
    def test_bot_saves_quick_action_through_db_call_and_renders_stats(self):
        import asyncio
        import bot
        conn = self.conn

        class _NoClose:
            def __getattr__(self, name):
                return getattr(conn, name)

            def close(self):
                pass
        with mock.patch.object(bot, "get_db", return_value=_NoClose()):
            asyncio.run(bot.db_call(ce.save_alert_feedback, "WAL_1", None, ["wrong_model"], "",
                                    quick_action="wrong_valuation"))
            asyncio.run(bot.db_call(ce.save_alert_feedback, "WAL_2", "good", [], "nota"))  # flujo clásico
        rows = conn.execute("SELECT deal_id, verdict, quick_action, label_source FROM alert_feedback ORDER BY id").fetchall()
        self.assertEqual(rows, [("WAL_1", "bad", "wrong_valuation", "quick"), ("WAL_2", "good", None, "verdict_only")])
        done = bot._feedback_done_text({"title": "Switch"}, "bad", ["wrong_model"], "", "wrong_valuation")
        self.assertIn("Valoración incorrecta", done)
        self.assertIn("no sé", done)
        lines = "\n".join(bot._feedback_axes_lines(ce.get_feedback_summary(conn)))
        self.assertIn("Identificación/valoración correcta: **0%**", lines)
        self.assertIn("Cobertura por radar", lines)


if __name__ == "__main__":
    unittest.main()
