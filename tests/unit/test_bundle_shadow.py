# -*- coding: utf-8 -*-
"""6C.1 y 6C.2 · Lotes en sombra tras la Puerta 2 (sin red y sin IA).

FIXTURES SINTÉTICAS: anuncios, fotos, precios y respuestas del modelo escritos a mano."""
import _harness  # noqa: F401

import ast
import copy
import io
import json
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stdout
from unittest import mock

from PIL import Image

import bundle_engine as be
import bundle_shadow as bs
import catalog_intel as ci
import core_engine as ce
import vision_adapter as va

TARGET = {"id": "new_3ds_family", "name": "New 3DS", "enabled": True, "product_kind": "console",
          "platforms": ["wallapop"], "min_profit_eur": 30}
ON = {"targets": [TARGET], "bundles": {"vision_adapter": True, "catalog_queue": True}}
TITLE, DESC = "New Nintendo 3DS XL + juegos", "Con Pokemon X y Mario Kart 7. Llamar al 600111222"
VISION = {"main_product_present": True, "product": "New Nintendo 3DS XL", "variant": "", "authenticity": "no_verificable",
          "condition": "ok", "confidence": "alta", "evaluable": True, "notes": "", "items": [
              {"name": n, "category": c, "qty": 1, "inclusion": "confirmada", "photos": [1], "platform": "Nintendo 3DS"}
              for n, c in (("New Nintendo 3DS XL", "consola"), ("Pokémon X", "juego"), ("Mario Kart 7", "juego"))]}
MODEL = "gemini-3.5-flash-lite"


def photo():
    out = io.BytesIO()
    Image.new("RGB", (900, 600), (40, 80, 120)).save(out, format="JPEG")
    return out.getvalue()


def gemini(payload, status=200, finish="STOP"):
    body = {"candidates": [{"finishReason": finish, "content": {"parts": [{"text": json.dumps(payload)}]}}],
            "modelVersion": MODEL, "usageMetadata": {"promptTokenCount": 2000, "candidatesTokenCount": 400}}
    return mock.Mock(status_code=status, headers={}, text=json.dumps(body), json=mock.Mock(return_value=body))


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "s.db")
        self.conn = self.connect()
        with mock.patch("core_engine.threading.Thread"), redirect_stdout(io.StringIO()):
            ce.init_db(self.conn)
        self.conn.execute("INSERT INTO cex_catalog_mirror (box_id, box_name, category_name, cash_price, voucher_price, "
                          "sell_price, last_synced) VALUES ('C1','New Nintendo 3DS XL Negra, Sin Caja','3DS Consolas',"
                          "70,99,160,CURRENT_TIMESTAMP)")
        self.conn.commit()
        bs._logged_errors.clear()
        self.post = mock.Mock(side_effect=lambda *a, **k: gemini(VISION))
        snap = {"today": 0.05, "month": 1.0, "daily_limit": 0.25, "monthly_limit": 100.0}
        for p in (mock.patch.object(ce, "get_db", side_effect=lambda *a, **k: self.connect()),
                  mock.patch.object(ce, "GEMINI_API_KEY", "clave-de-prueba"),
                  mock.patch.object(ce, "OPENROUTER_API_KEY", "clave-de-prueba"),
                  mock.patch.object(ce, "_MODEL_BREAKER", ce.ModelBreaker()),
                  mock.patch.object(ce, "ai_budget_snapshot", side_effect=lambda _c: dict(snap, **self.snap)),
                  mock.patch.object(ce._AI_HTTP_SESSION, "post", self.post),
                  mock.patch.object(bs, "START_DELAY_S", 0.0),
                  mock.patch.object(bs, "_WORKER", bs._Worker())):
            p.start()
            self.addCleanup(p.stop)
        self.snap = {}

    def tearDown(self):
        self.conn.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    def connect(self):
        return sqlite3.connect(self.path, timeout=30)

    def send(self, config=ON, outcome=None, ai_data=None, item_id="1", photos=None, price=90, target=TARGET):
        """Lo mismo que hace el escáner; espera a que termine el hilo."""
        outcome = {"bundle": {"cand": True, "type": "console_with_extras"}} if outcome is None else outcome
        with redirect_stdout(io.StringIO()) as out:
            r = bs.after_gate2(outcome, "WALLAPOP", item_id, TITLE, DESC, price, price + 7, target, config,
                               [photo()] if photos is None else photos,
                               {"score_confidence": "alta"} if ai_data is None else ai_data)
            bs._WORKER.join()
        self.out = out.getvalue()
        return r

    def evaluations(self):
        return self.conn.execute("SELECT source, summary_json FROM bundle_evaluations ORDER BY id").fetchall()

    def count(self, table):
        if not self.conn.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (table,)).fetchone():
            return 0
        return self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


