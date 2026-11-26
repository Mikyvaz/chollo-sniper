"""T1.13: Puerta 2 con salida mínima y telemetría de tokens por modalidad."""
import io
import json
import sqlite3
import unittest
from contextlib import redirect_stdout
from unittest import mock

import _harness  # noqa: F401  (debe ir primero)
import core_engine as ce

TARGET = {"id": "switch_std_lite", "name": "Switch", "mode": "resale"}


def _capture_prompt(platform="WALLAPOP", mode="resale"):
    seen = {}

    def fake_gateway(**kw):
        seen.update(kw)
        return {"is_valid_deal": False, "reject_reason": "x"}

    t = dict(TARGET, mode=mode)
    with mock.patch.object(ce, "GEMINI_API_KEY", "test-key"), \
            mock.patch.object(ce, "ai_gateway_call", side_effect=fake_gateway), \
            redirect_stdout(io.StringIO()):
        ce.analyze_and_generate_kit(platform, "Switch OLED completa", "buen estado", 90.0, 90.0,
                                    False, t, conn=None)
    return seen


class TestVisionPrompt(unittest.TestCase):
    def test_prompt_has_minimal_output_instruction(self):
        p = _capture_prompt()["prompt"]
        self.assertIn("Si is_valid_deal=false, rellena solo is_valid_deal", p)
        self.assertIn("15 palabras como máximo", p)
        self.assertIn("visual_notes: 25 palabras como máximo", p)

    def test_fast_buy_message_not_requested(self):
        for mode in ("resale", "personal"):
            p = _capture_prompt(mode=mode)["prompt"]
            self.assertNotIn("fast_buy_message", p, mode)

    def test_personal_inspection_uses_each_radars_guide(self):
        targets = {t["id"]: t for t in ce.load_config()["targets"]}
        for tid, criterion in (("hdd_server_storage", "SMART en Riesgo"), ("personal_gpus", "6 GB confirmados")):
            with self.subTest(radar=tid), mock.patch.dict(TARGET, targets[tid], clear=True):
                prompt = _capture_prompt(mode="personal")["prompt"]
                self.assertIn(criterion, prompt)
                if tid == "personal_gpus":
                    self.assertNotIn("SMART", prompt)

    def test_cache_prefix_v48(self):
        # A12-02/A12-03: espacio de nombres nuevo; las entradas v46/v47 firmaban solo la primera foto
        keys = []
        real = ce.build_robust_cache_key

        def spy(*a, **kw):
            keys.append(kw.get("prefix"))
            return real(*a, **kw)

        with mock.patch.object(ce, "build_robust_cache_key", side_effect=spy):
            _capture_prompt()
        self.assertIn("v48", keys)
        self.assertFalse({"v45", "v46"} & set(keys))


class TestTokensByModality(unittest.TestCase):
    def test_parse_details(self):
        usage = {"promptTokensDetails": [{"modality": "TEXT", "tokenCount": 760},
                                         {"modality": "IMAGE", "tokenCount": 980}]}
        self.assertEqual(ce._prompt_tokens_by_modality(usage), (980, 760))
        self.assertEqual(ce._prompt_tokens_by_modality({}), (0, 0))
        self.assertEqual(ce._prompt_tokens_by_modality({"promptTokensDetails": None}), (0, 0))

    def test_gateway_logs_tokens_img_and_text(self):
        conn = sqlite3.connect(":memory:")
        ce.init_db(conn)
        payload = {
            "candidates": [{"finishReason": "STOP",
                            "content": {"parts": [{"text": "{\"is_valid_deal\": false}"}]}}],
            "usageMetadata": {"promptTokenCount": 1750, "candidatesTokenCount": 40,
                              "promptTokensDetails": [{"modality": "TEXT", "tokenCount": 770},
                                                      {"modality": "IMAGE", "tokenCount": 980}]},
        }
        r = mock.Mock(status_code=200)
        r.json.return_value = payload
        r.text = json.dumps(payload)
        with mock.patch.object(ce, "GEMINI_API_KEY", "test-key"), \
                mock.patch.object(ce, "OPENROUTER_API_KEY", ""), \
                mock.patch("core_engine._AI_HTTP_SESSION.post", return_value=r), \
                redirect_stdout(io.StringIO()):
            ce.ai_gateway_call(prompt="p t113", images_b64=["AAAA"],
                               candidate_models=["gemini-3.5-flash-lite"], openrouter_models=[],
                               max_tokens=450, conn=conn, platform="WALLAPOP", radar_id="t",
                               call_type="vision", enforce_budget=False)
        row = conn.execute("SELECT tokens_in, tokens_img, tokens_text FROM ai_cost_log").fetchone()
        self.assertEqual(row, (1750, 980, 770))

    def test_log_without_details_is_null_safe(self):
        conn = sqlite3.connect(":memory:")
        ce.init_db(conn)
        ce.log_ai_cost(conn, "X", "r", "gemini-3.5-flash-lite", "vision", 100, 10)
        row = conn.execute("SELECT tokens_img, tokens_text FROM ai_cost_log").fetchone()
        self.assertEqual(row, (0, 0))



