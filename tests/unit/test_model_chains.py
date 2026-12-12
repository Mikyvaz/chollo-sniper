import _harness  # noqa: F401  (aislamiento: sin red, BD copiada, sin secretos)

import pathlib
import unittest

import core_engine as ce

OBSOLETE = ('"gemini-flash-lite-latest"', '"google/gemini-2.5-flash"')


class TestModelChains(unittest.TestCase):
    def test_no_obsolete_model_in_any_call_chain(self):
        app = pathlib.Path(ce.__file__).parent
        for name in ("core_engine.py", "bot.py"):
            source = (app / name).read_text(encoding="utf-8")
            for model in OBSOLETE:
                self.assertNotIn(model, source, (name, model))

    def test_backups_remain(self):
        self.assertEqual(ce.PRESCREEN_GEMINI_CHAIN, ("gemini-3.5-flash-lite",))
        self.assertEqual(ce.PRESCREEN_OPENROUTER_CHAIN, ("google/gemini-2.5-flash-lite", "openai/gpt-4o-mini"))

    def test_complex_lot_keeps_an_available_openrouter_backup(self):
        target = {"ai_model": {"pro_model_enabled": True}}
        for t in (target, {}):
            pair = ce.select_multimodal_model(200.0, "Lote consola con juegos", "", target=t, budget_status="NORMAL")
            self.assertEqual(pair.openrouter_model, "google/gemini-2.5-flash-lite")


if __name__ == "__main__":
    unittest.main()