class TestInterruptores(Base):
    def test_apagada_por_defecto_y_solo_con_true(self):
        for bundles in (None, {}, {"vision_adapter": False}, {"vision_adapter": "true", "catalog_queue": 1}):
            cfg = {"targets": [TARGET]} if bundles is None else {"targets": [TARGET], "bundles": bundles}
            self.assertFalse(va.adapter_enabled(cfg))
            self.assertFalse(bs.catalog_queue_enabled(cfg))
            outcome = {"bundle": {"cand": True}}
            self.assertIsNone(self.send(cfg, outcome=outcome))
            self.assertEqual(outcome, {"bundle": {"cand": True}})
        self.assertIsNone(bs._WORKER._thread)            # ni siquiera hay hilo
        self.assertEqual(self.count("bundle_evaluations"), 0)
        self.post.assert_not_called()

    def test_config_del_repositorio_preparada(self):
        with open(os.path.join(_harness._ROOT, "config.json"), encoding="utf-8") as f:
            cfg = json.load(f)
        self.assertTrue(va.adapter_enabled(cfg))
        self.assertTrue(bs.catalog_queue_enabled(cfg))
        pol = ci.expansion_policy(cfg)
        self.assertEqual((pol["enabled"], pol["max_queries_per_run"], pol["max_queries_per_day"]), (True, 5, 10))
        self.assertIs(cfg["lot_search"]["enabled"], False)
        self.assertEqual((len(cfg["targets"]), sum(1 for t in cfg["targets"] if t.get("enabled", True))), (26, 11))

    def test_solo_candidatos_a_lote_con_veredicto(self):
        for outcome in ({}, {"bundle": None}, {"bundle": {"cand": False}}, None):
            self.assertIsNone(bs.after_gate2(outcome, "WALLAPOP", "1", TITLE, DESC, 90, 97, TARGET, ON, [photo()],
                                             {"score_confidence": "alta"}))
        for ai_data in ({"_api_error": True}, "texto", []):
            self.assertIsNone(self.send(ai_data=ai_data))
        self.post.assert_not_called()


class TestEvaluacionEnSombra(Base):
    def test_vision_adaptador_motor_y_persistencia(self):
        outcome = {"bundle": {"cand": True, "type": "console_with_extras"}, "deal": "intacto"}
        ai_data = {"score_confidence": "alta", "precio_optimo_venta": 140}
        before = copy.deepcopy(ai_data)
        tables = ("deals", "ai_eval_cache", "notification_outbox", "radar_evaluations")
        counts = {t: self.count(t) for t in tables}
        self.assertEqual(self.send(outcome=outcome, ai_data=ai_data), "queued")
        # lo real no cambia: ni el veredicto ni sus tablas
        self.assertEqual(ai_data, before)
        self.assertEqual(outcome, {"bundle": {"cand": True, "type": "console_with_extras", "v2": "queued"},
                                   "deal": "intacto"})
        self.assertEqual({t: self.count(t) for t in tables}, counts)
        (source, summary), = self.evaluations()
        self.assertEqual(source, "vision_shadow")
        s = json.loads(summary)
        self.assertEqual(s["vision"]["status"], "ok")
        self.assertEqual(s["vision"]["prompt"], "veval-v2-inventario-2026.12.12")
        products = [r[0] for r in self.conn.execute("SELECT product FROM bundle_items")]
        self.assertIn("Pokémon X", products)
        self.assertIn("Mario Kart 7", products)

    def test_una_peticion_a_flash_lite_sin_datos_de_contacto_ni_thinking(self):
        self.send(photos=[photo()] * 5)
        (args, kw), = self.post.call_args_list
        self.assertIn(f"/models/{MODEL}:", args[0])
        payload = json.dumps(kw["json"], ensure_ascii=False)
        self.assertNotIn("thinkingConfig", payload)
        self.assertNotIn("600111222", payload)
        self.assertEqual(payload.count("image/jpeg"), bs.MAX_PHOTOS)
        self.assertEqual(kw["json"]["generationConfig"]["maxOutputTokens"], 1500)
        row = self.conn.execute("SELECT call_type, item_key, radar_id, outcome FROM ai_cost_log").fetchone()
        self.assertEqual(row, ("lot_shadow", "WALLAPOP:1", "new_3ds_family", "ok"))

    def test_reevaluar_el_mismo_anuncio_no_paga_dos_veces_ni_duplica(self):
        self.send()
        self.send(price=80)                               # rebaja: mismas fotos y texto
        self.assertEqual(self.post.call_count, 1)
        self.assertEqual(len(self.evaluations()), 1)
        self.assertEqual(json.loads(self.evaluations()[0][1])["vision"]["status"], "cache")

    def test_compacta_sin_texto_del_anuncio(self):
        self.send()
        blob = json.dumps(self.conn.execute("SELECT detection_json, strategies_json, summary_json FROM bundle_evaluations")
                          .fetchall() + self.conn.execute("SELECT evidence_json, valuation_json, provenance_json FROM "
                                                          "bundle_items").fetchall(), ensure_ascii=False)
        self.assertNotIn("600111222", blob)
        self.assertLess(len(blob), 12000)
        strat = json.loads(self.conn.execute("SELECT strategies_json FROM bundle_evaluations").fetchone()[0])
        self.assertEqual(sorted(strat), ["A_cex_cash", "B_p2p", "C_hybrid"])


