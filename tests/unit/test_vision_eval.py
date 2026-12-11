"""5A: tools/vision_eval.py (sustituye a tools/ab_image_resolution.py). Sin red: el gateway se sustituye por dobles."""
import _harness  # noqa: F401  (debe ir primero)
import io
import json
import os
import sqlite3
import tempfile
import unittest
from unittest import mock

from PIL import Image

import core_engine as ce
from tools import vision_eval as ve


def _photo(path, size=(1200, 900)):
    Image.new("RGB", size, color=(90, 140, 200)).save(path, format="JPEG", quality=90)


def _case(cid, title="Nintendo Switch Lite turquesa", human=None, photos=("a.jpg", "b.jpg", "c.jpg")):
    return {"case_id": cid, "category": "consola", "radar_id": "switch_std_lite", "title": title,
            "description": "Con cargador", "photos": list(photos), "human": human}


class _Run(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = self.tmp.name
        for n in ("a.jpg", "b.jpg", "c.jpg"):
            _photo(os.path.join(self.dir, n))
        self.cases = os.path.join(self.dir, "cases.jsonl")
        self.write_cases([_case("c1"), _case("c2")])
        self.out = os.path.join(self.dir, "run")

    def write_cases(self, cases):
        with open(self.cases, "w", encoding="utf-8") as fh:
            for c in cases:
                fh.write(json.dumps(c, ensure_ascii=False) + "\n")

    def args(self, *extra):
        return ["run", "--cases-file", self.cases, "--out", self.out, *extra]

    def results(self):
        with open(os.path.join(self.out, "results.jsonl"), encoding="utf-8") as fh:
            return [json.loads(line) for line in fh if line.strip()]


class TestSimulated(_Run):
    def test_simulated_by_default_no_gateway_and_resumable(self):
        with mock.patch.object(ce, "ai_gateway_call", side_effect=AssertionError("sin red en simulado")), \
                mock.patch.object(ce, "get_db", side_effect=AssertionError("sin BD en simulado")):
            info = ve.main(self.args())
            rows = self.results()
            self.assertEqual(info["mode"], "simulated")
            self.assertEqual(len(rows), 2 * len(ve.ROUND1_MODELS))
            self.assertTrue(all(r["simulated"] and r["usd"] == 0.0 for r in rows))
            self.assertTrue(all(len(r["image_sha256"]) == 3 and r["image_sizes"][0] == [512, 384] for r in rows))
            ve.main(self.args())  # reanudar: no repite nada
            self.assertEqual(len(self.results()), len(rows))

    def test_cases_file_changed_is_not_reproducible(self):
        ve.main(self.args("--models", "gemini-3.5-flash-lite"))
        self.write_cases([_case("c1"), _case("c3")])
        with self.assertRaises(SystemExit):
            ve.main(self.args("--models", "gemini-3.5-flash-lite"))

    def test_round2_configs_and_missing_photos(self):
        self.write_cases([_case("c1"), _case("c9", photos=())])
        ve.main(self.args("--round", "2", "--models", "qwen/qwen3.8-flash"))
        rows = self.results()
        self.assertEqual({r["config"] for r in rows}, set(ve.ROUND2_CONFIGS))
        by = {(r["case_id"], r["config"]): r for r in rows}
        self.assertEqual(by[("c9", "d512-n3-full")]["status"], "no_photos")
        self.assertEqual(len(by[("c1", "d512-n1-crop")]["image_sha256"]), 1)
        self.assertEqual(by[("c1", "d768-n3-full")]["image_sizes"][0], [768, 576])
        with self.assertRaises(SystemExit):
            ve.main(["run", "--cases-file", self.cases, "--out", self.out + "2", "--round", "2"])  # sin finalistas

    def test_unknown_model_requires_allow(self):
        with self.assertRaises(SystemExit):
            ve.main(self.args("--models", "google/gemini-2.5-flash"))


class TestLiveGating(_Run):
    def setUp(self):
        super().setUp()
        self.conn = sqlite3.connect(":memory:", check_same_thread=False)
        ce.init_db(self.conn)
        self.addCleanup(self.conn.close)
        self.calls = []

    def fake_gateway(self, **kw):
        self.calls.append(kw)
        model = (kw["candidate_models"] or kw["openrouter_models"])[0]
        kw["meta"].update(model_used=model, provider_used="openrouter" if "/" in model else "gemini",
                          model_resolved=model + "-001")
        return {"main_product_present": True, "product": "Nintendo Switch Lite", "variant": "turquesa",
                "items": [{"name": "Nintendo Switch Lite", "qty": 1}], "authenticity": "no_verificable",
                "condition": "ok", "confidence": "alta", "evaluable": True, "notes": ""}

    def live(self, *extra, isolated="0", snapshot=None):
        snap = snapshot or {"today": 0.0, "month": 0.5, "daily_limit": 0.25, "monthly_limit": 5.0}
        with mock.patch.dict(os.environ, {"SNIPER_ISOLATED": isolated}), \
                mock.patch.object(ce, "get_db", return_value=_NoClose(self.conn)), \
                mock.patch.object(ce, "ai_budget_snapshot", return_value=snap), \
                mock.patch.object(ce, "ai_gateway_call", side_effect=self.fake_gateway):
            return ve.main(self.args("--live", *extra))

    def test_live_needs_max_usd_not_isolated_and_approval(self):
        with self.assertRaises(SystemExit):
            self.live("--approve", "x")  # sin --max-usd
        with self.assertRaises(SystemExit):
            self.live("--max-usd", "0.1", isolated="1")
        with self.assertRaises(SystemExit) as cm:
            self.live("--max-usd", "0.1")  # crea la ejecución y pide aprobación con su identificador
        run_id = json.load(open(os.path.join(self.out, "run.json"), encoding="utf-8"))["run_id"]
        self.assertIn(run_id, str(cm.exception))
        with self.assertRaises(SystemExit):
            self.live("--max-usd", "0.1", "--approve", "otro")
        self.assertEqual(self.calls, [])

    def test_live_simulated_dirs_do_not_mix(self):
        ve.main(self.args())
        with self.assertRaises(SystemExit):
            self.live("--max-usd", "0.1", "--approve", "x")

    def _approved(self, *extra, **kw):
        with self.assertRaises(SystemExit):
            self.live("--max-usd", "0.5", *extra)
        run_id = json.load(open(os.path.join(self.out, "run.json"), encoding="utf-8"))["run_id"]
        return self.live("--max-usd", "0.5", "--approve", run_id, *extra, **kw), run_id

    def test_live_uses_strict_gateway_without_cache_or_fallbacks(self):
        _info, run_id = self._approved("--models", "gemini-3.5-flash-lite", "qwen/qwen3.7-flash")
        self.assertEqual(len(self.calls), 4)
        for kw in self.calls:
            self.assertTrue(kw["strict_models"])
            self.assertEqual(kw["cache_mode"], "off")
            self.assertEqual(kw["temperature"], 0.0)
            self.assertEqual(kw["platform"], "EVAL")
            self.assertEqual(kw["call_type"], "vision_eval")
            self.assertTrue(kw["request_id"].startswith("ve" + run_id.replace("-", "") + "-"))
            self.assertEqual(len(kw["candidate_models"]) + len(kw["openrouter_models"]), 1)
            self.assertEqual(len(kw["images_b64"]), 3)
        qwen = [kw for kw in self.calls if kw["openrouter_models"]]
        self.assertEqual([kw["openrouter_models"] for kw in qwen], [["qwen/qwen3.7-flash"]] * 2)
        self.assertTrue(all(kw["candidate_models"] == [] for kw in qwen))
        rows = self.results()
        self.assertTrue(all(r["status"] == "ok" and not r["substitution"] and not r["simulated"] for r in rows))
        self.assertEqual({r["model_resolved"] for r in rows}, {"gemini-3.5-flash-lite-001", "qwen/qwen3.7-flash-001"})
        self.assertEqual(len({r["request_id"] for r in rows}), 4)
        # el mismo prompt e imágenes para los dos modelos
        self.assertEqual(len({(r["case_id"], r["prompt_sha"], tuple(r["image_sha256"])) for r in rows}), 2)

    def test_live_stops_before_call_when_run_cap_or_production_margin_is_exceeded(self):
        with self.assertRaises(SystemExit):
            self.live("--max-usd", "0.001", "--models", "gemini-3.8-flash")
        run_id = json.load(open(os.path.join(self.out, "run.json"), encoding="utf-8"))["run_id"]
        self.live("--max-usd", "0.001", "--approve", run_id, "--models", "gemini-3.8-flash")
        self.assertEqual(self.calls, [])  # cota de una llamada 3.8 (> 0,001 $) supera el tope de la ejecución
        self.live("--max-usd", "0.5", "--approve", run_id, "--models", "gemini-3.8-flash",
                  snapshot={"today": 0.13, "month": 1.0, "daily_limit": 0.25, "monthly_limit": 5.0})
        self.assertEqual(self.calls, [])  # deja 0,12 $ diarios a producción
        self.live("--max-usd", "0.5", "--approve", run_id, "--models", "gemini-3.8-flash")
        self.assertEqual(len(self.calls), 2)

    def test_budget_error_is_recorded_and_stops(self):
        def boom(**kw):
            raise ce.BudgetExceededError("Presupuesto IA diario alcanzado.")
        self.fake_gateway = boom
        _info, _rid = self._approved("--models", "gemini-3.5-flash-lite")
        rows = self.results()
        self.assertEqual([r["status"] for r in rows], ["budget"])


class _NoClose:
    def __init__(self, conn):
        self._c = conn

    def close(self):
        pass

    def __getattr__(self, name):
        return getattr(self._c, name)


class TestPlanAndSchema(unittest.TestCase):
    def test_candidates_have_verified_tariffs_and_plan_counts(self):
        import ai_accounting as acct
        for m, c in ve.CANDIDATES.items():
            self.assertIsNotNone(acct.lookup_tariff(c["provider"], m, "2026-12-11"), m)
        p = ve.plan_round(ve.ROUND1_MODELS, ve.ROUND1_CONFIGS, 50)
        self.assertEqual(p["analyses"], 200)
        self.assertGreater(p["usd_max"], p["usd_typical"])
        per = {r["model"]: r["usd_max_per_call"] for r in p["rows"]}
        self.assertGreater(per["gemini-3.8-flash"], per["gemini-3.5-flash-lite"])
        self.assertGreater(per["gemini-3.5-flash-lite"], per["qwen/qwen3.7-flash"])
        p2 = ve.plan_round(["qwen/qwen3.8-flash"], ve.ROUND2_CONFIGS, 30, hires_cases=10)
        self.assertEqual(p2["analyses"], 5 * 30 + 10)
        jan = ve.plan_round(["gemini-3.8-flash"], ve.ROUND1_CONFIGS, 10, at="2027-01-02")
        dec = ve.plan_round(["gemini-3.8-flash"], ve.ROUND1_CONFIGS, 10, at="2026-12-11")
        self.assertGreater(jan["usd_max"], dec["usd_max"])  # tarifa doble desde el 01/01/2027

    def test_validate_output_and_prompt_is_model_independent(self):
        good = {"main_product_present": True, "product": "PSP", "variant": "3004", "items": [{"name": "PSP", "qty": 1}],
                "authenticity": "original", "condition": "ok", "confidence": "media", "evaluable": True, "notes": ""}
        self.assertEqual(ve.validate_output(good), [])
        self.assertIn("valor:authenticity", ve.validate_output(dict(good, authenticity="quizá")))
        self.assertIn("falta:items", ve.validate_output({k: v for k, v in good.items() if k != "items"}))
        self.assertEqual(ve.validate_output("texto"), ["no_es_objeto"])
        self.assertNotIn("gemini", ve.build_prompt(_case("x")).lower())
        with self.assertRaises(ValueError):
            ve.parse_config("512px")


class TestScore(unittest.TestCase):
    def test_metrics_use_only_human_reference_not_model_agreement(self):
        human = {"product": "Nintendo Switch Lite", "variant": "turquesa", "evaluable": True,
                 "items": [{"name": "Nintendo Switch Lite", "qty": 1}, {"name": "Mario Kart 8", "qty": 1}],
                 "ref_value_eur": 110, "value_by_variant": {"turquesa": 110, "coral": 115}}
        cases = [_case("c1", human=human), _case("c2", human=None)]

        def row(cid, model, product, variant, items, usd=0.001):
            return {"case_id": cid, "model_requested": model, "config": "d512-n3-full", "status": "ok", "usd": usd,
                    "schema_errors": [], "attempts": [{"outcome": "ok", "latency_ms": 900}],
                    "output": {"product": product, "variant": variant, "items": items, "confidence": "alta",
                               "evaluable": True, "authenticity": "no_verificable"}}
        wrong = [{"name": "Nintendo Switch OLED", "qty": 1}]
        rows = [row("c1", "A", "Nintendo Switch OLED", "blanca", wrong),  # A y B coinciden... y fallan los dos
                row("c1", "B", "Nintendo Switch OLED", "blanca", wrong),
                row("c1", "C", "Nintendo Switch Lite", "Turquesa",
                    [{"name": "Nintendo Switch Lite", "qty": 1}, {"name": "Mario Kart 8 Deluxe", "qty": 2},
                     {"name": "Funda", "qty": 1}]),
                row("c2", "C", "PSP", "", [])]
        res = {r["model"]: r for r in ve.score_rows(rows, cases)}
        self.assertEqual(res["A"]["product_acc"], 0.0)
        self.assertEqual(res["B"]["product_variant_acc"], 0.0)
        self.assertEqual(res["C"]["product_variant_acc"], 1.0)
        self.assertEqual(res["C"]["with_reference"], 1)
        self.assertEqual(res["C"]["no_reference"], 1)
        self.assertEqual(res["C"]["items_recall"], 1.0)
        self.assertEqual(res["C"]["items_precision"], round(2 / 3, 3))
        self.assertEqual(res["C"]["items_invented"], 1)
        self.assertEqual(res["C"]["qty_mae"], 0.5)
        self.assertEqual(res["C"]["econ_mae_eur"], 0.0)
        self.assertEqual(res["A"]["econ_not_evaluable"], 1)
        self.assertEqual(res["C"]["usd_per_correct_id"], 0.002)
        self.assertEqual(res["C"]["latency_p50_ms"], 900)


class TestInventory(unittest.TestCase):
    def test_inventory_is_read_only_and_emits_anonymous_candidates(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "s.db")
            conn = sqlite3.connect(db)
            ce.init_db(conn)
            conn.execute("INSERT INTO deals (deal_id, radar_id, title, image_urls_json, status) VALUES "
                         "('WAL_1', 'psp_consoles', 'PSP 3000 llamar al 600123123', '[\"https://x/1.jpg\"]', 'bought')")
            conn.commit()
            conn.close()
            kits = os.path.join(tmp, "kits", "k1")
            os.makedirs(kits)
            _photo(os.path.join(kits, "foto_1.jpg"))
            out = os.path.join(tmp, "cand.jsonl")
            with mock.patch.object(ce.HTTP_SESSION, "get", side_effect=AssertionError("sin descargas")):
                rep = ve.main(["inventory", "--db", db, "--kits", os.path.join(tmp, "kits"), "--emit-candidates", out])
            self.assertEqual(rep["fotos_locales"], 1)
            cand = [json.loads(line) for line in open(out, encoding="utf-8")]
        self.assertEqual(len(cand), 1)
        self.assertNotIn("600123123", cand[0]["title"])
        self.assertIsNone(cand[0]["human"])
        self.assertEqual(cand[0]["photos"], [])


if __name__ == "__main__":
    unittest.main()
