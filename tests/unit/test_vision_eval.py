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


class _Live(_Run):
    def setUp(self):
        super().setUp()
        self.conn = sqlite3.connect(":memory:", check_same_thread=False)
        ce.init_db(self.conn)
        self.addCleanup(self.conn.close)
        self.calls = []
        self.upstream = "Featherless"
        patch = mock.patch.object(ce, "DB_PATH", os.path.join(self.dir, "s.db"))  # registro de gasto del experimento
        patch.start()
        self.addCleanup(patch.stop)

    def fake_gateway(self, **kw):
        self.calls.append(kw)
        model = (kw["candidate_models"] or kw["openrouter_models"])[0]
        kw["meta"].update(model_used=model, provider_used="openrouter" if "/" in model else "gemini",
                          model_resolved=model + "-001", upstream_provider=self.upstream if "/" in model else None)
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


class TestLiveGating(_Live):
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
        _info, run_id = self._approved("--models", "gemini-3.5-flash-lite", "qwen/qwen3.8-flash")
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
        self.assertEqual([kw["openrouter_models"] for kw in qwen], [["qwen/qwen3.8-flash"]] * 2)
        for kw in qwen:
            self.assertEqual(kw["openrouter_provider"], {"data_collection": "deny", "zdr": True,
                                                         "allow_fallbacks": False, "only": ["featherless"]})
            self.assertEqual(kw["openrouter_reasoning"], {"enabled": False})
        self.assertTrue(all("openrouter_provider" not in kw for kw in self.calls if kw["candidate_models"]))
        self.assertTrue(all(kw["candidate_models"] == [] for kw in qwen))
        rows = self.results()
        self.assertTrue(all(r["status"] == "ok" and not r["substitution"] and not r["simulated"] for r in rows))
        self.assertEqual({r["model_resolved"] for r in rows}, {"gemini-3.5-flash-lite-001", "qwen/qwen3.8-flash-001"})
        self.assertEqual({(r["model_used"], r["upstream_provider"]) for r in rows},
                         {("gemini-3.5-flash-lite", None), ("qwen/qwen3.8-flash", "Featherless")})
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


