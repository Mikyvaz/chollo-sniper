"""F0.3: registro por intento en el gateway (reintentos, fallos y fallbacks), atribución por anuncio, tarifa
conservada y política de presupuesto ante consumo desconocido o modelos sin tarifa."""
import io
import json
import sqlite3
import unittest
from contextlib import redirect_stdout
from unittest import mock

import _harness  # noqa: F401  (debe ir primero)

import ai_accounting as acct
import core_engine as ce

OK_JSON = '{"decision": "proceed", "reject_reason": "", "confidence": "alta"}'


def gemini_ok(prompt=1000, out=20, thoughts=0, model_version="gemini-3.5-flash-lite", finish="STOP", images=0):
    details = [{"modality": "TEXT", "tokenCount": prompt - images}]
    if images:
        details.append({"modality": "IMAGE", "tokenCount": images})
    return {"candidates": [{"finishReason": finish, "content": {"parts": [{"text": OK_JSON}]}}],
            "modelVersion": model_version,
            "usageMetadata": {"promptTokenCount": prompt, "candidatesTokenCount": out, "thoughtsTokenCount": thoughts,
                              "promptTokensDetails": details}}


def resp(payload=None, status=200, headers=None):
    r = mock.Mock()
    r.status_code = status
    r.json.return_value = payload or {}
    r.text = json.dumps(payload or {})
    r.headers = headers or {}
    return r


class GatewayAccountingBase(unittest.TestCase):
    def setUp(self):
        breaker = mock.patch.object(ce, "_MODEL_BREAKER", ce.ModelBreaker())
        breaker.start()
        self.addCleanup(breaker.stop)
        self.conn = sqlite3.connect(":memory:")
        with mock.patch("core_engine.threading.Thread"):
            ce.init_db(self.conn)
        self.n = 0

    def tearDown(self):
        self.conn.close()

    def call(self, routes, models, or_models=(), item_key="WALLAPOP:42", call_type="prescreen", images=None):
        """routes: modelo -> respuesta o excepción (o lista para varias llamadas)."""
        def fake_post(url, json=None, **_k):
            model = json["model"] if "openrouter" in url else url.split("/models/")[1].split(":")[0]
            r = routes[model]
            r = r.pop(0) if isinstance(r, list) else r
            if isinstance(r, Exception):
                raise r
            return r
        self.n += 1
        with mock.patch.object(ce, "GEMINI_API_KEY", "test-key"), \
                mock.patch.object(ce, "OPENROUTER_API_KEY", "or-key" if or_models else ""), \
                mock.patch("core_engine._AI_HTTP_SESSION.post", side_effect=fake_post), \
                redirect_stdout(io.StringIO()) as out:
            res = ce.ai_gateway_call(prompt=f"prompt {self.n} " + "x" * 300, images_b64=images,
                                     candidate_models=list(models), openrouter_models=list(or_models),
                                     conn=self.conn, platform="WALLAPOP", radar_id="switch_oled",
                                     call_type=call_type, enforce_budget=False, item_key=item_key)
        self.out = out.getvalue()
        return res

    def rows(self):
        cur = self.conn.execute("SELECT * FROM ai_cost_log ORDER BY id")
        names = [d[0] for d in cur.description]
        return [dict(zip(names, r)) for r in cur.fetchall()]