class TestAislamientoDeFallos(Base):
    def test_un_fallo_en_cada_paso_no_sale(self):
        steps = ((ce, "ai_gateway_call"), (va, "inventory_for_listing"), (be, "evaluate"), (be, "save_evaluation"),
                 (ci, "enqueue"), (ce, "get_db"), (bs, "radar_kind"))
        for i, (mod, name) in enumerate(steps):
            with self.subTest(name), mock.patch.object(mod, name, side_effect=RuntimeError("roto")):
                self.assertEqual(self.send(item_id=f"f{i}"), "queued")
                self.assertTrue(bs._WORKER._thread.is_alive())
        self.assertEqual(self.send(item_id="ok"), "queued")      # el hilo sigue sirviendo
        self.assertGreaterEqual(len(self.evaluations()), 1)

    def test_datos_imposibles_no_lanzan_en_el_escaner(self):
        with redirect_stdout(io.StringIO()):
            self.assertIsNone(bs.after_gate2({"bundle": {"cand": True}}, "WALLAPOP", "1", TITLE, DESC, "x", 1, TARGET,
                                             ON, [photo()], {"a": 1}))
            self.assertIsNone(bs.after_gate2({"bundle": {"cand": True}}, "WALLAPOP", "1", TITLE, DESC, 1, 1, None,
                                             ON, [photo()], {"a": 1}))

    def test_respuesta_rota_del_modelo_queda_en_texto(self):
        self.post.side_effect = lambda *a, **k: gemini(VISION, status=503)
        self.send()
        (source, summary), = self.evaluations()
        self.assertEqual(source, "text_shadow")
        self.assertTrue(json.loads(summary)["vision"]["status"].startswith("error:"))

    def test_no_espera_al_modelo(self):
        gate = threading.Event()
        self.post.side_effect = lambda *a, **k: (gate.wait(10), gemini(VISION))[1]
        outcome = {"bundle": {"cand": True}}
        started = time.monotonic()
        with redirect_stdout(io.StringIO()):
            r = bs.after_gate2(outcome, "WALLAPOP", "1", TITLE, DESC, 90, 97, TARGET, ON, [photo()], {"a": 1})
            elapsed = time.monotonic() - started
            gate.set()
            bs._WORKER.join()
        self.assertEqual(r, "queued")
        self.assertLess(elapsed, 0.5)

    def test_cola_llena_descarta(self):
        worker = bs._Worker()
        with mock.patch.object(bs, "_WORKER", worker), mock.patch.object(bs.threading, "Thread"):
            for _ in range(bs.QUEUE_MAX):
                self.assertEqual(bs.after_gate2({"bundle": {"cand": True}}, "WALLAPOP", "1", TITLE, DESC, 90, 97, TARGET,
                                                ON, [], {"a": 1}), "queued")
            self.assertEqual(bs.after_gate2({"bundle": {"cand": True}}, "WALLAPOP", "1", TITLE, DESC, 90, 97, TARGET,
                                            ON, [], {"a": 1}), "queue_full")

    def test_los_fallos_no_abren_el_cortacircuitos_de_la_puerta_2(self):
        self.post.side_effect = ce.std_requests.Timeout("simulado")
        for i in range(5):
            self.send(item_id=str(i), photos=[photo() + bytes([i])])
        self.assertTrue(ce._MODEL_BREAKER.allow(MODEL))
        # y si producción lo abre, la sombra lo respeta
        for _ in range(3):
            ce._MODEL_BREAKER.record_failure(MODEL)
        self.post.reset_mock()
        self.send(item_id="9")
        self.post.assert_not_called()
        self.assertFalse(ce._MODEL_BREAKER.allow(MODEL))


