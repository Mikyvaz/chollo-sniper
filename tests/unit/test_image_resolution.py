import tests.unit._harness  # noqa: F401
import base64
import io
import json
import sqlite3
import unittest
from unittest import mock

from PIL import Image

import core_engine as ce


def _make_jpeg_bytes(width=1200, height=900):
    buf = io.BytesIO()
    Image.new("RGB", (width, height), color=(120, 180, 220)).save(buf, format="JPEG", quality=85)
    return buf.getvalue()


class TestImageResolution(unittest.TestCase):
    def test_resolve_image_max_dim_reads_config_and_handles_degraded(self):
        self.assertEqual(ce.resolve_image_max_dim({"ai": {"image_max_dim": 768}}, is_lite=True, budget_status="OK"), 768)
        self.assertEqual(ce.resolve_image_max_dim({"ai": {"image_max_dim": 384}}, is_lite=True, budget_status="OK"), 384)
        self.assertEqual(ce.resolve_image_max_dim({"ai": {"image_max_dim": 768}}, is_lite=True, budget_status="DEGRADED"), 384)
        self.assertEqual(ce.resolve_image_max_dim({}, is_lite=True, budget_status="OK"), 384)
        self.assertEqual(ce.resolve_image_max_dim({}, is_lite=False, budget_status="OK"), 512)

    def test_analyze_and_generate_kit_uses_configured_image_max_dim(self):
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        ce.init_db(conn)
        raw_img = _make_jpeg_bytes(1200, 900)
        compressed_default = ce.compress_image_to_jpeg_640(raw_img, max_dim=1024)

        for configured_dim in (768, 384):
            seen_dims = []

            def _fake_gateway(prompt, images_b64=None, **_kwargs):
                for b64 in (images_b64 or []):
                    raw = base64.b64decode(b64)
                    with Image.open(io.BytesIO(raw)) as im:
                        seen_dims.append(max(im.size))
                return json.dumps({
                    "is_valid_deal": False,
                    "identified_model": "Switch Test",
                    "deal_score": 3,
                    "confidence": "alta",
                    "reject_reason": "test",
                })

            with mock.patch.object(ce, "GEMINI_API_KEY", "fake-key"), \
                 mock.patch.object(ce, "load_raw_config", return_value={"ai": {"image_max_dim": configured_dim}}), \
                 mock.patch.object(ce, "check_ai_budget_status", return_value=("OK", 0.05)), \
                 mock.patch.object(ce, "ai_gateway_call", side_effect=_fake_gateway):
                ce.analyze_and_generate_kit(
                    "WALLAPOP", f"Nintendo Switch {configured_dim}", "Consola completa",
                    90.0, 95.0, False, {"id": "switch", "name": "Switch", "mode": "resale"},
                    conn=conn, raw_images=[compressed_default],
                )

            self.assertEqual(seen_dims, [configured_dim], f"Esperado max_dim={configured_dim}, visto={seen_dims}")


# 5A: las pruebas del A/B de resolución (tools/ab_image_resolution.py) pasan a test_vision_eval.py.


if __name__ == "__main__":
    unittest.main()