class TestExperimentCap(_Live):
    """5B.1: el tope conjunto de 1 $ no lo amplía ningún argumento, cuenta reintentos y reservas, y sobrevive a la
    retención de ai_cost_log."""

    def spend(self, usd, request_id="veaaaa-00001", created="2026-01-05 10:00:00"):
        self.conn.execute("INSERT INTO ai_cost_log (platform, model, call_type, usd, request_id, created_at, cost_status)"
                          " VALUES ('EVAL', 'm', 'vision_eval', ?, ?, ?, 'estimated')", (usd, request_id, created))
        self.conn.commit()

    def approved_id(self, *extra):
        with self.assertRaises(SystemExit):
            self.live("--max-usd", "1", *extra)
        return json.load(open(os.path.join(self.out, "run.json"), encoding="utf-8"))["run_id"]

    def test_max_usd_above_experiment_cap_is_rejected(self):
        with self.assertRaises(SystemExit):
            self.live("--max-usd", "1.01")

    def test_spend_of_previous_runs_and_pending_reservations_count(self):
        run_id = self.approved_id("--models", "gemini-3.5-flash-lite")
        self.spend(0.9999)
        self.live("--max-usd", "1", "--approve", run_id, "--models", "gemini-3.5-flash-lite")
        self.assertEqual(self.calls, [])
        self.conn.execute("DELETE FROM ai_cost_log")
        self.conn.execute("INSERT INTO ai_budget_reservations (reservation_id, created_at, expires_at, usd_reserved,"
                          " status, call_type) VALUES ('r', '2026-01-05 10:00:00', 0, 0.9999, 'pending', 'vision_eval')")
        self.conn.commit()
        self.live("--max-usd", "1", "--approve", run_id, "--models", "gemini-3.5-flash-lite")
        self.assertEqual(self.calls, [])

    def test_ledger_survives_cost_log_pruning(self):
        with open(ve._ledger_path(ce.DB_PATH), "w", encoding="utf-8") as fh:
            json.dump({"veold": 0.9999}, fh)
        run_id = self.approved_id("--models", "gemini-3.5-flash-lite")
        self.live("--max-usd", "1", "--approve", run_id, "--models", "gemini-3.5-flash-lite")
        self.assertEqual(self.calls, [])

    def test_damaged_ledger_stops(self):
        run_id = self.approved_id()
        with open(ve._ledger_path(ce.DB_PATH), "w", encoding="utf-8") as fh:
            fh.write("{")
        with self.assertRaises(SystemExit):
            self.live("--max-usd", "1", "--approve", run_id)
        self.assertEqual(self.calls, [])

    def test_daily_cap_and_margins_cannot_be_lowered(self):
        run_id = self.approved_id("--models", "gemini-3.5-flash-lite")
        args = ("--max-usd", "1", "--approve", run_id, "--models", "gemini-3.5-flash-lite",
                "--keep-daily-usd", "0", "--keep-monthly-usd", "0")
        self.live(*args, snapshot={"today": 0.129, "month": 0.0, "daily_limit": 0.25, "monthly_limit": 5.0})
        self.live(*args, snapshot={"today": 0.0, "month": 3.999, "daily_limit": 0.25, "monthly_limit": 5.0})
        now = ce._ai_budget_now().strftime("%Y-%m-%d %H:%M:%S")
        self.spend(0.0999, created=now)
        self.live(*args)
        self.assertEqual(self.calls, [])

    def test_real_gateway_with_timeouts_and_retries_never_exceeds_cap(self):
        """Gateway real y HTTP doble: cada intento sin uso se carga por su cota; repetir errores no pasa del tope."""
        self.write_cases([_case(f"c{i:02d}") for i in range(12)])
        cap, posts = 0.03, []

        def post(*a, **k):
            posts.append(1)
            raise ce.std_requests.Timeout("sin respuesta")
        snap = {"today": 0.0, "month": 0.0, "daily_limit": 0.25, "monthly_limit": 5.0}
        with mock.patch.object(ve, "EXPERIMENT_CAP_USD", cap), \
                mock.patch.dict(os.environ, {"SNIPER_ISOLATED": "0"}), \
                mock.patch.object(ce, "get_db", return_value=_NoClose(self.conn)), \
                mock.patch.object(ce, "ai_budget_snapshot", return_value=snap), \
                mock.patch.object(ce, "GEMINI_API_KEY", "x"), \
                mock.patch.object(ce._MODEL_BREAKER, "allow", return_value=True), \
                mock.patch.object(ce._AI_HTTP_SESSION, "post", side_effect=post):
            base = self.args("--live", "--max-usd", "0.03", "--models", "gemini-3.5-flash-lite", "--retry-errors")
            with self.assertRaises(SystemExit):
                ve.main(base)
            run_id = json.load(open(os.path.join(self.out, "run.json"), encoding="utf-8"))["run_id"]
            for _ in range(4):
                ve.main(base + ["--approve", run_id])
            total = ve.experiment_spent(self.conn, ve._read_ledger(ve._ledger_path(ce.DB_PATH)))
        self.assertGreater(len(posts), 1)
        self.assertLess(len(posts), 12)
        self.assertGreater(total, 0)
        self.assertLessEqual(total, cap)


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
        self.assertEqual(ve.ROUND1_MODELS, ["gemini-3.5-flash-lite", "gemini-3.8-flash", "qwen/qwen3.8-flash"])
        self.assertEqual(p["analyses"], 150)
        self.assertGreater(p["usd_max"], p["usd_typical"])
        per = {r["model"]: r["usd_max_per_call"] for r in p["rows"]}
        self.assertGreater(per["gemini-3.8-flash"], per["gemini-3.5-flash-lite"])
        self.assertGreater(per["gemini-3.5-flash-lite"], per["qwen/qwen3.8-flash"])
        p2 = ve.plan_round(["qwen/qwen3.8-flash"], ve.ROUND2_CONFIGS, 30, hires_cases=10)
        self.assertEqual(p2["analyses"], 5 * 30 + 10)
        jan = ve.plan_round(["gemini-3.8-flash"], ve.ROUND1_CONFIGS, 10, at="2027-01-02")
        dec = ve.plan_round(["gemini-3.8-flash"], ve.ROUND1_CONFIGS, 10, at="2026-12-11")
        self.assertGreater(jan["usd_max"], dec["usd_max"])  # tarifa doble desde el 01/01/2027

    def test_validate_output_and_prompt_is_model_independent(self):
        good = {"main_product_present": True, "product": "PSP", "variant": "3004",
                "items": [{"name": "PSP", "category": "consola", "qty": 1, "inclusion": "confirmada", "photos": [1]}],
                "authenticity": "original", "condition": "ok", "confidence": "media", "evaluable": True, "notes": ""}
        self.assertEqual(ve.validate_output(good), [])
        self.assertIn("valor:authenticity", ve.validate_output(dict(good, authenticity="quizá")))
        self.assertIn("falta:items", ve.validate_output({k: v for k, v in good.items() if k != "items"}))
        self.assertEqual(ve.validate_output("texto"), ["no_es_objeto"])
        bad = dict(good["items"][0], category="caja", qty=0, box="quizá")
        bad.pop("photos")
        self.assertEqual(ve.validate_output(dict(good, items=[bad])),
                         ["items:falta:photos", "items:tipo:qty", "items:valor:box", "items:valor:category"])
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