def _jpeg(color):
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (64, 48), color).save(buf, format="JPEG", quality=80)
    return buf.getvalue()


class TestVisionRetry(unittest.TestCase):
    """A12-03 (S1.4): el reintento con más fotos debe llegar a la IA, no devolver la evaluación de la primera."""

    PRE_CEX = {"confidence": "baja", "cash": 0, "sell": 0, "box_name": ""}

    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.addCleanup(self.conn.close)
        with mock.patch.object(ce.threading, "Thread"):
            ce.init_db(self.conn)
        ce._today_cost_cache.clear()
        ce._month_cost_cache.clear()
        self.imgs = [_jpeg((200, 30, 30)), _jpeg((30, 200, 30)), _jpeg((30, 30, 200))]
        self.sent = []

    def gateway(self, **kw):
        n = len(kw.get("images_b64") or [])
        self.sent.append(n)
        return {"is_valid_deal": True, "visual_confidence": "baja" if n < 2 else "alta",
                "identified_model": f"Switch Lite ({n} fotos)", "cex_search_query": "switch lite",
                "estimated_resale_price": 120}

    def kit(self, images, call_type="vision", price=45.0, budget=None):
        patches = [mock.patch.object(ce, "GEMINI_API_KEY", "test-key"),
                   mock.patch.object(ce, "ai_gateway_call", side_effect=self.gateway)]
        if budget:
            patches.append(mock.patch.object(ce, "check_ai_budget_status", return_value=(budget, 0.9)))
        with contextlib_exit(patches), redirect_stdout(io.StringIO()):
            return ce.analyze_and_generate_kit("WALLAPOP", "Switch Lite turquesa", "buen estado", price, price, False,
                                               TARGET, conn=self.conn, raw_images=images, call_type=call_type,
                                               pre_cex=self.PRE_CEX)

    def test_retry_with_more_photos_reaches_the_gateway_and_changes_the_verdict(self):
        first = self.kit(self.imgs[:1])
        self.assertEqual(first["visual_confidence"], "baja")
        retry = self.kit(self.imgs[:3], call_type="vision_retry")
        self.assertEqual(len(self.sent), 2)  # la segunda llamada no salió de la caché
        self.assertGreaterEqual(self.sent[1], 2)
        self.assertEqual(retry["visual_confidence"], "alta")

    def test_identical_repeat_uses_the_cache(self):
        self.kit(self.imgs[:1])
        self.kit(self.imgs[:1])
        self.assertEqual(self.sent, [1])

    def test_cheap_lite_listing_retry_sends_more_than_one_photo(self):
        self.kit(self.imgs[:3])  # < 60 € y sin lote: la primera evaluación sigue enviando 1 foto
        self.kit(self.imgs[:3], call_type="vision_retry")
        self.assertEqual(self.sent[0], 1)
        self.assertGreaterEqual(self.sent[1], 2)

    def test_degraded_mode_keeps_one_photo_and_skips_a_retry_without_new_evidence(self):
        self.kit(self.imgs[:3], budget="DEGRADED")
        self.assertIsNone(self.kit(self.imgs[:3], call_type="vision_retry", budget="DEGRADED"))
        self.assertEqual(self.sent, [1])

    def test_signature_covers_every_photo_sent(self):
        other = [self.imgs[0], _jpeg((90, 90, 90))]
        self.kit(self.imgs[:2], call_type="vision_retry")
        self.kit(other, call_type="vision_retry")
        self.assertEqual(len(self.sent), 2)  # misma primera foto, segunda distinta: no comparten entrada


class contextlib_exit:
    """Entra en varios mocks a la vez (como ExitStack) sin depender del orden de los with."""

    def __init__(self, patches):
        import contextlib
        self.stack = contextlib.ExitStack()
        self.patches = patches

    def __enter__(self):
        for p in self.patches:
            self.stack.enter_context(p)
        return self

    def __exit__(self, *exc):
        return self.stack.__exit__(*exc)


if __name__ == "__main__":
    unittest.main()
