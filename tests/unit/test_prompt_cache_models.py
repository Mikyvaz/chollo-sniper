"""5A: la caché de prompts (`ai_prompt_cache`) distingue modelo, proveedor, fotos completas y configuración.

Hallazgo externo: la clave era tipo + prompt + 128 caracteres de cabeza y cola de cada foto, sin modelo ni proveedor;
una respuesta de Gemini podía contarse como de Qwen en una evaluación. Sin red: las llamadas HTTP están sustituidas."""
import _harness  # noqa: F401  (debe ir primero)

import base64
import io
import json
import sqlite3
import unittest
from contextlib import redirect_stdout
from unittest import mock

import core_engine as ce

PROMPT = "Anuncio: Nintendo Switch Lite turquesa 60 EUR. Identifica el producto. JSON."
IMG = base64.b64encode(b"\xff\xd8\xff\xe0" + bytes(range(256)) * 40 + b"\xff\xd9").decode()


def _gemini(text):
    r = mock.Mock(status_code=200, headers={})
    r.json.return_value = {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": text}]}}],
                           "usageMetadata": {"promptTokenCount": 900, "candidatesTokenCount": 30},
                           "modelVersion": "gemini-3.5-flash-lite-001"}
    return r


def _openrouter(model, text):
    r = mock.Mock(status_code=200, headers={})
    r.json.return_value = {"model": model + "-20261201", "provider": "Alibaba", "choices": [{"finish_reason": "stop", "message": {"content": text}}],
                           "usage": {"prompt_tokens": 900, "completion_tokens": 30, "cost": 0.00002}}
    return r


