"""F0.2: conservar lo útil antes de las purgas (coste diario, veredictos de visión, decisiones de Puerta 1).

Cubre reinicios (migración repetida), mantenimiento repetido sin duplicar importes, fallo a mitad de la
transacción (no se agrega ni se purga nada), pérdida de la marca de agregación, el comando /purgar_vistas y
la anonimización del texto conservado.
"""
import json
import os
import sqlite3
import tempfile
import unittest
from unittest import mock

import _harness  # noqa: F401  (debe ir primero)

import core_engine as ce
import text_rules as tr

VEC = [0.1] * 64


class RetentionBase(unittest.TestCase):
    def setUp(self):
        fd, self.path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        self.conn = sqlite3.connect(self.path)
        with mock.patch("core_engine.threading.Thread"):
            ce.init_db(self.conn)

    def tearDown(self):
        self.conn.close()
        for suffix in ("", "-wal", "-shm"):
            if os.path.exists(self.path + suffix):
                os.unlink(self.path + suffix)

    def q(self, sql, params=()):
        return self.conn.execute(sql, params).fetchall()

    def cost(self, usd, age, model="gemini-3.5-flash-lite", call_type="prescreen", radar="new_3ds_family"):
        self.conn.execute(
            "INSERT INTO ai_cost_log (platform, radar_id, model, call_type, tokens_in, tokens_out, usd, tokens_img, created_at)"
            " VALUES ('VINTED', ?, ?, ?, 100, 10, ?, 5, datetime('now', ?))",
            (radar, model, call_type, usd, age),
        )
        self.conn.commit()