class GatewayAccountingTest(GatewayAccountingBase):
    def test_success_row_has_exact_tariff_item_and_attempt(self):
        res = self.call({"gemini-3.5-flash-lite": resp(gemini_ok(prompt=1000, out=20, images=258))},
                        ["gemini-3.5-flash-lite"], images=["QUJD"])
        self.assertEqual(res["decision"], "proceed")
        (row,) = self.rows()
        self.assertEqual(row["cost_status"], acct.COST_ESTIMATED)
        self.assertEqual(row["provider"], "gemini")
        self.assertEqual(row["model_resolved"], "gemini-3.5-flash-lite")
        self.assertEqual(row["tariff_id"], "gemini:gemini-3.5-flash-lite@2026-07-21")
        self.assertEqual((row["item_key"], row["attempt"], row["outcome"], row["http_status"]),
                         ("WALLAPOP:42", 1, "ok", 200))
        self.assertEqual((row["tokens_in"], row["tokens_img"], row["tokens_out"]), (1000, 258, 20))
        self.assertAlmostEqual(row["usd"], (1000 * 0.30 + 20 * 2.50) / 1e6, places=12)
        self.assertEqual(row["usd"], row["usd_estimated"])
        self.assertIsNotNone(row["latency_ms"])
        tariff = self.conn.execute("SELECT rates_json, source FROM ai_tariffs WHERE tariff_id = ?",
                                   (row["tariff_id"],)).fetchone()
        self.assertEqual(json.loads(tariff[0]), {"in": 0.30, "out": 2.50, "cache": 0.03})

    def test_thinking_model_row_counts_reasoning_once(self):
        self.call({"gemini-3.5-flash": resp(gemini_ok(prompt=100, out=10, thoughts=90, model_version="gemini-3.6-flash"))},
                  ["gemini-3.5-flash"], call_type="vision")
        (row,) = self.rows()
        self.assertEqual((row["tokens_out"], row["tokens_thoughts"]), (100, 90))  # salida total = 10 + 90
        self.assertEqual(row["cost_status"], acct.COST_ESTIMATED)  # resuelto a 3.6 por modelVersion
        self.assertAlmostEqual(row["usd"], (100 * 0.75 + 100 * 3.75) / 1e6, places=12)

    def test_retries_failures_and_fallback_share_request_id(self):
        routes = {
            "gemini-3.5-flash-lite": resp({"error": {"message": "quota"}}, status=429),
            "gemini-flash-lite-latest": resp({"error": "boom"}, status=503),
            "google/gemini-2.5-flash-lite": ce.std_requests.Timeout("read timeout"),
            "openai/gpt-4o-mini": resp({"choices": [{"finish_reason": "stop", "message": {"content": OK_JSON}}],
                                        "model": "openai/gpt-4o-mini",
                                        "usage": {"prompt_tokens": 120, "completion_tokens": 30, "cost": 0.0000456}}),
        }
        res = self.call(routes, ["gemini-3.5-flash-lite", "gemini-flash-lite-latest"],
                        ["google/gemini-2.5-flash-lite", "openai/gpt-4o-mini"])
        self.assertEqual(res["decision"], "proceed")
        rows = self.rows()
        self.assertEqual([r["attempt"] for r in rows], [1, 2, 3, 4])
        self.assertEqual(len({r["request_id"] for r in rows}), 1)
        self.assertEqual([r["outcome"] for r in rows], ["http_429", "http_503", "timeout", "ok"])
        self.assertEqual([r["cost_status"] for r in rows],
                         [acct.COST_UNBILLED, acct.COST_UNKNOWN, acct.COST_UNKNOWN, acct.COST_CONFIRMED])
        self.assertEqual(rows[0]["usd"], 0.0)
        self.assertGreater(rows[1]["usd"], 0.0)  # 5xx: cota conservadora al presupuesto
        self.assertGreater(rows[2]["usd"], 0.0)  # timeout: idem
        self.assertEqual(rows[3]["usd"], 0.0000456)
        self.assertEqual(rows[3]["usd_provider"], 0.0000456)
        self.assertIsNotNone(rows[3]["usd_estimated"])
        self.assertTrue(all(r["item_key"] == "WALLAPOP:42" for r in rows))

    def test_max_tokens_is_billed_and_recorded(self):
        routes = {"gemini-3.5-flash-lite": resp(gemini_ok(finish="MAX_TOKENS", out=150)),
                  "gemini-flash-lite-latest": resp(gemini_ok(model_version="gemini-3.5-flash-lite"))}
        self.call(routes, ["gemini-3.5-flash-lite", "gemini-flash-lite-latest"])
        rows = self.rows()
        self.assertEqual([r["outcome"] for r in rows], ["max_tokens", "ok"])
        self.assertEqual(rows[0]["finish_reason"], "MAX_TOKENS")
        self.assertGreater(rows[0]["usd"], 0)
        # El alias se tarifica por el modelo que devuelve la respuesta
        self.assertEqual(rows[1]["cost_status"], acct.COST_ESTIMATED)

    def test_unknown_model_is_flagged_and_warned_once(self):
        ce._warned_unverified_models.discard("gemini-x-lite")
        for _ in range(2):
            self.call({"gemini-x-lite": resp(gemini_ok(model_version="gemini-x-lite"))}, ["gemini-x-lite"])
        rows = self.rows()
        self.assertTrue(all(r["cost_status"] == acct.COST_UNVERIFIED for r in rows))
        self.assertTrue(all(r["usd_estimated"] is None and r["usd"] > 0 for r in rows))
        ce._warned_unverified_models.discard("gemini-x-lite")

    def test_unbilled_row_that_cannot_be_written_does_not_pause_ai(self):
        failed_before = set(ce._ai_accounting_failed)
        broken = sqlite3.connect(":memory:")  # sin tabla ai_cost_log
        with redirect_stdout(io.StringIO()):
            ce.log_ai_cost(broken, "W", "r", "gemini-3.5-flash-lite", "prescreen", 0, 0,
                           price=acct.unbilled_price("HTTP 429"))
        self.assertEqual(ce._ai_accounting_failed, failed_before)
        broken.close()

    def test_budget_counts_unknown_bound_but_not_unbilled(self):
        routes = {"gemini-3.5-flash-lite": resp({}, status=429),
                  "gemini-flash-lite-latest": resp({}, status=500)}
        self.call(routes, ["gemini-3.5-flash-lite", "gemini-flash-lite-latest"])
        rows = self.rows()
        self.assertAlmostEqual(ce.get_month_ai_cost(self.conn, refresh=True), rows[1]["usd"], places=12)


