# -*- coding: utf-8 -*-
"""6C (preparación) · Política de búsqueda de lotes apagada, familias, plan de consultas y salida comercial.
Títulos y precios: FIXTURES SINTÉTICAS. Sin red ni IA."""
import _harness  # noqa: F401

import json
import os
import unittest

import bundle_engine as be
import lot_search as ls

TARGETS = [{"id": "new_3ds_family", "enabled": True, "max_price": 105},
           {"id": "switch_std_lite", "enabled": True, "max_price": 70},
           {"id": "ps5_consoles_gta6", "enabled": False, "max_price": 300}]


class TestPolitica(unittest.TestCase):
    def test_apagada_por_defecto(self):
        with open(os.path.join(_harness._ROOT, "config.json"), encoding="utf-8") as f:
            cfg = json.load(f)
        for c in ({}, cfg, {"lot_search": {"enabled": "true"}}):
            p = ls.policy(c)
            self.assertFalse(p["enabled"])
            self.assertFalse(p["alerts_enabled"])
        # las alertas no se encienden sin la búsqueda
        self.assertFalse(ls.policy({"lot_search": {"alerts_enabled": True}})["alerts_enabled"])
        self.assertEqual(ls.policy({})["queries_per_cycle"], 0)

    def test_topes_de_lote_sin_tocar_los_radares(self):
        before = json.dumps(TARGETS)
        caps = ls.lot_caps(ls.policy({}), TARGETS)
        self.assertEqual(caps["lot"]["3ds"], 262.5)
        self.assertEqual(caps["lot"]["switch"], 175.0)
        self.assertNotIn("ps5", caps["lot"])                    # radar apagado
        self.assertEqual(json.dumps(TARGETS), before)
        caps = ls.lot_caps(ls.policy({"lot_search": {"caps": {"3ds": 180}}}), TARGETS)
        self.assertEqual(caps["lot"]["3ds"], 180.0)

    def test_plan_de_consultas_sin_ejecutar(self):
        plan = ls.query_plan(ls.policy({}), TARGETS, radar_queries=["lote Nintendo 3DS"])
        self.assertTrue(plan)
        self.assertEqual({q["family"] for q in plan}, set(ls.FAMILIES))
        st = {q["query"]: q["status"] for q in plan}
        self.assertEqual(st["lote Nintendo 3DS"], "ya_cubierta_por_un_radar")
        self.assertTrue(all(s in ("apagada_requiere_aprobacion", "ya_cubierta_por_un_radar") for s in st.values()))
        self.assertEqual(len(st), len(plan))                     # sin consultas repetidas


class TestFamilias(unittest.TestCase):
    def test_ejemplos(self):
        for title, fam in (("New 3DS XL con 5 juegos", "console_games"),
                           ("Consola Nintendo DS Lite con juegos", "retro"),
                           ("Lote juegos Switch", "games_only"),
                           ("Mario Kart 7 y Pokemon X 3DS", "games_only"),
                           ("Pokemon Rojo y Pokemon Azul Game Boy", "retro"),
                           ("Lote consolas Wii y DS", "multi_console"),
                           ("Lote 2 mandos Pro Controller Switch", "valuable_accessories"),
                           ("Cosas trastero videojuegos", "generic_titles"),
                           ("Pack Switch funda y protector", "mixed")):
            self.assertEqual(ls.lot_family(title), fam, title)

    def test_no_lotes(self):
        for title in ("Nintendo 3DS XL azul", "Mario Kart 7 3DS", "Bicicleta de montaña", "Funciona todo 3DS"):
            self.assertIsNone(ls.lot_family(title), title)


class TestSalidaComercial(unittest.TestCase):
    def evaluation(self, price):
        con = be.BundleItem("console", "Nintendo 3DS", platform="3ds", variant="New 3DS XL",
                            identification=be.CONFIRMED, inclusion=be.CONFIRMED)
        game = be.BundleItem("game", "Mario Kart 7", platform="3ds", identification=be.PROBABLE,
                             inclusion=be.PROBABLE, attributes={"canonical_id": "mk7-3ds"})
        inv = be.Inventory("T:1", items=[con, game], complete=False)
        quotes = {  # FIXTURE: cotizaciones inventadas, no son precios reales de CeX
            "console": [be.PriceQuote("fixture", "quote", "console", platform="3ds", cash=100.0, voucher=130.0,
                                      as_of="2026-12-12 00:00:00")],
            "game": [be.PriceQuote("p2p_local_listed", "listed", "game", platform="3ds", p2p_low=20, p2p_mid=24,
                                   p2p_high=28, n=6, ref={"confidence": "low"}, note="solo_precios_anunciados")],
        }
        return be.evaluate({"platform": "T", "item_id": "1", "radar_id": "new_3ds_family", "price": price},
                           inv, lambda it: quotes.get(it.category, []))

    def test_registro_completo(self):
        rec = ls.opportunity_record(self.evaluation(40), reason="test")
        for k in ("items", "landed_cost", "strategies", "profit_conservative", "profit_expected", "roi_conservative",
                  "capital_recoverable", "pending_items", "risks", "reason", "max_purchase_price"):
            self.assertIn(k, rec)
        it = {i["product"]: i for i in rec["items"]}
        self.assertEqual(it["Nintendo 3DS"]["cex"]["cash"], 100.0)
        self.assertEqual(it["Nintendo 3DS"]["cex"]["as_of"], "2026-12-12 00:00:00")
        self.assertEqual(it["Mario Kart 7"]["p2p"]["kind"], "listed")
        self.assertIn("inventario_incompleto", rec["risks"])
        self.assertIn("p2p_confianza_baja_o_truncada_por_tope", rec["risks"])
        self.assertIn("E_lot_sale", rec["strategies"])
        json.dumps(rec)   # serializable para cualquier canal

    def test_nunca_envia(self):
        rec = ls.opportunity_record(self.evaluation(20))
        v = ls.commercial_view(rec, 35.0, ls.policy({}))
        self.assertEqual(v["action"], "candidate")
        self.assertFalse(v["alert_sent"])
        self.assertEqual(v["blocked_by"], "lot_search.alerts_enabled=false")
        self.assertEqual(ls.commercial_view(ls.opportunity_record(self.evaluation(500)), 35.0,
                                            ls.policy({}))["action"], "none")


if __name__ == "__main__":
    unittest.main()
