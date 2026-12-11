"""4B: motivos de rechazo estructurados, clasificador en los escáneres (sombra / aplicación), ai_mode off sin
llamadas de pago y cachés de IA versionadas sin invalidación masiva."""
import _harness  # noqa: F401  (debe ir primero)

import inspect
import io
import json
import re
import hashlib
import sqlite3
import time
import unittest
from contextlib import redirect_stdout
from unittest import mock

import core_engine as ce
import evaluation_state as evs
import test_evaluation_state as tes

CFG = ce.load_config()
T = {t["id"]: dict(t, enabled=True) for t in CFG["targets"]}
GB = CFG["global_blacklist"]

CONSOLE = {"id": "switch_std_lite", "name": "Switch", "max_price": 130, "mode": "resale", "product_kind": "console",
           "must_contain_any": ["switch"]}
OBSERVE = dict(CONSOLE, id="switch_obs", ai_mode="off")


def why_of(radar, title, desc="", price=50.0):
    why = {}
    ok = ce.passes_filters(title, desc, price, T[radar], GB, why=why)
    return ok, why.get("code")


class TestReasonCodes(unittest.TestCase):
    def test_codigos_de_passes_filters(self):
        self.assertEqual(why_of("switch_std_lite", "Consola Nintendo Switch Lite", price=9999), (False, "price_out_of_range"))
        self.assertEqual(why_of("switch_std_lite", "Funda Nintendo Switch Lite")[1], "accessory")
        self.assertEqual(why_of("psp_consoles", "Juego GTA PSP")[0], False)
        self.assertEqual(why_of("switch_std_lite", "Consola Nintendo Switch Lite", price=60), (False, "submodel_cap"))
        ok, code = why_of("switch_std_lite", "Consola Nintendo Switch Lite turquesa", price=40)
        self.assertTrue(ok)
        self.assertIsNone(code)

    def test_why_no_cambia_el_booleano(self):
        titles = ["Consola Nintendo Switch Lite", "Funda Switch", "PSP 3004 para piezas", "Busco PSP", "PS Vita 2000",
                  "Mario Kart 8 Switch", "Nintendo 3DS XL", "iPad Air M1 64GB", "Volante G29", "Caja vacía Switch"]
        for radar in ("switch_std_lite", "psp_consoles", "new_3ds_family", "apple_high_liquidity", "simracing_wheels"):
            for title in titles:
                for price in (5.0, 60.0, 400.0):
                    a = ce.passes_filters(title, "", price, T[radar], GB)
                    why = {}
                    b = ce.passes_filters(title, "", price, T[radar], GB, why=why)
                    self.assertEqual(a, b, (radar, title, price))
                    self.assertEqual(bool(why), not b, (radar, title, price))

    def test_codigos_en_catalogo(self):
        from text_rules import REJECT_REASONS
        for code in ("price_out_of_range", "category_mismatch", "accessory", "loose_game", "empty_box", "defective",
                     "wanted_ad", "insufficient_description", "stale", "fraud_risk", "ambiguous_identification"):
            self.assertIn(code, REJECT_REASONS)

    def test_reason_code_y_observado_en_radar_evaluations(self):
        conn = tes.fresh_db()
        obs = evs.observe(conn, "WALLAPOP", "i1", "Funda Switch", 10.0, content_sig=evs.content_signature("Funda Switch", ""))
        (dec, _o, _p), = evs.plan(conn, CONSOLE, [(obs, None)])
        evs.start(conn, dec, obs, CONSOLE, "t").reject("filters", "x", code="accessory")
        obs2 = evs.observe(conn, "WALLAPOP", "i2", "Switch", 60.0, content_sig=evs.content_signature("Switch", ""))
        (dec2, _o, _p), = evs.plan(conn, OBSERVE, [(obs2, None)])
        evs.start(conn, dec2, obs2, OBSERVE, "t").observe_only("ai_mode off")
        obs3 = evs.observe(conn, "WALLAPOP", "i3", "Switch", 60.0, content_sig=evs.content_signature("Switch", ""))
        (dec3, _o, _p), = evs.plan(conn, CONSOLE, [(obs3, None)])
        evs.start(conn, dec3, obs3, CONSOLE, "t").reject("prescreen", "motivo IA")
        rows = dict(((r, i), (s, st, rc)) for r, i, s, st, rc in conn.execute(
            "SELECT radar_id, item_id, status, stage, reason_code FROM radar_evaluations"))
        self.assertEqual(rows[("switch_std_lite", "i1")], ("rejected", "filters", "accessory"))
        self.assertEqual(rows[("switch_obs", "i2")], ("observed", "observation", "observation"))
        self.assertEqual(rows[("switch_std_lite", "i3")][2], evs.STAGE_REASON_CODES.get("prescreen", "prescreen"))
        # una observación queda decidida: el siguiente sondeo no la repite
        obs2b = evs.observe(conn, "WALLAPOP", "i2", "Switch", 60.0, content_sig=evs.content_signature("Switch", ""))
        self.assertEqual(evs.plan(conn, OBSERVE, [(obs2b, None)]), [])


