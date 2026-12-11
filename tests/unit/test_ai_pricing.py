"""F0.3: tarifas exactas, modelos desconocidos, alias, modelos enrutados, vigencias y unidades de facturación
(razonamiento, imagen y caché sin contar dos veces)."""
import unittest

import _harness  # noqa: F401  (debe ir primero)

import ai_accounting as acct
import core_engine as ce

DEC = "2026-12-10 12:00:00"


class TariffLookupTest(unittest.TestCase):
    def test_exact_tariff_flash_lite(self):
        p = acct.price_call("gemini", "gemini-3.5-flash-lite", acct.Usage(input_tokens=1000, output_tokens=100), at=DEC)
        self.assertEqual(p.cost_status, acct.COST_ESTIMATED)
        self.assertAlmostEqual(p.usd, 1000 * 0.30 / 1e6 + 100 * 2.50 / 1e6, places=12)
        self.assertEqual(p.tariff.tariff_id, "gemini:gemini-3.5-flash-lite@2026-07-21")
        self.assertEqual(p.tariff.source, acct.GEMINI_PRICING_URL)

    def test_unknown_model_is_unverified_with_ceiling_not_substring_rate(self):
        usage = acct.Usage(input_tokens=1000, output_tokens=100)
        p = acct.price_call("gemini", "gemini-9.9-flash-lite", usage, at=DEC)
        self.assertEqual(p.cost_status, acct.COST_UNVERIFIED)
        self.assertIsNone(p.usd_estimated)
        self.assertIsNone(p.tariff)
        ceiling = acct.ceiling_tariff(DEC)
        self.assertEqual((ceiling.input_usd_mtok, ceiling.output_usd_mtok), (0.75, 3.75))
        self.assertAlmostEqual(p.usd, 1000 * 0.75 / 1e6 + 100 * 3.75 / 1e6, places=12)
        # Nunca más barato que el modelo conocido más caro
        known = acct.price_call("gemini", "gemini-3.8-flash", usage, at=DEC).usd
        self.assertGreaterEqual(p.usd, known)

    def test_alias_needs_resolved_model(self):
        usage = acct.Usage(input_tokens=500, output_tokens=50)
        alias = acct.price_call("gemini", "gemini-flash-lite-latest", usage, at=DEC)
        self.assertEqual(alias.cost_status, acct.COST_UNVERIFIED)
        resolved = acct.price_call("gemini", "gemini-flash-lite-latest", usage, resolved="gemini-3.5-flash-lite", at=DEC)
        self.assertEqual(resolved.cost_status, acct.COST_ESTIMATED)
        self.assertEqual(resolved.priced_model, "gemini-3.5-flash-lite")

    def test_routed_model_without_documented_rate_is_unverified_unless_resolved(self):
        usage = acct.Usage(input_tokens=500, output_tokens=50)
        routed = acct.price_call("gemini", "gemini-3.5-flash", usage, at=DEC)
        self.assertEqual(routed.cost_status, acct.COST_UNVERIFIED)
        self.assertIn("gemini-3.6-flash", routed.reason)
        resolved = acct.price_call("gemini", "gemini-3.5-flash", usage, resolved="models/gemini-3.6-flash", at=DEC)
        self.assertEqual(resolved.cost_status, acct.COST_ESTIMATED)
        self.assertEqual(resolved.tariff.model, "gemini-3.6-flash")

    def test_routed_model_with_documented_rate(self):
        usage = acct.Usage(input_tokens=500, output_tokens=50)
        after = acct.price_call("gemini", "gemini-2.5-flash", usage, at="2026-12-02")
        self.assertEqual(after.tariff.model, "gemini-3.5-flash-lite")
        before = acct.price_call("gemini", "gemini-2.5-flash", usage, at="2026-11-30")
        self.assertEqual(before.cost_status, acct.COST_UNVERIFIED)

    def test_validity_boundary_new_year(self):
        usage = acct.Usage(input_tokens=1_000_000, output_tokens=1_000_000)
        dec = acct.price_call("gemini", "gemini-3.8-flash", usage, at="2026-12-31 23:59:59")
        jan = acct.price_call("gemini", "gemini-3.8-flash", usage, at="2027-01-01 00:00:00")
        self.assertAlmostEqual(dec.usd, 0.75 + 3.75)
        self.assertAlmostEqual(jan.usd, 1.50 + 7.50)
        self.assertNotEqual(dec.tariff.tariff_id, jan.tariff.tariff_id)
        self.assertEqual(acct.ceiling_tariff("2027-01-02").output_usd_mtok, 7.50)

    def test_openrouter_exact_ids(self):
        usage = acct.Usage(input_tokens=1000, output_tokens=100)
        self.assertEqual(acct.price_call("openrouter", "google/gemini-2.5-flash-lite", usage, at=DEC).cost_status,
                         acct.COST_ESTIMATED)
        # google/gemini-2.5-flash no figura en el catálogo de OpenRouter verificado: no se le asigna precio
        self.assertEqual(acct.price_call("openrouter", "google/gemini-2.5-flash", usage, at=DEC).cost_status,
                         acct.COST_UNVERIFIED)
        # El id de Gemini directo no sirve para OpenRouter ni al revés
        self.assertIsNone(acct.lookup_tariff("openrouter", "gemini-3.5-flash-lite", DEC))
        self.assertEqual(acct.provider_of("openai/gpt-4o-mini"), "openrouter")
        self.assertEqual(acct.provider_of("models/gemini-3.5-flash-lite"), "gemini")

    def test_every_tariff_has_source_and_dates(self):
        for t in acct.TARIFFS:
            self.assertTrue(t.source.startswith("https://"), t)
            self.assertRegex(t.valid_from, r"^\d{4}-\d{2}-\d{2}$")
            self.assertRegex(t.verified_at, r"^\d{4}-\d{2}-\d{2}$")
            self.assertGreaterEqual(t.verified_at, acct.PRICING_VERIFIED_AT, t)  # 5A: Qwen verificadas el 11/12
        ids = [(t.provider, t.model, t.valid_from) for t in acct.TARIFFS]
        self.assertEqual(len(ids), len(set(ids)))