class TestPresupuesto(Base):
    def status(self):
        return json.loads(self.evaluations()[-1][1])["vision"]["status"]

    def test_solo_gasta_el_sobrante(self):
        now = ce._ai_budget_now().replace(month=12, day=17)
        for snap, expected in (({"today": 0.18}, "margen_diario_de_produccion"),
                               ({"month": 2.80, "monthly_limit": 5.0}, "margen_mensual_de_produccion"),
                               ({"month": 2.60, "monthly_limit": 5.0}, "ok")):
            with self.subTest(expected), mock.patch.object(ce, "_ai_budget_now", return_value=now):
                self.snap = snap
                with mock.patch.object(ce, "_assert_ai_budget_available"), \
                        mock.patch.object(ce, "_reserve_ai_attempt"):
                    self.send(item_id=expected)
                self.assertEqual(self.status(), expected)
        self.assertEqual(self.post.call_count, 1)

    def test_tope_diario_propio(self):
        for _ in range(bs.MAX_CALLS_PER_DAY):
            self.conn.execute("INSERT INTO ai_cost_log (call_type, usd, created_at) VALUES ('lot_shadow', 0, "
                              "CURRENT_TIMESTAMP)")
        self.conn.commit()
        self.send()
        self.assertEqual(self.status(), "tope_diario_de_la_sombra")
        self.conn.execute("DELETE FROM ai_cost_log")
        self.conn.execute("INSERT INTO ai_cost_log (call_type, usd, created_at) VALUES ('lot_shadow', 0.049, "
                          "CURRENT_TIMESTAMP)")
        self.conn.commit()
        self.send(item_id="2")
        self.assertEqual(self.status(), "tope_diario_de_la_sombra")
        self.post.assert_not_called()

    def test_presupuesto_global_agotado(self):
        with mock.patch.object(ce, "_assert_ai_budget_available", side_effect=ce.BudgetExceededError("agotado")):
            self.send()
        self.assertEqual(self.status(), "presupuesto")
        self.post.assert_not_called()