class _Loop(tes.LoopBase):
    """LoopBase con la configuración del bucle a medida (sección "classifier")."""
    extra_config = {}

    def run_loop(self, tasks, extra=()):
        m = self.module
        cfg = dict(self.extra_config, targets=[t.target for t in tasks])
        patches = self.common_patches(m) + list(extra) + [
            mock.patch.object(m.QueryScheduler, "from_config", return_value=tes.FakeScheduler(tasks)),
            mock.patch.object(m, "load_config", return_value=cfg),
        ]
        for p in patches:
            p.start()
        try:
            with redirect_stdout(io.StringIO()), self.assertRaises(tes.StopLoop):
                m.main()
        finally:
            for p in reversed(patches):
                p.stop()

    def rows(self):
        conn = sqlite3.connect(self.path)
        try:
            return {(r, i): (s, st, rc, json.loads(o) if o else {}) for r, i, s, st, rc, o in conn.execute(
                "SELECT radar_id, item_id, status, stage, reason_code, outcome_json FROM radar_evaluations")}
        finally:
            conn.close()


class WallapopClassifierLoop(_Loop):
    platform = "WALLAPOP"

    def setUp(self):
        import sniper
        self.module = sniper
        super().setUp()
        self.title = "Funda Nintendo Switch Lite"

    def loop(self, tasks):
        item = {"id": "w1", "title": self.title, "description": "", "price": {"amount": 20},
                "shipping": {"item_is_shippable": True}, "created_at": int(time.time() * 1000), "web_slug": "w1",
                "location": {"city": "Madrid"}}
        self.run_loop(tasks, [mock.patch.object(self.module, "fetch_wallapop", side_effect=lambda *a, **k: [dict(item)])])

    def test_sombra_registra_y_no_cambia_nada(self):
        self.loop([tes.task_for(CONSOLE)])
        self.assertEqual(self.prescreens, ["switch_std_lite"])  # la Puerta 1 sigue decidiendo
        status, stage, _rc, outcome = self.rows()[("switch_std_lite", "w1")]
        self.assertEqual(outcome["clf"]["action"], "reject")
        self.assertEqual(outcome["clf"]["reason"], "accessory")
        self.assertEqual(outcome["p1"], {"decision": "proceed", "cache": False})
        self.assertEqual(len(self.alerts), 1)  # la alerta final no depende del clasificador

    def test_aplicacion_aprobada_evita_la_puerta_1(self):
        self.extra_config = {"classifier": {"enforce_reject": True}}
        self.loop([tes.task_for(CONSOLE)])
        self.assertEqual(self.prescreens, [])
        self.assertEqual(self.visions, [])
        status, stage, rc, _o = self.rows()[("switch_std_lite", "w1")]
        self.assertEqual((status, stage, rc), ("rejected", "classifier", "accessory"))

    def test_lote_nunca_se_rechaza_sin_ia_aunque_se_aplique(self):
        self.extra_config = {"classifier": {"enforce_reject": True}}
        self.title = "Consola Nintendo Switch Lite + funda y 3 juegos"
        self.loop([tes.task_for(CONSOLE)])
        self.assertEqual(self.prescreens, ["switch_std_lite"])
        self.assertEqual(self.rows()[("switch_std_lite", "w1")][3]["clf"]["action"], "lot")

    def test_ai_mode_off_cero_llamadas(self):
        self.title = "Consola Nintendo Switch Lite"
        flash = mock.patch.object(self.module, "send_flash_discord_alert", return_value=None)
        with flash as f:
            self.loop([tes.task_for(OBSERVE)])
        f.assert_not_called()
        self.assertEqual((self.prescreens, self.visions, self.alerts), ([], [], []))
        status, stage, rc, outcome = self.rows()[("switch_obs", "w1")]
        self.assertEqual((status, stage, rc), ("observed", "observation", "observation"))
        self.assertEqual(outcome["clf"]["action"], "advance")

    def test_filtro_flash_aprobado_suprime_y_registra(self):
        self.extra_config = {"classifier": {"flash_filter": True}}
        patches = [mock.patch.object(self.module, "enrich_seller_profile",
                                     side_effect=lambda item, **k: item.update(seller_reviews_count=10, seller_rating=5.0))]
        with mock.patch.object(self.module, "send_flash_discord_alert", return_value=None) as f:
            item = {"id": "w1", "title": self.title, "description": "", "price": {"amount": 20},
                    "shipping": {"item_is_shippable": True}, "created_at": int(time.time() * 1000), "web_slug": "w1",
                    "location": {"city": "Madrid"}}
            self.run_loop([tes.task_for(CONSOLE)], patches + [mock.patch.object(
                self.module, "fetch_wallapop", side_effect=lambda *a, **k: [dict(item)])])
        f.assert_not_called()
        flash = self.rows()[("switch_std_lite", "w1")][3]["flash"]
        self.assertEqual(flash, {"eligible": True, "proposed_ok": False, "why": "accessory", "filtered": True})