class BillingUnitsTest(unittest.TestCase):
    def test_gemini_reasoning_is_output_and_not_counted_twice(self):
        u = acct.gemini_usage({"promptTokenCount": 1000, "candidatesTokenCount": 100, "thoughtsTokenCount": 400})
        self.assertEqual((u.input_tokens, u.output_tokens, u.reasoning_tokens), (1000, 100, 400))
        self.assertEqual(u.billed_output_tokens, 500)
        p = acct.price_call("gemini", "gemini-3.5-flash-lite", u, at=DEC)
        self.assertAlmostEqual(p.usd, (1000 * 0.30 + 500 * 2.50) / 1e6, places=12)
        self.assertAlmostEqual(p.parts["reasoning"], 400 * 2.50 / 1e6, places=12)

    def test_gemini_image_tokens_are_a_subset_of_prompt(self):
        u = acct.gemini_usage({"promptTokenCount": 1000, "candidatesTokenCount": 10, "promptTokensDetails": [
            {"modality": "IMAGE", "tokenCount": 774}, {"modality": "TEXT", "tokenCount": 226}]})
        self.assertEqual((u.input_tokens, u.image_tokens, u.text_tokens), (1000, 774, 226))
        p = acct.price_call("gemini", "gemini-3.5-flash-lite", u, at=DEC)
        self.assertAlmostEqual(p.usd, (1000 * 0.30 + 10 * 2.50) / 1e6, places=12)  # no 1774 tokens

    def test_gemini_cached_tokens_at_cache_rate(self):
        u = acct.gemini_usage({"promptTokenCount": 1000, "cachedContentTokenCount": 400, "candidatesTokenCount": 0})
        p = acct.price_call("gemini", "gemini-3.5-flash-lite", u, at=DEC)
        self.assertAlmostEqual(p.usd, (600 * 0.30 + 400 * 0.03) / 1e6, places=12)

    def test_gemini_tool_prompt_tokens_are_input(self):
        u = acct.gemini_usage({"promptTokenCount": 100, "toolUsePromptTokenCount": 50, "candidatesTokenCount": 5})
        self.assertEqual(u.input_tokens, 150)

    def test_openrouter_reasoning_is_inside_completion(self):
        u = acct.openrouter_usage({"prompt_tokens": 800, "completion_tokens": 500,
                                   "completion_tokens_details": {"reasoning_tokens": 200},
                                   "prompt_tokens_details": {"cached_tokens": 100}})
        self.assertEqual((u.output_tokens, u.reasoning_tokens, u.billed_output_tokens), (300, 200, 500))
        p = acct.price_call("openrouter", "google/gemini-2.5-flash-lite", u, at=DEC)
        self.assertAlmostEqual(p.usd, (700 * 0.10 + 100 * 0.01 + 500 * 0.40) / 1e6, places=12)

    def test_openrouter_reported_cost_is_confirmed(self):
        u = acct.openrouter_usage({"prompt_tokens": 800, "completion_tokens": 50})
        cost = acct.openrouter_reported_cost({"cost": 0.000123})
        p = acct.price_call("openrouter", "google/gemini-2.5-flash-lite", u, at=DEC, provider_cost=cost)
        self.assertEqual(p.cost_status, acct.COST_CONFIRMED)
        self.assertEqual(p.usd, 0.000123)
        self.assertAlmostEqual(p.usd_estimated, (800 * 0.10 + 50 * 0.40) / 1e6, places=12)
        for bad in ({"cost": "nan"}, {"cost": -1}, {}, None, {"cost": "x"}):
            self.assertIsNone(acct.openrouter_reported_cost(bad))

    def test_malformed_usage_is_zero_not_crash(self):
        u = acct.gemini_usage({"promptTokenCount": "abc", "promptTokensDetails": [None, {"modality": "IMAGE"}]})
        self.assertEqual((u.input_tokens, u.image_tokens), (0, 0))

    def test_unknown_usage_bound_uses_prompt_images_and_max_output(self):
        p = acct.unknown_usage_bound("gemini", "gemini-3.5-flash-lite", prompt_chars=3000, n_images=1,
                                     max_output_tokens=450, at=DEC)
        self.assertEqual(p.cost_status, acct.COST_UNKNOWN)
        expected_in = 1000 + 258 * 4
        self.assertAlmostEqual(p.usd, (expected_in * 0.30 + 450 * 2.50) / 1e6, places=12)
        self.assertEqual(acct.classify_http_failure(429), acct.COST_UNBILLED)
        self.assertEqual(acct.classify_http_failure(404), acct.COST_UNBILLED)
        self.assertEqual(acct.classify_http_failure(503), acct.COST_UNKNOWN)


class CoreEngineCompatTest(unittest.TestCase):
    def test_calculate_ai_cost_usd_uses_verified_tariff(self):
        self.assertAlmostEqual(ce.calculate_ai_cost_usd("gemini-3.5-flash-lite", 1000, 100, 400),
                               (1000 * 0.30 + 500 * 2.50) / 1e6, places=9)

    def test_calculate_ai_cost_usd_unknown_model_never_cheaper_than_known(self):
        self.assertGreaterEqual(ce.calculate_ai_cost_usd("modelo-inventado", 1000, 100),
                                ce.calculate_ai_cost_usd("gemini-3.8-flash", 1000, 100))


if __name__ == "__main__":
    unittest.main()