class TestCatalogo(Base):
    """6C.2: los artículos sin ficha CeX de los lotes en sombra entran en catalog_queue."""

    def queue(self):
        return dict(self.conn.execute("SELECT key, occurrences FROM catalog_queue").fetchall())

    def test_llena_sin_repetir_el_mismo_lote(self):
        self.send()
        q = self.queue()
        self.assertEqual(q.get("game:mk7-3ds"), 1)
        self.assertNotIn("console:3ds:new 3ds xl", q)            # la consola sí tiene ficha
        self.send(price=80)
        self.assertEqual(self.queue(), q)                        # misma publicación: no suma
        self.send(item_id="2")
        self.assertEqual(self.queue()["game:mk7-3ds"], 2)

    def test_interruptor_propio(self):
        self.send(dict(ON, bundles={"vision_adapter": True}))
        self.assertEqual(self.count("catalog_queue"), 0)
        self.post.reset_mock()
        self.send(dict(ON, bundles={"catalog_queue": True}), item_id="2")   # solo texto, sin IA ni evaluación guardada
        self.post.assert_not_called()
        self.assertEqual(len(self.evaluations()), 1)
        self.assertGreater(self.count("catalog_queue"), 0)

    def test_radar_en_pausa_no_llena(self):
        cfg = dict(ON, targets=[dict(TARGET, enabled=False)])
        self.send(cfg)
        self.assertEqual(self.count("catalog_queue"), 0)

    def test_sin_peticiones_a_cex(self):
        with mock.patch.object(ce, "_fetch_cex_master_query") as fetch, \
                mock.patch.object(ce.std_requests, "post") as post, mock.patch.object(ce.std_requests, "get") as get:
            self.send()
        for m in (fetch, post, get):
            m.assert_not_called()

    def test_dos_procesos_no_pierden_cuentas(self):
        def fill(n):
            conn = self.connect()
            for i in range(10):
                e = {"key": "game:x", "kind": "game", "platform": "3ds", "canonical_id": None, "variant": None,
                     "display": "X", "query": "X 3DS", "reason": "sin_ficha", "occurrences": 1, "lots": [f"W:{n}-{i}"],
                     "radars": ["new_3ds_family"]}
                ci.enqueue(conn, [e], {"new_3ds_family"})
            conn.close()
        ts = [threading.Thread(target=fill, args=(n,)) for n in range(3)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(self.queue()["game:x"], 30)


class TestRetencion(Base):
    def test_purga_a_60_dias_solo_la_sombra(self):
        c = self.conn
        self.assertEqual(be.purge_shadow_evaluations(c), {})          # sin tablas, no las crea
        self.assertEqual(self.count("bundle_evaluations"), 0)
        for i in range(4):
            self.send(item_id=str(i))
        ids = [r[0] for r in c.execute("SELECT id FROM bundle_evaluations ORDER BY id")]
        c.execute("UPDATE bundle_evaluations SET created_at = datetime('now', '-61 days') WHERE id IN (?,?,?)", ids[:3])
        c.execute("UPDATE bundle_evaluations SET source = 'replay' WHERE id = ?", (ids[1],))
        cols = [r for r in c.execute("PRAGMA table_info(bundle_item_sales)") if r[3] and not r[5] and r[4] is None]
        names = ["evaluation_id"] + [r[1] for r in cols if r[1] != "evaluation_id"]
        c.execute(f"INSERT INTO bundle_item_sales ({','.join(names)}) VALUES ({','.join('?' * len(names))})",
                  [ids[2]] + [1] * (len(names) - 1))
        c.commit()
        with redirect_stdout(io.StringIO()):
            res = ce.run_db_maintenance(c)
        self.assertEqual(res["deleted"]["bundle_evaluations"], 1)
        self.assertEqual([r[0] for r in c.execute("SELECT id FROM bundle_evaluations ORDER BY id")], ids[1:])
        self.assertEqual(c.execute("SELECT COUNT(*) FROM bundle_items WHERE evaluation_id = ?", (ids[0],)).fetchone()[0], 0)


class TestProduccionIntacta(unittest.TestCase):
    def test_claves_de_cache_de_la_puerta_2_sin_cambios(self):
        """Valores calculados con el código desplegado (v2026.12.13-iteracion6b): al desplegar 6C no caduca nada."""
        self.assertEqual(ce.ai_cache_version("vision", {"name": "x", "product_kind": "console"},
                                             (MODEL, "google/gemini-2.5-flash-lite"), extra="384"), "vis:791cc21a8dae")
        self.assertEqual(ce.build_robust_cache_key("r", "Nintendo Switch", "con juegos", 70, img_sig="abc", prefix="v48"),
                         "d341c7ead4130fc13f91d7d5e3ac67b23c818ef169c741cfd830329357f2fe89")

    def test_los_demas_limites_de_salida_no_cambian(self):
        with open(os.path.join(_harness._APP, "core_engine.py"), encoding="utf-8") as f:
            src = f.read()
        self.assertEqual(src.count("LOT_SHADOW_CALL_TYPE"), 3)       # definición, cortacircuitos y límite de salida
        self.assertNotIn("bundle_shadow.", src)                       # core_engine no llama a la sombra

    def test_enganche_una_vez_tras_el_veredicto_y_antes_de_decidir(self):
        for mod, plat in (("sniper", "WALLAPOP"), ("vinted_sniper", "VINTED")):
            with open(os.path.join(_harness._APP, mod + ".py"), encoding="utf-8") as f:
                src = f.read()
            calls = [n for n in ast.walk(ast.parse(src)) if isinstance(n, ast.Call)
                     and isinstance(n.func, ast.Attribute) and n.func.attr == "after_gate2"]
            self.assertEqual(len(calls), 1, mod)
            self.assertEqual(len(calls[0].args), 11)
            self.assertEqual(calls[0].args[1].value, plat)
            pos = src.index("_lots.after_gate2(")
            self.assertLess(src.index('t["vision_end"] = time.perf_counter()'), pos)
            self.assertGreater(pos, src.rindex('call_type="vision_retry"'))
            # el resultado no se usa: es una sentencia suelta
            self.assertTrue(re.search(r"\n +_lots\.after_gate2\(", src))
            self.assertEqual(len(re.findall(r"\b_lots\.", src)), 1)


if __name__ == "__main__":
    unittest.main()