class VintedClassifierLoop(_Loop):
    platform = "VINTED"

    def setUp(self):
        import vinted_sniper
        self.module = vinted_sniper
        super().setUp()
        self.details_calls = []
        self.title = "Funda Nintendo Switch Lite"

    def loop(self, tasks):
        client = mock.MagicMock()
        client.search_items.side_effect = lambda *a, **k: [{"id": 11, "title": self.title, "price": 20.0,
                                                           "url": "https://www.vinted.es/items/11",
                                                           "brand_title": "Nintendo", "status": "Muy bueno"}]
        client.fetch_item_details.side_effect = lambda url, priority=True: (
            self.details_calls.append(priority) or ("", [], "hace 5 minutos", {"id": "s1", "country_code": "ES"}))
        client.remaining_pause.return_value = 0
        client.is_in_cooldown.return_value = False
        self.run_loop(tasks, [mock.patch.object(self.module, "VintedClient", return_value=client)])

    def test_sombra_registra(self):
        self.loop([tes.task_for(CONSOLE)])
        self.assertEqual(self.prescreens, ["switch_std_lite"])
        self.assertEqual(self.rows()[("switch_std_lite", "11")][3]["clf"]["reason"], "accessory")

    def test_aplicacion_aprobada_evita_la_puerta_1(self):
        self.extra_config = {"classifier": {"enforce_reject": True, "radars": ["switch_std_lite"]}}
        self.loop([tes.task_for(CONSOLE)])
        self.assertEqual(self.prescreens, [])
        self.assertEqual(self.rows()[("switch_std_lite", "11")][:3], ("rejected", "classifier", "accessory"))

    def test_ai_mode_off_sin_ficha_ni_ia(self):
        self.title = "Consola Nintendo Switch Lite"
        with mock.patch.object(self.module, "enrich_seller_profile") as enrich:
            self.loop([tes.task_for(OBSERVE)])
        enrich.assert_not_called()
        self.assertEqual(self.details_calls, [])  # cero peticiones extra al marketplace
        self.assertEqual((self.prescreens, self.visions, self.alerts), ([], [], []))
        self.assertEqual(self.rows()[("switch_obs", "11")][:3], ("observed", "observation", "observation"))