class TestPlanSample(unittest.TestCase):
    def test_sample_plan_uses_real_photo_count_and_is_not_below_gateway_bound(self):
        three, one = _case("a"), _case("b", photos=("a.jpg",))
        p = ve.plan_sample([three, one, _case("c", photos=())], ["qwen/qwen3.7-flash"], ["d512-n3-full"])
        self.assertEqual(p["analyses"], 2)
        floor = sum(ve.gateway_bound_usd("qwen/qwen3.7-flash", len(ve.build_prompt(dict(c, _n_images=n))), n)
                    for c, n in ((three, 3), (one, 1)))
        self.assertGreaterEqual(p["rows"][0]["usd_max"] + 1e-4, floor)


class TestScoreUnknown(unittest.TestCase):
    def test_unknown_fields_are_not_scored(self):
        human = {"product": "PSP", "variant": "", "variant_unknown": True, "items_unknown": True, "items": [],
                 "evaluable": True}
        row = {"case_id": "c1", "model_requested": "A", "config": "d512-n3-full", "status": "ok", "usd": 0,
               "output": {"product": "PSP", "variant": "3004", "items": [{"name": "PSP", "qty": 1}]}}
        res = ve.score_rows([row], [_case("c1", human=human)])[0]
        self.assertEqual((res["product_acc"], res["product_variant_acc"], res["items_precision"]), (1.0, None, None))
        res = ve.score_rows([row], [_case("c1", human=dict(human, product=""))])[0]
        self.assertIsNone(res["product_acc"])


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


class TestRestrictions(_Live):
    def test_excluded_candidate_is_never_run_even_with_allow(self):
        with self.assertRaises(SystemExit) as cm:
            ve.main(self.args("--models", "qwen/qwen3.7-flash", "--allow-model"))
        self.assertIn("zdr", str(cm.exception))
        self.assertFalse(os.path.exists(os.path.join(self.out, "run.json")))

    def test_unexpected_upstream_provider_stops_the_run(self):
        self.upstream = "Alibaba"
        with self.assertRaises(SystemExit):
            self.live("--max-usd", "0.5", "--models", "qwen/qwen3.8-flash")
        run_id = json.load(open(os.path.join(self.out, "run.json"), encoding="utf-8"))["run_id"]
        self.live("--max-usd", "0.5", "--approve", run_id, "--models", "qwen/qwen3.8-flash")
        self.assertEqual(len(self.calls), 1)

    def test_prompt_never_carries_references_or_buyer_information(self):
        secret = {"product": "PRODUCTOSECRETO", "items": [{"name": "JUEGOSECRETO", "qty": 1}], "notes": "NOTASECRETA"}
        case = dict(_case("c1", human=secret), buyer=secret, assistant_draft=secret, price=123456)
        prompt = ve.build_prompt(case)
        for word in ("PRODUCTOSECRETO", "JUEGOSECRETO", "NOTASECRETA", "123456"):
            self.assertNotIn(word, prompt)