class AiCostRollupTest(RetentionBase):
    def seed(self):
        for usd, age in ((0.0011, "-70 days"), (0.0022, "-70 days"), (0.0033, "-65 days"),
                         (0.0044, "-10 days"), (0.0055, "-1 hours")):
            self.cost(usd, age)
        self.cost(0.0123, "-65 days", model="gemini-3.5-flash", call_type="vision")

    def daily_total(self):
        return round(self.q("SELECT COALESCE(SUM(usd), 0) FROM ai_cost_daily")[0][0], 6)

    def test_restart_migration_is_idempotent(self):
        with mock.patch("core_engine.threading.Thread"):
            ce.init_db(self.conn)
            ce.init_db(self.conn)
        ce.ensure_learning_tables(self.conn)
        tables = {r[0] for r in self.q("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertTrue({"ai_cost_daily", "vision_verdicts", "prescreen_decisions"} <= tables)
        cols = [r[1] for r in self.q("PRAGMA table_info(ai_cost_log)")]
        self.assertEqual(cols.count("rolled_up"), 1)

    def test_purged_cost_is_kept_to_the_cent(self):
        self.seed()
        purged_expected = round(0.0011 + 0.0022 + 0.0033 + 0.0123, 6)
        res = ce.run_db_maintenance(self.conn)
        self.assertIsNotNone(res)
        self.assertEqual(res["deleted"]["ai_cost_log"], 4)
        old_days = round(self.q(
            "SELECT SUM(usd) FROM ai_cost_daily WHERE day < date('now', '-60 days')")[0][0], 6)
        self.assertEqual(old_days, purged_expected)
        # Todo lo registrado queda sumado; en ai_cost_log siguen las filas de menos de 60 días
        self.assertEqual(self.daily_total(), round(purged_expected + 0.0044 + 0.0055, 6))
        self.assertEqual(self.q("SELECT COUNT(*) FROM ai_cost_log")[0][0], 2)
        row = self.q("SELECT calls, tokens_in, tokens_out, tokens_img FROM ai_cost_daily "
                     "WHERE day = date('now', '-70 days')")[0]
        self.assertEqual(row, (2, 200, 20, 10))

    def test_repeated_maintenance_does_not_duplicate(self):
        self.seed()
        ce.run_db_maintenance(self.conn)
        total, rows = self.daily_total(), self.q("SELECT COUNT(*) FROM ai_cost_daily")[0][0]
        for _ in range(3):
            ce.run_db_maintenance(self.conn)
        self.assertEqual(self.daily_total(), total)
        self.assertEqual(self.q("SELECT COUNT(*) FROM ai_cost_daily")[0][0], rows)

    def test_new_and_late_rows_added_exactly_once(self):
        self.seed()
        ce.run_db_maintenance(self.conn)
        total = self.daily_total()
        self.cost(0.0100, "-70 days")  # llega tarde, con fecha antigua
        self.cost(0.0200, "-1 minutes")
        ce.run_db_maintenance(self.conn)
        ce.run_db_maintenance(self.conn)
        self.assertEqual(self.daily_total(), round(total + 0.0300, 6))
        self.assertEqual(self.q("SELECT COUNT(*) FROM ai_cost_log WHERE created_at < datetime('now', '-60 days')")[0][0], 0)

    def test_failure_mid_transaction_changes_nothing(self):
        self.seed()
        before = self.q("SELECT COUNT(*) FROM ai_cost_log")[0][0]

        def purge_then_fail(c):
            c.execute("DELETE FROM ai_cost_log")
            raise sqlite3.OperationalError("disk I/O error simulado")

        with mock.patch.object(ce, "_purge_expired", side_effect=purge_then_fail):
            self.assertIsNone(ce.run_db_maintenance(self.conn))
        self.assertEqual(self.q("SELECT COUNT(*) FROM ai_cost_log")[0][0], before)
        self.assertEqual(self.daily_total(), 0)
        self.assertEqual(self.q("SELECT COUNT(*) FROM ai_cost_log WHERE rolled_up = 1")[0][0], 0)
        # El siguiente mantenimiento lo hace bien y una sola vez
        ce.run_db_maintenance(self.conn)
        self.assertEqual(self.daily_total(), round(0.0011 + 0.0022 + 0.0033 + 0.0123 + 0.0044 + 0.0055, 6))

    def test_failure_in_rollup_purges_nothing(self):
        self.seed()
        with mock.patch.object(ce, "_rollup_ai_cost_daily", side_effect=sqlite3.OperationalError("fallo")):
            self.assertIsNone(ce.run_db_maintenance(self.conn))
        self.assertEqual(self.q("SELECT COUNT(*) FROM ai_cost_log")[0][0], 6)

    def test_unrolled_rows_never_purged(self):
        """Una fila que no se ha sumado a ai_cost_daily no se purga aunque tenga más de 60 días."""
        self.seed()
        with mock.patch.object(ce, "_rollup_ai_cost_daily", return_value=0):
            ce.run_db_maintenance(self.conn)
        self.assertEqual(self.q("SELECT COUNT(*) FROM ai_cost_log")[0][0], 6)


class VisionVerdictsTest(RetentionBase):
    VERDICT = {
        "is_valid_deal": False, "reject_reason": "Pantalla rota, llamar al 612 345 678",
        "identified_model": "Nintendo Switch OLED", "visual_confidence": "alta",
        "has_defect_or_missing_parts": True, "includes_original_box": False,
        "bundled_games_queries": ["Mario Kart 8 Deluxe", "Funda Nintendo Switch"],
        "bundled_skipped": [{"query": "Funda Nintendo Switch", "reason": "generic_query"}],
        "haggle_message": "mensaje largo que no debe conservarse",
    }

    def test_live_write_anonymized_minimal(self):
        title = "Switch OLED blanca, escríbeme a juan.perez@mail.com o al 612345678 @juanp"
        ok = ce.save_item_embedding(self.conn, "VINTED:111", "switch_oled", precomputed_vec=VEC,
                                    verdict_json=json.dumps(self.VERDICT), title=title, price=180, seller_id="vend-99")
        self.assertTrue(ok)
        rows = self.q("SELECT * FROM vision_verdicts")
        self.assertEqual(len(rows), 1)
        cols = [r[1] for r in self.q("PRAGMA table_info(vision_verdicts)")]
        rec = dict(zip(cols, rows[0]))
        self.assertNotIn("seller_id", cols)
        self.assertNotIn("verdict_json", cols)
        self.assertNotIn("juan", rec["title_anon"])
        self.assertNotIn("612345678", rec["title_anon"])
        self.assertNotIn("612 345 678", rec["reject_reason"])
        self.assertEqual(rec["reject_class"], "defect_or_parts")
        self.assertEqual(rec["stage"], "vision")
        self.assertEqual(rec["platform"], "VINTED")
        self.assertEqual(json.loads(rec["bundled_skipped_json"])[0]["reason"], "generic_query")
        self.assertNotIn("haggle", json.dumps(rec))
        feats = json.loads(rec["features_json"])
        self.assertEqual(feats["v"], tr.LEARNING_FEATURES_VERSION)
        self.assertEqual(rec["features_version"], tr.LEARNING_FEATURES_VERSION)
        # El barrido del mantenimiento reconoce el ya conservado (misma marca de tiempo)
        created = self.q("SELECT created_at FROM item_embeddings")[0][0]
        self.assertEqual(created, rec["created_at"])
        ce.run_db_maintenance(self.conn)
        self.assertEqual(self.q("SELECT COUNT(*) FROM vision_verdicts")[0][0], 1)

    def test_alert_verdict_kept_as_separate_stage(self):
        ce.save_item_embedding(self.conn, "WALLAPOP:5", "new_3ds_family", precomputed_vec=VEC,
                               verdict_json=json.dumps({"is_valid_deal": True}), title="New 3DS XL", price=90)
        final = {"is_valid_deal": True, "deal_type": "direct_chollo", "cex_cash_net": 12.5, "deal_tier": "3"}
        with mock.patch("core_engine.datetime") as dt:
            dt.now.return_value.strftime.return_value = "2099-01-01 00:00:00"
            ce.save_item_embedding(self.conn, "WALLAPOP:5", "new_3ds_family", precomputed_vec=VEC,
                                   verdict_json=json.dumps(final), title="New 3DS XL", price=90)
        stages = sorted(r[0] for r in self.q("SELECT stage FROM vision_verdicts WHERE item_key='WALLAPOP:5'"))
        self.assertEqual(stages, ["alert", "vision"])

    def test_vision_and_alert_in_the_same_second(self):
        with mock.patch("core_engine.datetime") as dt:
            dt.now.return_value.strftime.return_value = "2099-01-01 00:00:00"
            ce.save_item_embedding(self.conn, "VINTED:6", "switch_oled", precomputed_vec=VEC,
                                   verdict_json=json.dumps({"is_valid_deal": True}), title="Switch OLED", price=150)
            ce.save_item_embedding(self.conn, "VINTED:6", "switch_oled", precomputed_vec=VEC,
                                   verdict_json=json.dumps({"is_valid_deal": True, "cex_cash_net": 30.0}),
                                   title="Switch OLED", price=150)
        stages = sorted(r[0] for r in self.q("SELECT stage FROM vision_verdicts WHERE item_key='VINTED:6'"))
        self.assertEqual(stages, ["alert", "vision"])
        ce.run_db_maintenance(self.conn)
        self.assertEqual(self.q("SELECT COUNT(*) FROM vision_verdicts WHERE item_key='VINTED:6'")[0][0], 2)

    def test_old_verdicts_copied_before_purge(self):
        self.conn.execute(
            "INSERT INTO item_embeddings (item_key, radar_id, embedding, model, verdict_json, title, price, seller_id, created_at)"
            " VALUES ('VINTED:9', 'switch_oled', x'00', 'v', ?, 'Switch OLED', 150, 's1', datetime('now', '-40 days'))",
            (json.dumps({"is_valid_deal": True, "identified_model": "Switch OLED"}),),
        )
        self.conn.execute(
            "INSERT INTO item_embeddings (item_key, radar_id, embedding, model, verdict_json, title, price, seller_id, created_at)"
            " VALUES ('VINTED:10', 'switch_oled', x'00', 'v', '', 'sin veredicto', 150, 's1', datetime('now', '-40 days'))"
        )
        self.conn.commit()
        res = ce.run_db_maintenance(self.conn)
        self.assertEqual(res["preserved"]["vision_verdicts"], 1)
        self.assertEqual(self.q("SELECT COUNT(*) FROM item_embeddings")[0][0], 0)
        self.assertEqual(self.q("SELECT item_key FROM vision_verdicts"), [("VINTED:9",)])

    def test_purgar_vistas_preserves_learning_history(self):
        import bot

        self.conn.execute(
            "INSERT INTO item_embeddings (item_key, radar_id, embedding, model, verdict_json, title, price, seller_id)"
            " VALUES ('WALLAPOP:77', 'ps_vita', x'00', 'v', ?, 'PS Vita 2000', 80, 's')",
            (json.dumps({"is_valid_deal": False, "reject_reason": "Es un juego suelto"}),),
        )
        self.cost(0.5, "-3 days")
        self.conn.commit()
        with mock.patch.object(bot, "get_db", side_effect=lambda: sqlite3.connect(self.path)):
            out = bot._run_purgar_vistas(24)
        self.assertEqual(out["item_embeddings"], 1)
        self.assertEqual(self.q("SELECT item_key, reject_class FROM vision_verdicts"),
                         [("WALLAPOP:77", "loose_game_or_accessory")])
        self.assertEqual(round(self.q("SELECT SUM(usd) FROM ai_cost_daily")[0][0], 6), 0.5)


class PrescreenDecisionsTest(RetentionBase):
    TARGET = {"id": "new_3ds_family", "name": "New 3DS"}

    def call(self, **gateway):
        with mock.patch.object(ce, "GEMINI_API_KEY", "x"), mock.patch.object(ce, "ai_gateway_call", **gateway):
            return ce.prescreen_item_text("vinted", "Mario Kart 7 3DS, llama al 699 111 222", "Solo el juego, sin caja",
                                          15.0, 18.0, self.TARGET, conn=self.conn)

    def test_decision_recorded_with_anonymized_text_and_features(self):
        decision = self.call(return_value={"decision": "reject", "reject_reason": "Es un juego suelto", "confidence": "alta"})
        self.assertEqual(decision[0], "reject")
        cols = [r[1] for r in self.q("PRAGMA table_info(prescreen_decisions)")]
        rows = [dict(zip(cols, r)) for r in self.q("SELECT * FROM prescreen_decisions")]
        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertEqual((r["platform"], r["radar_id"], r["decision"]), ("VINTED", "new_3ds_family", "reject"))
        self.assertEqual(r["reason_class"], "loose_game_or_accessory")
        self.assertNotIn("699", r["title_anon"])
        feats = json.loads(r["features_json"])
        self.assertIn("no_box", feats["desc_flags"])
        self.assertEqual(feats["title_class"], tr.classify_console_listing("Mario Kart 7 3DS, llama al 699 111 222",
                                                                           "new_3ds_family"))

    def test_cache_hit_does_not_duplicate(self):
        self.call(return_value={"decision": "proceed", "reject_reason": "", "confidence": "alta"})
        self.call(return_value={"decision": "proceed", "reject_reason": "", "confidence": "alta"})
        self.assertEqual(self.q("SELECT COUNT(*) FROM prescreen_decisions")[0][0], 1)

    def test_live_decision_not_backfilled_again(self):
        self.call(return_value={"decision": "reject", "reject_reason": "Es un juego suelto", "confidence": "alta"})
        ce.run_db_maintenance(self.conn)
        ce.run_db_maintenance(self.conn)
        self.assertEqual(self.q("SELECT COUNT(*) FROM prescreen_decisions")[0][0], 1)

    def test_old_cache_rows_backfilled_before_purge(self):
        self.conn.execute("INSERT INTO ai_prescreen_cache (cache_key, decision, reject_reason, confidence, evaluated_at)"
                          " VALUES ('k-old', 'reject', 'Mando suelto, no consola', 'alta', datetime('now', '-8 days'))")
        self.conn.execute("INSERT INTO ai_prescreen_cache (cache_key, decision, reject_reason, confidence, evaluated_at)"
                          " VALUES ('k-new', 'proceed', '', 'media', datetime('now', '-1 days'))")
        self.conn.commit()
        res = ce.run_db_maintenance(self.conn)
        self.assertEqual(res["preserved"]["prescreen_backfill"], 2)
        self.assertEqual(self.q("SELECT cache_key FROM ai_prescreen_cache"), [("k-new",)])
        rows = self.q("SELECT cache_key, decision, reason_class, features_version FROM prescreen_decisions ORDER BY cache_key")
        self.assertEqual(rows, [("k-new", "proceed", "", None), ("k-old", "reject", "loose_game_or_accessory", None)])
        ce.run_db_maintenance(self.conn)
        self.assertEqual(self.q("SELECT COUNT(*) FROM prescreen_decisions")[0][0], 2)

    def test_fail_open_is_neither_cached_nor_recorded(self):
        decision = self.call(side_effect=RuntimeError("cuota"))
        self.assertEqual(decision[0], "proceed")
        self.assertEqual(self.q("SELECT COUNT(*) FROM prescreen_decisions")[0][0], 0)
        self.assertEqual(self.q("SELECT COUNT(*) FROM ai_prescreen_cache")[0][0], 0)


class AnonymizationTest(unittest.TestCase):
    def test_contact_data_removed(self):
        t = tr.anonymize_listing_text("PSP 3000 + 5 juegos. Whatsapp +34 612 34 56 78, mail a@b.es, web www.x.com @user1")
        for bad in ("612", "a@b.es", "www.x.com", "@user1"):
            self.assertNotIn(bad, t)
        self.assertIn("PSP 3000 + 5 juegos", t)

    def test_model_numbers_survive(self):
        self.assertEqual(tr.anonymize_listing_text("New 3DS XL RED-001 2015 128GB"), "New 3DS XL RED-001 2015 128GB")

    def test_truncated(self):
        self.assertEqual(len(tr.anonymize_listing_text("x" * 500)), 140)

    def test_reason_class(self):
        self.assertEqual(tr.reason_class("Accesorio suelto, no consola"), "loose_game_or_accessory")
        self.assertEqual(tr.reason_class(""), "")


if __name__ == "__main__":
    unittest.main()