class TestPromptCacheModels(unittest.TestCase):
    def setUp(self):
        breaker = mock.patch.object(ce, "_MODEL_BREAKER", ce.ModelBreaker())
        breaker.start()
        self.addCleanup(breaker.stop)
        self.conn = sqlite3.connect(":memory:")
        ce.init_db(self.conn)
        self.posts = []

    def tearDown(self):
        self.conn.close()

    def _call(self, gemini=(), openrouter=(), images=(IMG,), **kw):
        def fake_post(url, json=None, **k):
            if "generativelanguage" in url:
                model = url.split("/models/")[1].split(":")[0]
                self.posts.append(("gemini", model))
                return _gemini('{"identified_model": "Switch Lite", "by": "%s"}' % model)
            self.posts.append(("openrouter", json["model"]))
            return _openrouter(json["model"], '{"identified_model": "Switch Lite", "by": "%s"}' % json["model"])
        with mock.patch.object(ce, "GEMINI_API_KEY", "k"), mock.patch.object(ce, "OPENROUTER_API_KEY", "k"), \
                mock.patch("core_engine._AI_HTTP_SESSION.post", side_effect=fake_post), redirect_stdout(io.StringIO()):
            return ce.ai_gateway_call(prompt=PROMPT, images_b64=list(images), candidate_models=list(gemini),
                                      openrouter_models=list(openrouter), conn=self.conn, platform="EVAL",
                                      call_type="vision", enforce_budget=False, **kw)

    def test_dos_modelos_mismo_anuncio_prompt_e_imagenes_no_comparten_respuesta(self):
        a = self._call(gemini=["gemini-3.5-flash-lite"], openrouter=[], strict_models=True)
        sent = {}
        b = self._call(gemini=[], openrouter=["qwen/qwen3.7-flash"], strict_models=True, meta=sent)
        self.assertEqual(sent["upstream_provider"], "Alibaba")  # quién respondió dentro de OpenRouter
        self.assertEqual(a["by"], "gemini-3.5-flash-lite")
        self.assertEqual(b["by"], "qwen/qwen3.7-flash")  # no es la respuesta de Gemini servida desde la caché
        self.assertEqual(self.posts, [("gemini", "gemini-3.5-flash-lite"), ("openrouter", "qwen/qwen3.7-flash")])
        # y cada uno reutiliza solo lo suyo
        meta = {}
        again = self._call(gemini=[], openrouter=["qwen/qwen3.7-flash"], strict_models=True, meta=meta)
        self.assertEqual((again["by"], meta["cache"], meta["model_used"]), ("qwen/qwen3.7-flash", "hit", "qwen/qwen3.7-flash"))
        self.assertEqual(len(self.posts), 2)

    def test_dos_modelos_del_mismo_proveedor(self):
        a = self._call(gemini=["gemini-3.5-flash-lite"], strict_models=True)
        b = self._call(gemini=["gemini-3.8-flash"], strict_models=True)  # 3.8 explícito: solo en modo estricto
        self.assertEqual((a["by"], b["by"]), ("gemini-3.5-flash-lite", "gemini-3.8-flash"))

    def test_produccion_sigue_saltando_3_8(self):
        res = self._call(gemini=["gemini-3.8-flash", "gemini-3.5-flash-lite"])
        self.assertEqual(res["by"], "gemini-3.5-flash-lite")
        self.assertNotIn(("gemini", "gemini-3.8-flash"), self.posts)

    def test_huella_completa_de_la_foto(self):
        # misma cabeza, cola y longitud: con la clave antigua colisionaban
        other = IMG[:128] + ("A" if IMG[128] != "A" else "B") + IMG[129:]
        self.assertEqual(len(other), len(IMG))
        k1 = ce.prompt_cache_key("vision", PROMPT, [IMG], ["m"])
        k2 = ce.prompt_cache_key("vision", PROMPT, [other], ["m"])
        self.assertNotEqual(k1, k2)
        self.assertEqual(ce._legacy_prompt_cache_key("vision", PROMPT, [IMG]),
                         ce._legacy_prompt_cache_key("vision", PROMPT, [other]))

    def test_la_clave_separa_proveedor_esquema_configuracion_y_espacio(self):
        base = dict(call_type="vision", prompt=PROMPT, images_b64=[IMG])
        keys = {
            ce.prompt_cache_key(**base, gemini_models=["x"]),
            ce.prompt_cache_key(**base, openrouter_models=["x"]),
            ce.prompt_cache_key(**base, gemini_models=["x"], schema_defaults={"a": 1}),
            ce.prompt_cache_key(**base, gemini_models=["x"], context="dim=512"),
            ce.prompt_cache_key(**base, gemini_models=["x"], namespace="eval:run1"),
            ce.prompt_cache_key(**base, gemini_models=["x", "y"]),
            ce.prompt_cache_key(**base, gemini_models=["y", "x"]),
        }
        self.assertEqual(len(keys), 7)

    def test_modo_off_ni_lee_ni_escribe(self):
        self._call(gemini=["gemini-3.5-flash-lite"])
        n = self.conn.execute("SELECT count(*) FROM ai_prompt_cache").fetchone()[0]
        meta = {}
        self._call(gemini=["gemini-3.5-flash-lite"], cache_mode="off", meta=meta)
        self.assertEqual(meta["cache"], "off")
        self.assertEqual(len(self.posts), 2)  # llamó aunque había entrada
        self.assertEqual(self.conn.execute("SELECT count(*) FROM ai_prompt_cache").fetchone()[0], n)
        with self.assertRaises(ValueError):
            self._call(gemini=["gemini-3.5-flash-lite"], cache_mode="otro")

    def test_entradas_antiguas_sin_invalidacion_masiva_pero_sin_mezclar_modelos(self):
        legacy = ce._legacy_prompt_cache_key("vision", PROMPT, [IMG])
        self.conn.execute("INSERT INTO ai_prompt_cache (prompt_hash, result_json, model, call_type) VALUES (?, ?, ?, ?)",
                          (legacy, json.dumps({"by": "legacy-gemini"}), "gemini-3.5-flash-lite", "vision"))
        meta = {}
        prod = self._call(gemini=["gemini-3.5-flash-lite", "gemini-flash-lite-latest"], meta=meta)
        self.assertEqual((prod["by"], meta["cache"]), ("legacy-gemini", "hit_legacy"))  # producción: se sigue sirviendo
        self.assertEqual(self.posts, [])
        qwen = self._call(openrouter=["qwen/qwen3.7-flash"], strict_models=True)  # otro modelo: nunca
        self.assertEqual(qwen["by"], "qwen/qwen3.7-flash")
        ev = self._call(gemini=["gemini-3.5-flash-lite"], strict_models=True)  # evaluación: no lee el legado
        self.assertEqual(ev["by"], "gemini-3.5-flash-lite")

    def test_respaldo_y_degradacion(self):
        # El respaldo responde: la fila guarda el modelo que respondió y la clave es la de la cadena pedida
        def fail_gemini(url, json=None, **k):
            if "generativelanguage" in url:
                r = mock.Mock(status_code=503, headers={}, text="down")
                return r
            return _openrouter(json["model"], '{"by": "%s"}' % json["model"])
        meta = {}
        with mock.patch.object(ce, "GEMINI_API_KEY", "k"), mock.patch.object(ce, "OPENROUTER_API_KEY", "k"), \
                mock.patch("core_engine._AI_HTTP_SESSION.post", side_effect=fail_gemini), redirect_stdout(io.StringIO()):
            res = ce.ai_gateway_call(prompt=PROMPT, images_b64=[IMG], candidate_models=["gemini-3.5-flash-lite"],
                                     openrouter_models=["google/gemini-2.5-flash-lite"], conn=self.conn,
                                     call_type="vision", enforce_budget=False, meta=meta)
        self.assertEqual((res["by"], meta["provider_used"]), ("google/gemini-2.5-flash-lite", "openrouter"))
        self.assertEqual(meta["model_resolved"], "google/gemini-2.5-flash-lite-20261201")
        self.assertIn("gemini:gemini-3.5-flash-lite:http_503", meta["errors"])
        row = self.conn.execute("SELECT prompt_hash, model FROM ai_prompt_cache").fetchone()
        self.assertEqual(row[1], "google/gemini-2.5-flash-lite")
        self.assertEqual(row[0], ce.prompt_cache_key("vision", PROMPT, [IMG], ["gemini-3.5-flash-lite"],
                                                     ["google/gemini-2.5-flash-lite"], None, 300, 0.1))
        # Esa respuesta no se sirve a una evaluación estricta de Gemini (otra cadena y otro modelo)
        ev = self._call(gemini=["gemini-3.5-flash-lite"], strict_models=True)
        self.assertEqual(ev["by"], "gemini-3.5-flash-lite")
        # Degradación por presupuesto: la visión en DEGRADED pide la misma cadena lite que en NORMAL
        normal = ce.select_multimodal_model(60, "Nintendo Switch Lite", "", target={}, budget_status="NORMAL")
        degraded = ce.select_multimodal_model(60, "Nintendo Switch Lite", "", target={}, budget_status="DEGRADED")
        self.assertEqual(tuple(normal), tuple(degraded))

    def test_estricto_sin_sustituciones_ni_cadena_por_defecto(self):
        with self.assertRaises(ValueError):
            self._call(strict_models=True)
        for _ in range(3):
            ce._MODEL_BREAKER.record_failure("qwen/qwen3.7-flash", retry_after="600")
        meta = {}
        res = self._call(openrouter=["qwen/qwen3.7-flash"], strict_models=True, meta=meta)
        self.assertIsNone(res)
        self.assertEqual(self.posts, [])  # ni Gemini por defecto ni otro modelo
        self.assertIn("openrouter:qwen/qwen3.7-flash:breaker_open", meta["errors"])

    def test_request_id_propio_en_el_registro(self):
        self._call(gemini=["gemini-3.5-flash-lite"], strict_models=True, request_id="evalrun-0001-x")
        rows = self.conn.execute("SELECT request_id, model, model_resolved FROM ai_cost_log").fetchall()
        self.assertEqual(rows, [("evalrun-0001-x", "gemini-3.5-flash-lite", "gemini-3.5-flash-lite-001")])


if __name__ == "__main__":
    unittest.main()