class TestGatewayEvalOptions(unittest.TestCase):
    """Cuerpo real de la petición HTTP: las opciones de evaluación no tocan las llamadas de producción."""

    def setUp(self):
        self.conn = sqlite3.connect(":memory:", check_same_thread=False)
        ce.init_db(self.conn)
        self.addCleanup(self.conn.close)

    def payload(self, **kw):
        sent = []

        def post(url, json=None, **_):
            sent.append(json)
            raise ce.std_requests.Timeout("sin red")
        with mock.patch.object(ce, "GEMINI_API_KEY", "x"), mock.patch.object(ce, "OPENROUTER_API_KEY", "y"), \
                mock.patch.object(ce._MODEL_BREAKER, "allow", return_value=True), \
                mock.patch.object(ce._MODEL_BREAKER, "record_failure"), \
                mock.patch.object(ce._AI_HTTP_SESSION, "post", side_effect=post):
            ce.ai_gateway_call(prompt="hola", conn=self.conn, strict_models=True, cache_mode="off",
                               enforce_budget=False, **kw)
        return sent[0]

    def test_provider_block_and_reasoning_only_when_passed(self):
        opts = ve.openrouter_options("qwen/qwen3.8-flash")
        body = self.payload(openrouter_models=["qwen/qwen3.8-flash"], call_type="vision_eval", max_tokens=2000, **opts)
        self.assertEqual(body["provider"]["only"], ["featherless"])
        self.assertEqual((body["provider"]["zdr"], body["provider"]["data_collection"],
                          body["provider"]["allow_fallbacks"]), (True, "deny", False))
        self.assertEqual((body["reasoning"], body["max_tokens"]), ({"enabled": False}, 2000))
        plain = self.payload(openrouter_models=["openai/gpt-4o-mini"], call_type="vision", max_tokens=2000)
        self.assertNotIn("provider", plain)
        self.assertNotIn("reasoning", plain)
        self.assertEqual(plain["max_tokens"], 500)

    def test_output_limits_only_grow_for_evaluations(self):
        def cap(model, call_type):
            body = self.payload(candidate_models=[model], call_type=call_type, max_tokens=9999)
            return body["generationConfig"]["maxOutputTokens"]
        self.assertEqual(cap("gemini-3.5-flash-lite", "vision"), 500)
        self.assertEqual(cap("gemini-3.5-flash-lite", "vision_eval"), ce.VISION_EVAL_MAX_OUTPUT_TOKENS)
        self.assertEqual(cap("gemini-3.8-flash", "vision"), ce.GEMINI_NON_LITE_MAX_OUTPUT_TOKENS)
        self.assertEqual(cap("gemini-3.8-flash", "vision_eval"), ce.VISION_EVAL_THINKING_OUTPUT_TOKENS)
        self.assertNotIn("thinkingConfig", self.payload(candidate_models=["gemini-3.8-flash"],
                                                        call_type="vision_eval")["generationConfig"])


def _item(name, category="juego", qty=1, inclusion="confirmada", **extra):
    return dict({"name": name, "category": category, "qty": qty, "inclusion": inclusion, "photos": [1]}, **extra)


class TestInventoryMetrics(unittest.TestCase):
    TRUTH = [{"name": "Nintendo Switch Lite", "category": "consola", "qty": 1},
             {"name": "Animal Crossing New Leaf", "category": "juego", "qty": 1},
             {"name": "Splatoon 2", "category": "juego", "qty": 1},
             {"name": "Funda", "category": "accesorio", "qty": 2},
             {"name": "Caja de Mario Kart 8", "category": "embalaje", "qty": 1}]

    def test_each_kind_of_error_is_counted_once(self):
        pred = [_item("Nintendo Switch OLED", "consola"),            # variante incorrecta
                _item("Animal Crossing"),                            # solo la saga
                _item("Splatoon 3"),                                 # otro juego: omite el 2 e inventa el 3
                _item("Funda", "accesorio", qty=1),                  # cantidad
                _item("Funda", "accesorio", qty=1),                  # duplicado entre fotos
                _item("Caja de Mario Kart 8", "juego")]              # caja tomada por juego
        m, qty, detail = ve.score_items(pred, self.TRUTH, partial=False)
        self.assertEqual(m["variant_wrong"], 1)
        self.assertEqual(m["items_title_incomplete"], 1)
        self.assertEqual(m["items_invented"], 1)
        self.assertEqual(m["items_duplicated"], 1)
        self.assertEqual(m["category_confused"], 1)
        self.assertEqual((m["items_true"], m["items_matched"], m["items_omitted"]), (5, 3, 2))
        self.assertEqual(sorted(qty), [0, 0, 1])
        self.assertIn("Splatoon 2", detail["omitted"])

    def test_partial_reference_does_not_judge_extras(self):
        m, _q, _d = ve.score_items([_item("Zelda Skyward Sword")], [], partial=True)
        self.assertEqual((m["items_invented"], m["items_unjudged"], m["precision_den"]), (0, 1, 0))

    def test_excluded_items(self):
        truth = [{"name": "Dock", "category": "accesorio", "qty": 1, "inclusion": "excluida"},
                 {"name": "Cargador", "category": "accesorio", "qty": 1, "inclusion": "confirmada"}]
        pred = [_item("Dock", "accesorio"), _item("Cargador", "accesorio", inclusion="excluida"),
                _item("Mario Party", inclusion="excluida")]
        m, _q, _d = ve.score_items(pred, truth, partial=False)
        self.assertEqual(m["inclusion_wrong"], 2)
        self.assertEqual((m["items_true"], m["items_matched"], m["items_invented"]), (1, 0, 0))

    def test_reference_sources_are_never_mixed(self):
        draft = {"product": "PSP", "evaluable": True, "items_unknown": False,
                 "items": [{"name": "PSP", "category": "consola", "qty": 1}]}
        case = dict(_case("c1"), human=None, assistant_draft=draft, buyer=None)
        row = {"case_id": "c1", "model_requested": "A", "config": "d512-n3-full", "status": "ok", "usd": 0,
               "output": {"product": "PSP", "confidence": "alta", "items": [_item("PSP", "consola")]}}
        human = ve.score_rows([row], [case], "human")[0]
        self.assertEqual((human.get("with_reference", 0), human["no_reference"], human["items_recall"]), (0, 1, None))
        self.assertEqual(ve.score_rows([row], [case], "assistant_draft")[0]["items_recall"], 1.0)
        self.assertEqual(ve.score_rows([row], [case], "buyer")[0]["no_reference"], 1)