class TestAiModeOffGuards(unittest.TestCase):
    def test_puerta_1_y_vision_no_llaman(self):
        conn = tes.fresh_db()
        with mock.patch.object(ce, "ai_gateway_call", side_effect=AssertionError("llamada de pago")), \
                mock.patch.object(ce, "GEMINI_API_KEY", "x"):
            d, reason, _c, cached = ce.prescreen_item_text("WALLAPOP", "Switch", "", 50, 55, OBSERVE, conn=conn)
            self.assertEqual((d, cached), ("reject", False))
            self.assertIsNone(ce.analyze_and_generate_kit("WALLAPOP", "Switch", "", 50, 55, False, OBSERVE, conn=conn))
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM ai_prescreen_cache").fetchone()[0], 0)


class TestCacheVersions(unittest.TestCase):
    def setUp(self):
        self.conn = tes.fresh_db()
        self.calls = 0

    def gateway(self, **kw):
        self.calls += 1
        if kw.get("call_type") == "prescreen":
            return {"decision": "reject", "reject_reason": "accesorio", "confidence": "alta"}
        return {"is_valid_deal": False, "reject_reason": "no", "identified_model": "Switch Lite"}

    def p1(self, target, price=50):
        with mock.patch.object(ce, "ai_gateway_call", side_effect=self.gateway), mock.patch.object(ce, "GEMINI_API_KEY", "x"), \
                redirect_stdout(io.StringIO()):
            return ce.prescreen_item_text("WALLAPOP", "Funda Switch", "", price, price + 5, target, conn=self.conn)

    def test_prescreen_version(self):
        self.p1(T["switch_std_lite"])
        self.assertEqual(self.calls, 1)
        self.assertTrue(self.p1(T["switch_std_lite"])[3])  # misma versión: caché
        changed = dict(T["switch_std_lite"], ai_valuation_guide="otra guía")  # cambia el criterio: no se reutiliza
        self.assertFalse(self.p1(changed)[3])
        self.assertEqual(self.calls, 2)
        # Entrada anterior a 4B (sin versión): se sigue sirviendo hasta caducar (7 días), sin invalidación masiva
        self.conn.execute("UPDATE ai_prescreen_cache SET cache_version = NULL")
        self.assertTrue(self.p1(T["switch_std_lite"])[3])
        self.assertEqual(self.calls, 2)
        caps = dict(T["switch_std_lite"], max_price=999)  # cambia solo la economía (B): la respuesta sigue valiendo
        self.assertEqual(ce.ai_cache_version("prescreen", caps, ("m",)), ce.ai_cache_version("prescreen", T["switch_std_lite"], ("m",)))

    def test_version_por_modelo_y_prompt(self):
        t = T["switch_std_lite"]
        base = ce.ai_cache_version("vision", t, ("gemini-3.5-flash-lite", "google/gemini-2.5-flash"))
        self.assertNotEqual(base, ce.ai_cache_version("vision", t, ("gemini-3.5-flash", "google/gemini-2.5-flash")))
        with mock.patch.object(ce, "VISION_PROMPT_VERSION", "otra"):
            self.assertNotEqual(base, ce.ai_cache_version("vision", t, ("gemini-3.5-flash-lite", "google/gemini-2.5-flash")))
        with mock.patch.object(ce, "PIPELINE_VERSION", "otra"):  # desplegar no invalida
            self.assertEqual(base, ce.ai_cache_version("vision", t, ("gemini-3.5-flash-lite", "google/gemini-2.5-flash")))

    def vision(self, target, price):
        with mock.patch.object(ce, "ai_gateway_call", side_effect=self.gateway), mock.patch.object(ce, "GEMINI_API_KEY", "x"), \
                redirect_stdout(io.StringIO()):
            return ce.analyze_and_generate_kit("WALLAPOP", "Nintendo Switch Lite", "con funda", price, price + 5, False,
                                               target, conn=self.conn, raw_images=[b"img"], pre_cex={"confidence": "baja"})

    def test_rebaja_sin_cambio_visual_se_mide_y_version_respeta_cambios(self):
        t = T["switch_std_lite"]
        first = self.vision(t, 100)
        self.assertNotIn("_reuse_shadow", first)
        self.assertEqual(self.calls, 1)
        self.vision(t, 100)
        self.assertEqual(self.calls, 1)  # misma clave y versión: caché
        dropped = self.vision(t, 80)  # rebaja: otra clave de precio; la identificación sería reutilizable
        self.assertEqual(self.calls, 2)
        self.assertEqual(dropped.get("_reuse_shadow"), "price_change")
        other = self.vision(dict(t, id="switch_oled"), 100)  # otro radar compatible: candidato, no se reutiliza
        self.assertTrue(str(other.get("_reuse_shadow", "")).startswith("cross_radar:"))
        self.assertEqual(self.calls, 3)
        game = self.vision(dict(T["pokemon_ds_gba"]), 100)  # radar incompatible (juegos): ni siquiera candidato
        self.assertNotIn("_reuse_shadow", game)
        self.calls -= 1
        stored = [json.loads(r[0]) for r in self.conn.execute("SELECT result_json FROM ai_eval_cache")]
        self.assertFalse(any("_reuse_shadow" in r for r in stored))  # la medida no se guarda en la caché
        self.conn.execute("UPDATE ai_eval_cache SET cache_version = 'vis:otra'")
        self.vision(t, 100)
        self.assertEqual(self.calls, 4)  # otra versión (modelo, prompt, guía): no se reutiliza

    def test_version_estable_con_presupuesto_degradado(self):
        t = T["switch_std_lite"]
        self.vision(t, 100)
        with mock.patch.object(ce, "check_ai_budget_status", return_value=("DEGRADED", 0.9)):
            self.vision(t, 100)
        self.assertEqual(self.calls, 1)  # un DEGRADED pasajero no vacía la caché de visión

    def test_identificacion_no_depende_del_precio_ni_del_radar(self):
        a = ce.identification_key("Switch Lite", "desc", "sig")
        self.assertEqual(a, ce.identification_key("Switch  LITE", "desc", "sig"))
        self.assertNotEqual(a, ce.identification_key("Switch Lite", "desc", "otra_foto"))
        self.assertNotEqual(ce.identification_key("Pokemon Perla", "", "s", kind="game"),
                            ce.identification_key("Pokemon Perla", "", "s", kind="console"))

    def test_guardia_de_prompts(self):
        """Si cambias el texto de un prompt de IA, sube PRESCREEN_PROMPT_VERSION / VISION_PROMPT_VERSION y actualiza
        aquí la huella: así la caché guardada con el prompt anterior deja de reutilizarse."""
        def prompt_hash(fn):
            src = inspect.getsource(fn)
            blocks = re.findall(r"prompt = \((.*?)\n\s*\)\n", src, flags=re.S)
            self.assertTrue(blocks and all(len(b) > 200 for b in blocks), fn.__name__)
            return hashlib.sha1("".join(blocks).encode()).hexdigest()[:12]
        pinned = {
            "prescreen": (ce.PRESCREEN_PROMPT_VERSION, prompt_hash(ce.prescreen_item_text)),
            "vision": (ce.VISION_PROMPT_VERSION, prompt_hash(ce.analyze_and_generate_kit)),
        }
        self.assertEqual(pinned, PINNED_PROMPTS)


PINNED_PROMPTS = {
    "prescreen": ("p1-2026.12.11", "32c9b59451c6"),
    "vision": ("vis-v48-2026.12.11", "be5edafea6a0"),
}


if __name__ == "__main__":
    unittest.main()