class ItemAttributionTest(GatewayAccountingBase):
    def test_prescreen_and_vision_pass_item_key(self):
        target = {"id": "switch_oled", "name": "Switch OLED"}
        with mock.patch.object(ce, "GEMINI_API_KEY", "k"), mock.patch.object(ce, "OPENROUTER_API_KEY", ""), \
                mock.patch("core_engine._AI_HTTP_SESSION.post", return_value=resp(gemini_ok())), \
                redirect_stdout(io.StringIO()):
            ce.prescreen_item_text("VINTED", "Switch OLED", "como nueva", 150.0, 160.0, target, conn=self.conn,
                                   item_key="VINTED:777")
        self.assertEqual(self.conn.execute("SELECT item_key, call_type FROM ai_cost_log").fetchall(),
                         [("VINTED:777", "prescreen")])
        with mock.patch.object(ce, "GEMINI_API_KEY", "k"), \
                mock.patch.object(ce, "ai_gateway_call", return_value=None) as gw, redirect_stdout(io.StringIO()):
            ce.analyze_and_generate_kit("VINTED", "Switch OLED", "desc", 150.0, 160.0, False, target,
                                        conn=self.conn, raw_images=[], item_key="VINTED:777")
        self.assertEqual(gw.call_args.kwargs["item_key"], "VINTED:777")

    def test_vision_rows_have_item_key_and_join_with_evaluations(self):
        """6C.4: las filas «vision» y «vision_retry» llevan `item_key`. Es «PLATAFORMA:id»: cruzarlo con
        `radar_evaluations.item_id` (sin plataforma) da 0 filas y parece que falta."""
        target = {"id": "switch_oled", "name": "Switch OLED"}
        with mock.patch.object(ce, "GEMINI_API_KEY", "k"), mock.patch.object(ce, "OPENROUTER_API_KEY", ""), \
                mock.patch("core_engine._AI_HTTP_SESSION.post", side_effect=lambda *a, **k: resp(gemini_ok())), \
                redirect_stdout(io.StringIO()):
            for i, call_type in enumerate(("vision", "vision_retry")):
                ce.analyze_and_generate_kit("WALLAPOP", "Switch OLED", f"desc {i}", 150.0, 160.0, False, target,
                                            conn=self.conn, raw_images=[b"x" * (i + 1)], call_type=call_type,
                                            item_key="WALLAPOP:777")
        rows = self.conn.execute("SELECT call_type, item_key FROM ai_cost_log ORDER BY id").fetchall()
        self.assertEqual(set(rows), {("vision", "WALLAPOP:777"), ("vision_retry", "WALLAPOP:777")})
        self.conn.execute("CREATE TEMP TABLE ev (platform TEXT, item_id TEXT)")
        self.conn.execute("INSERT INTO ev VALUES ('WALLAPOP', '777')")
        join = "SELECT COUNT(*) FROM ai_cost_log l JOIN ev e ON l.item_key = "
        self.assertEqual(self.conn.execute(join + "e.item_id").fetchone()[0], 0)
        self.assertEqual(self.conn.execute(join + "e.platform || ':' || e.item_id").fetchone()[0], len(rows))

    def test_cost_per_item_sums_all_attempts(self):
        self.call({"gemini-3.5-flash-lite": resp(gemini_ok(prompt=1000))}, ["gemini-3.5-flash-lite"], item_key="A:1")
        self.call({"gemini-3.5-flash-lite": [resp({}, status=503), resp(gemini_ok(prompt=2000))],
                   "gemini-flash-lite-latest": resp(gemini_ok(prompt=2000))},
                  ["gemini-3.5-flash-lite", "gemini-flash-lite-latest"], item_key="A:2", call_type="vision")
        rep = acct.item_costs(self.conn, "2000-01-01 00:00:00")
        by_item = {r["item_key"]: r for r in rep["top"]}
        self.assertEqual(set(by_item), {"A:1", "A:2"})
        self.assertEqual(by_item["A:2"]["attempts"], 2)
        expected = sum(r["usd"] for r in self.rows() if r["item_key"] == "A:2")
        self.assertAlmostEqual(by_item["A:2"]["usd"], expected, places=12)
        self.assertEqual(rep["rows_with_item"], rep["rows_total"])

    def test_scanners_pass_item_key_at_every_paid_call_site(self):
        import os
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        for name, plat in (("sniper.py", "WALLAPOP"), ("vinted_sniper.py", "VINTED")):
            with open(os.path.join(root, "app", name), encoding="utf-8") as f:
                src = f.read()
            calls = src.count("prescreen_item_text(\n") + src.count("analyze_and_generate_kit(\n")
            self.assertEqual(calls, 3, name)  # Puerta 1, visión y reintento visual
            self.assertEqual(src.count(f'item_key=f"{plat}:{{item_id}}"'), calls, name)


if __name__ == "__main__":
    unittest.main()