class TestPilot(unittest.TestCase):
    def test_pilot_keeps_sources_apart_redacts_and_strips_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            sample = os.path.join(tmp, "s")
            os.makedirs(os.path.join(sample, "fotos"))
            exif = Image.Exif()
            exif[0x010F] = "FabricanteSecreto"
            Image.new("RGB", (200, 100), (250, 250, 250)).save(os.path.join(sample, "fotos", "a.jpg"), exif=exif,
                                                              comment=b"comentario-secreto")
            with open(os.path.join(sample, "casos_vision.jsonl"), "w", encoding="utf-8") as fh:
                for cid in ("V-1", "V-2"):
                    fh.write(json.dumps({"case_id": cid, "stratum": "lote", "title": "Lote llamar 600123123",
                                         "description": "", "photos": ["fotos/a.jpg"], "human": None}) + "\n")
            draft = {"draft": {"evaluable": "si", "product": "PSP", "items_unknown": False, "variant_unknown": False,
                               "items": [{"name": "PSP", "type": "consola", "qty": 1}]}, "saved": None}
            paths = {k: os.path.join(tmp, k + ".json") for k in ("drafts", "spec", "human")}
            with open(paths["drafts"], "w", encoding="utf-8") as fh:
                json.dump({"store": {"vision": {"V-1": draft, "V-2": draft}}}, fh)
            with open(paths["spec"], "w", encoding="utf-8") as fh:
                json.dump({"cases": ["V-1", "V-2"], "buyer_cases": ["V-2"],
                           "redact": {"V-1": {"1": [[0.0, 0.0, 0.5, 1.0]]}}}, fh)
            with open(paths["human"], "w", encoding="utf-8") as fh:  # sin firma: no cuenta como humana
                fh.write(json.dumps({"case_id": "V-1", "human": {"product": "Prueba", "labeler": ""}}) + "\n")
            out = os.path.join(tmp, "out")
            rep = ve.main(["pilot", "--sample", sample, "--drafts", paths["drafts"], "--spec", paths["spec"],
                           "--human", paths["human"], "--out", out])
            cases = {c["case_id"]: c for c in ve.load_cases(os.path.join(out, "casos_piloto.jsonl"))}
            self.assertEqual(rep["unsigned_human_ignored"], ["V-1"])
            self.assertEqual(rep["references"], {"propuesta_sin_verificar": 1, "comprador_sin_verificar": 1})
            self.assertIsNone(cases["V-1"]["human"])
            self.assertIsNone(cases["V-2"]["assistant_draft"])
            self.assertEqual(cases["V-2"]["buyer"]["items"][0]["category"], "consola")
            self.assertNotIn("600123123", cases["V-1"]["title"])
            photo = os.path.join(out, cases["V-1"]["photos"][0])
            with Image.open(photo) as im:
                self.assertEqual(len(im.getexif()), 0)
                self.assertNotIn("comment", im.info)
                self.assertLess(sum(im.getpixel((20, 50))), 40)    # tapado
                self.assertGreater(sum(im.getpixel((180, 50))), 700)
            with open(photo, "rb") as fh:
                self.assertNotIn(b"secreto", fh.read().lower())


if __name__ == "__main__":
    unittest.main()
