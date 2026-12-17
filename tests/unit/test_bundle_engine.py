"""6A · Bundle Intelligence: detección temprana, inventario, tasación, estrategias, persistencia y sombra.

Catálogo CeX de prueba en memoria (sin red). Los precios de prueba no son cotizaciones reales salvo donde se indica
(la consola del caso V-4be80e reproduce las fichas del espejo de producción del 12/12/2026).
"""
import ast
import json
import os
import re
import sqlite3
import time
import unittest

import _harness  # noqa: F401  (debe ir primero)

import bundle_engine as be
import core_engine as ce

BOXES = [
    # box_id, box_name, category, cash, voucher, sell
    # Espejo de producción (12/12/2026): Switch V1/V2 neón
    ("SWN_C", "Nintendo Switch, 32GB + Joy-Con Azul/Rojo Neon, Caja", "Switch Consolas", 83, 118, 190),
    ("SWN_S", "Nintendo Switch, 32GB + Joy-Con Azul/Rojo Neon, Sin Caja", "Switch Consolas", 70, 99, 160),
    ("SWN_R", "Nintendo Switch, 32GB + Joy-Con Azul/Rojo Neon, Rebajada", "Switch Consolas", 61, 87, 140),
    ("SW2_C", "Nintendo Switch, HAC-001-01 32GB + Joy-Con Azul/Rojo Neon, Caja", "Switch Consolas", 83, 118, 190),
    ("SWO_C", "Nintendo Switch, OLED 64GB + Joy-Con Azul/Rojo Neon, Caja", "Switch Consolas", 110, 155, 250),
    ("SWO_S", "Nintendo Switch, OLED 64GB + Joy-Con Azul/Rojo Neon, Sin Caja", "Switch Consolas", 94, 134, 215),
    # De prueba
    ("N3DSXL", "New Nintendo 3DS XL Consola, Negro, Sin Caja", "3DS Consolas", 95, 120, 190),
    ("PKUS", "Pokemon Ultra Sol", "3DS Juegos", 14, 19, 30),
    ("PKX", "Pokemon X", "3DS Juegos", 10, 14, 25),
    ("MK7", "Mario Kart 7", "3DS Juegos", 8, 11, 18),
    ("SMP", "Super Mario Party", "Switch Juegos", 22, 29, 40),
    ("ZBOTW", "Zelda Breath of the Wild", "Switch Juegos", 18, 24, 35),
    ("MK8", "Mario Kart 8 Deluxe", "Switch Juegos", 25, 32, 45),
    ("PROC", "Nintendo Switch Pro Controller Negro", "Switch Accesorios", 30, 40, 60),
    ("GTA", "Grand Theft Auto Liberty City Stories", "PSP Juegos", 4, 6, 10),
]


def _mirror():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE cex_catalog_mirror (box_id TEXT PRIMARY KEY, box_name TEXT, category_name TEXT,"
                 " cash_price REAL, voucher_price REAL, sell_price REAL, last_synced TIMESTAMP)")
    conn.executemany("INSERT INTO cex_catalog_mirror VALUES (?, ?, ?, ?, ?, ?, datetime('now'))", BOXES)
    conn.execute("CREATE TABLE cex_query_hits (query TEXT PRIMARY KEY, hits_json TEXT, fetched_at TIMESTAMP)")
    return conn


TARGETS = {t["id"]: t for t in ce.load_config()["targets"]}


def Q(**kw):
    kw.setdefault("source", "test")
    kw.setdefault("kind", "quote")
    return be.PriceQuote(**kw)


def owner_item(category, product, **kw):
    d = {"category": category, "product": product}
    d.update(kw)
    return d


# -------------------------------------------------------------------------------------------------------------------
# Caso real prioritario: V-4be80e (comprado por el propietario)
# -------------------------------------------------------------------------------------------------------------------
V4_TITLE = "Nintendo Switch Azul y Roja"
V4_DESC = ("Consola Nintendo Switch con mandos Joy-Con en colores azul y rojo, de diseño compacto y versátil.\n\n"
           "- Incluye caja original.\n- Juego físico incluido.")
V4_LISTING = {"platform": "WALLAPOP", "item_id": "p618x15vm7z5", "radar_id": "switch_std_lite", "price": 70.0,
              "landed_cost": 81.0, "title": V4_TITLE}  # coste real pagado, confirmado el 17/12/2026
# HECHOS aportados por el propietario (identificación de lo recibido). La variante V1/V2 y la edición de Little
# Nightmares están pendientes: identificación probable, no confirmada.
V4_OWNER = [
    owner_item("console", "Nintendo Switch", platform="switch", variant=None, packaging={"box": True},
               identification=be.CONFIRMED, uncertainty=["variante V1/V2 pendiente"]),
    owner_item("packaging", "Caja original Nintendo Switch", platform="switch"),
    owner_item("accessory", "Dock original", platform="switch"),
    owner_item("accessory", "Cargador", platform="switch"),
    owner_item("accessory", "Cable HDMI", platform="switch"),
    owner_item("game", "Super Mario Party", platform="switch"),
    owner_item("game", "Little Nightmares", platform="switch", identification=be.PROBABLE,
               uncertainty=["edición pendiente"]),
]
# Motor anterior (deals + vision_verdicts de producción, 12/12/2026)
V4_LEGACY_DEAL = {"cex_box_name": "Nintendo Switch, 32GB + Joy-Con Gris, Caja + 1 extra(s)", "cex_cash": 98.0,
                  "net_profit": 51.81, "optimal_price": 140.0, "landed_cost": 76.99, "deal_score": 9}
V4_LEGACY_VISION = {"bundled_matches_json": json.dumps([{"box_name": "Super Mario 3D World + Bowser's Fury",
                                                         "category": "Switch Juegos", "cash": 17.0, "voucher": 24.0,
                                                         "qty": 1}])}


class V4be80eTest(unittest.TestCase):
    def setUp(self):
        self.conn = _mirror()

    def _evaluate(self, extra_quotes=None, keep=None):
        inv = be.merge_inventories(be.inventory_from_text("WALLAPOP:p618x15vm7z5", V4_TITLE, V4_DESC,
                                                          TARGETS["switch_std_lite"]),
                                   be.inventory_from_structured("WALLAPOP:p618x15vm7z5", V4_OWNER, source="owner"))

        def quotes(item):
            qs = be.cex_quotes_from_db(self.conn, item)
            if item.category == "console":
                # Oferta CeX que indica el propietario: pendiente de verificar modelo, condiciones y aceptación
                qs.append(Q(source="owner_cex_offer", category="console", platform="switch", cash=81.0,
                            verified=False, note="oferta en tienda sin verificar"))
            return qs + [q for q in (extra_quotes or {}).get(item.product, [])]
        return be.evaluate(V4_LISTING, inv, quotes, keep=keep)

    def test_detection_needs_photos(self):
        s = be.detect_bundle(V4_TITLE, V4_DESC, TARGETS["switch_std_lite"])
        self.assertTrue(s.is_candidate)
        self.assertEqual(s.lot_type, "description_extras")
        self.assertEqual(s.evidence_mode, "needs_photos")  # «juego físico incluido» sin decir cuál
        self.assertEqual(s.est_items, 2)

    def test_text_inventory_does_not_invent_the_game(self):
        inv = be.inventory_from_text("x", V4_TITLE, V4_DESC, TARGETS["switch_std_lite"])
        self.assertEqual([i.category for i in inv.items], ["console"])
        self.assertTrue(inv.items[0].packaging.get("box"))
        self.assertIsNone(inv.items[0].variant)  # V1/V2 pendiente
        self.assertFalse(inv.complete)
        self.assertEqual(inv.claims[0]["category"], "game")

    def test_no_double_counting_of_console_parts(self):
        ev = self._evaluate()
        by = {i["product"]: i for i in ev["inventory"]["items"]}
        for part in ("Dock original", "Cargador", "Cable HDMI"):
            self.assertEqual(by[part]["counts_as"], be.COUNTS_IN_PARENT, part)
        self.assertEqual(by["Caja original Nintendo Switch"]["counts_as"], be.COUNTS_PACKAGING)
        console = [i for i in ev["inventory"]["items"] if i["category"] == "console"]
        self.assertEqual(len(console), 1)  # texto y propietario: la misma consola
        self.assertEqual(ev["summary"]["items_countable"], 3)  # consola + 2 juegos

    def test_console_quote_box_grade_and_prudence(self):
        ev = self._evaluate()
        cons = next(v for v in ev["valuations"] if v["cex"] and v["cex"]["category"] == "console")
        self.assertEqual(cons["cex"]["cash"], 83.0)            # «Caja» (no «Sin Caja» ni «Rebajada»)
        self.assertEqual(cons["cex"]["voucher"], 118.0)
        self.assertEqual(cons["cex"]["variant_match"], "compatible")  # V1/V2 pendiente: no exacta
        self.assertTrue(any(q["source"] == "owner_cex_offer" for q in cons["alt_quotes"]))

    def test_strategies_facts_only(self):
        ev = self._evaluate()
        a = ev["strategies"]["A_cex_cash"]
        # Conservador: solo lo confirmado y publicado (83 × 0,90). Little Nightmares (edición pendiente) no entra.
        self.assertAlmostEqual(a["conservative"]["income"], 83 * 0.9 + 22 * 0.9, places=2)
        # Esperado: la oferta sin verificar (81) sustituye al publicado (83) por ser menor
        self.assertAlmostEqual(a["expected"]["income"], 81 + 22, places=2)
        self.assertEqual(a["conservative"]["investment"], 81.0)
        self.assertIn("aceptación", a["conservative"]["capital_recovery_note"])
        self.assertEqual(a["conservative"]["voucher_total_alternative"], 118 + 29)  # aparte, nunca sumado
        # Sin P2P contrastable: B no tiene ingresos y todo queda pendiente
        b = ev["strategies"]["B_p2p"]["expected"]
        self.assertEqual(b["income"], 0.0)
        self.assertEqual(len(b["pending"]), 3)

    def test_hypotheses_only_move_optimistic(self):
        hyp = {"Nintendo Switch": [Q(source="owner_hypothesis", kind="estimate", category="console", platform="switch",
                                     p2p_low=110, p2p_mid=125, p2p_high=140)]}
        ev0, ev1 = self._evaluate(), self._evaluate(hyp)
        for sc in ("conservative", "expected"):
            self.assertEqual(ev0["strategies"]["C_hybrid"][sc], ev1["strategies"]["C_hybrid"][sc])
        self.assertGreater(ev1["strategies"]["C_hybrid"]["optimistic"]["income"],
                           ev0["strategies"]["C_hybrid"]["optimistic"]["income"])

    def test_keep_items_not_income(self):
        ev = self._evaluate(keep=None)
        uid_smp = next(i["uid"] for i in ev["inventory"]["items"] if i["product"] == "Super Mario Party")
        evk = self._evaluate(keep=[uid_smp])
        d = evk["strategies"]["D_keep"]["expected"]
        self.assertEqual(d["channels"][uid_smp], "kept")
        self.assertAlmostEqual(d["income"], 81.0, places=2)               # solo lo vendido
        self.assertAlmostEqual(d["inventory_value_kept"], 22.0, places=2)  # valor de inventario, no ingreso
        self.assertAlmostEqual(d["effective_cost_of_kept"], 81.0 - 81.0, places=2)  # coste − oferta de CeX

    def test_legacy_comparison(self):
        old = be.legacy_view(V4_LEGACY_DEAL, V4_LEGACY_VISION)
        self.assertEqual(old["cex_cash_main"], 81.0)
        self.assertEqual(old["extras"][0]["box_name"], "Super Mario 3D World + Bowser's Fury")
        ev = self._evaluate()
        products = {i["product"] for i in ev["inventory"]["items"]}
        self.assertNotIn("Super Mario 3D World + Bowser's Fury", products)  # el extra del motor anterior no estaba


# -------------------------------------------------------------------------------------------------------------------
# Detección temprana
# -------------------------------------------------------------------------------------------------------------------
class DetectionTest(unittest.TestCase):
    def det(self, title, desc="", radar="switch_std_lite", **kw):
        return be.detect_bundle(title, desc, TARGETS[radar], **kw)

    def test_switch_oled_games_controller(self):
        s = self.det("Nintendo Switch OLED + 3 juegos y mando pro", radar="switch_oled")
        self.assertEqual((s.lot_type, s.evidence_mode), ("console_with_extras", "text_partial"))
        self.assertGreaterEqual(s.est_items, 4)

    def test_3ds_pokemon_above_individual_cap(self):
        t = TARGETS["new_3ds_family"]
        s = self.det("New 3DS XL con 5 juegos Pokemon", radar="new_3ds_family")
        self.assertEqual(s.lot_type, "console_with_extras")
        self.assertEqual(be.capture_window(160, t), "bundle_cap_only")
        self.assertEqual(be.capture_window(90, t), "within_individual_cap")
        self.assertEqual(be.capture_window(900, t), "above_bundle_cap")
        cov = be.search_coverage(t)
        self.assertTrue(cov["price_gap_needs_6c"])  # la búsqueda pide max_price = 105: a 160 € no llega

    def test_psp_games_without_console(self):
        s = self.det("Lote 6 juegos PSP", radar="psp_consoles")
        self.assertEqual(s.lot_type, "games_only")
        self.assertEqual(s.clf["action"], "reject")  # el clasificador individual lo rechaza…
        self.assertTrue(s.is_candidate)               # …y el detector de lotes lo conserva

    def test_game_boy_micro(self):
        s = self.det("Game Boy Micro con 4 juegos", radar="retro_handhelds")
        self.assertEqual(s.lot_type, "console_with_extras")
        self.assertEqual(s.est_items, 5)

    def test_multicart_is_one_item(self):
        s = self.det("Cartucho 500 en 1 GBA", radar="retro_handhelds")
        self.assertEqual(s.est_items, 1)

    def test_accessory_words_do_not_discard(self):
        s = self.det("Funda + Nintendo Switch + 2 mandos")
        self.assertTrue(s.is_candidate)

    def test_console_with_its_own_parts_is_not_a_lot(self):
        self.assertFalse(self.det("Nintendo Switch con dock, cargador y caja").is_candidate)
        self.assertFalse(self.det("Nintendo Switch OLED", "Perfecto estado", radar="switch_oled").is_candidate)

    def test_multi_console_and_generic(self):
        self.assertEqual(self.det("PSP 3004 y PS Vita 2000", radar="psp_consoles").lot_type, "multi_console")
        s = self.det("Lote consolas retro", radar="retro_handhelds")
        self.assertEqual(s.evidence_mode, "needs_photos")

    def test_description_only_and_visual(self):
        s = self.det("Nintendo Switch", "Se vende con Mario Kart 8 y Zelda")
        self.assertEqual((s.lot_type, s.evidence_mode), ("description_extras", "text_enumerated"))
        s = self.det("Nintendo Switch", "", visual_queries=["Mario Kart 8 Deluxe"])
        self.assertEqual((s.lot_type, s.evidence_mode), ("visual_extras", "visual"))

    def test_pc_components(self):
        s = self.det("Pack i5 12400 + 16gb ddr4 + ssd 1tb", radar="pc_cpus")
        self.assertEqual(s.lot_type, "pc_components")

    def test_coverage_per_platform(self):
        t = {"id": "x", "product_kind": "console", "max_price": 70, "platforms": ["wallapop", "vinted"],
             "wallapop_keywords": ["nintendo switch"], "vinted_keywords": ["consola nintendo switch"]}
        cov = be.search_coverage(t)["platforms"]
        self.assertEqual(cov["vinted"]["reach"]["games_only"], "needs_6c_queries")     # «consola nintendo switch»
        self.assertEqual(cov["wallapop"]["reach"]["games_only"], "current_if_price_le_scan_max")  # «nintendo switch»
        real = be.search_coverage(TARGETS["switch_std_lite"])["platforms"]
        self.assertEqual(set(real), {"wallapop", "vinted"})

    def test_policy_designed_but_inactive(self):
        p = be.policy(ce.load_config())
        self.assertFalse(p["caps_enabled"])
        self.assertEqual(be.bundle_cap(TARGETS["switch_std_lite"], p), 175.0)
        self.assertEqual(be.bundle_cap(TARGETS["switch_std_lite"], dict(p, radar_caps={"switch_std_lite": 150})), 150)

    def test_replay_false_positives_guarded(self):
        """Falsos positivos vistos en el replay de 6A (títulos reales anonimizados)."""
        cases = [("FC 27 Nintendo Switch 2", "switch2_consoles"),          # el 27 es del juego, no 27 consolas
                 ("Kit colgantes de pokemon", "pokemon_ds_gba"),            # merchandising
                 ("Lote de figuras y tazos Pokemon", "pokemon_ds_gba"),
                 ("Mac Mini 2014 i5, SSD/HDD, RAM 8 GB", "apple_high_liquidity"),  # especificaciones, no lote
                 ("R36S 15 consoles pokemon", "psp_consoles"),              # clónica con emuladores
                 ("Joy-Con Nintendo Switch officiels + Grip et dragonnes", "switch_std_lite"),  # un solo juego de mandos
                 ("NINTENDO SWITCH XENOBLADE CHRONICLES 3", "switch_std_lite"),  # juego suelto
                 ("GameCube Smash Bros Controller + Nintendo Switch Adapter", "switch_std_lite")]
        for title, radar in cases:
            self.assertFalse(self.det(title, radar=radar).is_candidate, title)
        s = self.det("13 PSP Games Bundle", radar="psp_consoles")
        self.assertEqual((s.lot_type, s.est_items), ("games_only", 13))
        self.assertEqual(self.det("Lot de 2 Nintendo Switch 1", radar="switch2_consoles").lot_type, "multi_console")
        self.assertEqual(self.det("Pokemon Platino + Pokemon Perla", radar="pokemon_ds_gba").est_items, 2)

    def test_latency(self):
        titles = ["Nintendo Switch + 3 juegos", "Lote 10 juegos PSP", "Nintendo Switch OLED", "Funda switch"] * 250
        t0 = time.perf_counter()
        for ti in titles:
            be.detect_bundle(ti, "Incluye caja y cargador. Perfecto estado.", TARGETS["switch_std_lite"])
        per_ms = (time.perf_counter() - t0) * 1000 / len(titles)
        self.assertLess(per_ms, 5.0)


# -------------------------------------------------------------------------------------------------------------------
# Inventario, recuento y tasación
# -------------------------------------------------------------------------------------------------------------------
class InventoryValuationTest(unittest.TestCase):
    def setUp(self):
        self.conn = _mirror()

    def ev(self, inv, price=50.0, landed=None, extra=None, costs=None):
        def quotes(item):
            return be.cex_quotes_from_db(self.conn, item) + list((extra or {}).get(item.product, []))
        return be.evaluate({"platform": "TEST", "item_id": "x", "price": price, "landed_cost": landed or price},
                           inv, quotes, costs=costs)

    def items(self, ev):
        return {i["product"]: i for i in ev["inventory"]["items"]}

    def test_empty_box_with_console(self):
        inv = be.inventory_from_structured("t", [
            owner_item("console", "Nintendo Switch", platform="switch", packaging={"box": False}),
            owner_item("game", "Zelda Breath of the Wild", platform="switch", packaging={"empty_box": True})],
            source="vision:test")
        ev = self.ev(inv)
        self.assertEqual(self.items(ev)["Zelda Breath of the Wild"]["counts_as"], be.COUNTS_PACKAGING)
        self.assertEqual(ev["summary"]["items_countable"], 1)

    def test_same_cartridge_photographed_twice(self):
        inv = be.inventory_from_structured("t", [owner_item("game", "Mario Kart 7", platform="3ds", photo=1),
                                                 owner_item("game", "Mario Kart 7", platform="3ds", photo=2)],
                                           source="vision:test")
        be.normalize_inventory(inv)
        self.assertEqual([i.counts_as for i in inv.items], [be.COUNTS_STANDALONE, be.COUNTS_DUPLICATE])
        self.assertEqual(inv.items[0].quantity, 1)

    def test_two_real_units(self):
        inv = be.inventory_from_structured("t", [owner_item("game", "Mario Kart 7", platform="3ds", quantity=2,
                                                            evidence=[{"source": "description", "kind": "text",
                                                                       "excerpt": "2 copias", "asserts": "quantity:2"}])],
                                           source="owner")
        ev = self.ev(inv)
        a = ev["strategies"]["A_cex_cash"]["conservative"]
        self.assertAlmostEqual(a["income"], 2 * 8 * 0.9, places=2)

    def test_main_without_cex_match_extras_still_valued(self):
        inv = be.inventory_from_structured("t", [
            owner_item("console", "Nintendo 2DS", platform="3ds", variant="2DS"),
            owner_item("game", "Pokemon Ultra Sol", platform="3ds"),
            owner_item("game", "Pokemon X", platform="3ds")], source="owner")
        ev = self.ev(inv, price=30)
        st = {v["uid"]: v["status"] for v in ev["valuations"]}
        console_uid = next(i["uid"] for i in ev["inventory"]["items"] if i["category"] == "console")
        self.assertEqual(st[console_uid], "unknown")
        self.assertAlmostEqual(ev["strategies"]["A_cex_cash"]["expected"]["income"], 24.0, places=2)
        self.assertTrue(ev["summary"]["incomplete"])

    def test_incompatible_category_rejected(self):
        it = be.BundleItem("console", "Nintendo Switch", platform="switch", uid="c1")
        v = be.value_item(it, [Q(category="game", platform="switch", cash=25, ref={"box_name": "Mario Kart 8 Deluxe"}),
                               Q(category="console", platform="3ds", cash=95)])
        self.assertEqual(v.status, "unknown")
        self.assertEqual({r["reason"].split(":")[0] for r in v.rejected},
                         {"categoria_incompatible", "plataforma_incompatible"})
        g = be.BundleItem("game", "Mario Kart 7", platform="3ds", uid="g1")
        self.assertEqual(be.value_item(g, [Q(category="game", platform="switch", cash=25)]).status, "unknown")
        # la ficha de la consola nunca valora un juego (reglas F0.1 reutilizadas en el adaptador)
        qs = be.cex_quotes_from_db(self.conn, be.BundleItem("game", "Nintendo Switch", platform="switch"))
        self.assertEqual(qs, [])

    def test_profitable_only_p2p(self):
        inv = be.inventory_from_structured("t", [owner_item("game", "Grand Theft Auto Liberty City Stories",
                                                            platform="psp", quantity=1)], source="owner")
        p2p = {"Grand Theft Auto Liberty City Stories": [Q(source="p2p_sold", kind="sold", category="game",
                                                           platform="psp", p2p_low=18, p2p_mid=22, p2p_high=26, n=6)]}
        ev = self.ev(inv, price=10, extra=p2p)
        s = ev["strategies"]
        self.assertLess(s["A_cex_cash"]["conservative"]["net_profit"], 0)
        self.assertGreater(s["B_p2p"]["conservative"]["net_profit"], 0)
        self.assertIn(ev["best_strategy"], ("B_p2p", "C_hybrid"))  # empate: la híbrida elige P2P
        self.assertEqual(list(s["C_hybrid"]["conservative"]["channels"].values()), ["p2p"])
        self.assertEqual(s["B_p2p"]["conservative"]["net_profit"], s["C_hybrid"]["conservative"]["net_profit"])

    def test_not_included_items(self):
        inv = be.inventory_from_text("t", "Nintendo Switch con Zelda", "El juego Zelda no se incluye, es mío.",
                                     TARGETS["switch_std_lite"])
        zelda = next(i for i in inv.items if i.category == "game")
        self.assertEqual(zelda.inclusion, be.CONTRADICTORY)  # el título lo ofrece y la descripción lo niega
        inv2 = be.inventory_from_structured("t", [owner_item("game", "Mario Kart 7", platform="3ds",
                                                             inclusion=be.EXCLUDED)], source="vision:test")
        be.normalize_inventory(inv2)
        self.assertEqual(inv2.items[0].counts_as, be.COUNTS_EXCLUDED)

    def test_counterfeits(self):
        inv = be.inventory_from_text("t", "Game Boy Advance SP + Pokemon Esmeralda repro", "",
                                     TARGETS["retro_handhelds"])
        game = next(i for i in inv.items if i.category == "game")
        self.assertEqual(game.authenticity, "suspect")
        inv = be.inventory_from_structured("t", [owner_item("game", "Pokemon X", platform="3ds",
                                                            authenticity="counterfeit")], source="owner")
        ev = self.ev(inv, price=5)
        for sc in be.SCENARIOS:
            self.assertEqual(ev["strategies"]["A_cex_cash"][sc]["income"], 0.0)

    def test_suspect_kept_out_of_conservative(self):
        inv = be.inventory_from_structured("t", [owner_item("game", "Pokemon X", platform="3ds",
                                                            authenticity="suspect")], source="owner")
        ev = self.ev(inv, price=5)
        self.assertEqual(ev["strategies"]["A_cex_cash"]["conservative"]["income"], 0.0)
        self.assertAlmostEqual(ev["strategies"]["A_cex_cash"]["expected"]["income"], 10.0, places=2)

    def test_multicart_not_hundreds_of_games(self):
        inv = be.inventory_from_text("t", "Cartucho 500 en 1 GBA", "", TARGETS["retro_handhelds"])
        mc = [i for i in inv.items if i.product.startswith("Multicartucho")]
        self.assertEqual(len(mc), 1)
        self.assertEqual(mc[0].quantity, 1)
        self.assertEqual(mc[0].authenticity, "suspect")
        self.assertFalse(inv.claims)  # «500 juegos» no se convierte en 500 artículos pendientes

    def test_profit_disappears_with_costs(self):
        inv = be.inventory_from_structured("t", [owner_item("game", f"Juego {n}", platform="psp") for n in range(4)],
                                           source="owner")
        p2p = {f"Juego {n}": [Q(source="p2p_sold", kind="sold", category="game", platform="psp", p2p_low=15.5,
                                p2p_mid=16, p2p_high=18, n=5)] for n in range(4)}
        ev = self.ev(inv, price=56, landed=60, extra=p2p, costs={"p2p_packaging_per_item": 1.5})
        b = ev["strategies"]["B_p2p"]["conservative"]
        self.assertGreater(b["income"], 60)       # ingreso bruto > inversión…
        self.assertLess(b["net_profit"], 0)       # …y pérdida al incluir los gastos de venta
        self.assertLess(b["max_purchase_price"], 56)

    def test_contradictory_title_description(self):
        inv = be.inventory_from_text("t", "Nintendo Switch + 2 juegos", "Los juegos no se incluyen.",
                                     TARGETS["switch_std_lite"])
        self.assertEqual(inv.claims[0].get("status"), be.CONTRADICTORY)
        self.assertFalse(inv.complete)

    def test_partially_unknown_inventory(self):
        inv = be.inventory_from_text("t", "Consola PSP con juegos y accesorios", "", TARGETS["psp_consoles"])
        self.assertEqual([i.category for i in inv.items], ["console"])
        self.assertFalse(inv.complete)
        ev = self.ev(inv, price=40)
        self.assertTrue(ev["summary"]["incomplete"])

    def test_cash_and_voucher_never_summed(self):
        inv = be.inventory_from_structured("t", [owner_item("game", "Mario Kart 8 Deluxe", platform="switch")],
                                           source="owner")
        a = self.ev(inv, price=10)["strategies"]["A_cex_cash"]["expected"]
        self.assertEqual(a["income"], 25.0)
        self.assertEqual(a["voucher_total_alternative"], 32.0)

    def test_console_box_matching_rules(self):
        m = be._console_variant_match
        neon = be.BundleItem("console", "Nintendo Switch", platform="switch", attributes={"color": "neon"},
                             packaging={"box": True})
        self.assertEqual(m(neon, {"box_name": "Nintendo Switch, 32GB + Joy-Con Gris, Caja"}), "mismatch")  # color
        self.assertEqual(m(neon, {"box_name": "Nintendo Switch, 32GB + Joy-Con Azul/Rojo Neon, Caja"}), "compatible")
        self.assertEqual(m(neon, {"box_name": "Nintendo Switch, 32GB + Joy-Con Azul/Rojo Neon, Sin Caja"}), "mismatch")
        self.assertEqual(m(neon, {"box_name": "Nintendo Switch Consola, Animal Crossing Edicion, Caja"}), "mismatch")
        ps5 = be.BundleItem("console", "Sony PlayStation 5", platform="ps5")
        self.assertEqual(m(ps5, {"box_name": "Playstation 5 Digital Edicion, 825GB, Blanca, Sin Caja"}), "compatible")
        self.assertEqual(m(ps5, {"box_name": "Playstation 5 Slim Digital, 825GB, Lobenzo Amarillo (Sin DLC)"}),
                         "mismatch")
        n3ds = be.BundleItem("console", "Nintendo 3DS", platform="3ds",
                             variant=be.console_variant("3ds", "New Nintendo 3DS XL"))
        self.assertEqual(n3ds.variant, "New 3DS XL")
        self.assertEqual(m(n3ds, {"box_name": "Nintendo 3DS XL (Sin Cargador), Rosa, Sin Caja"}), "mismatch")
        self.assertEqual(m(n3ds, {"box_name": "New Nintendo 3DS XL Consola, Negro, Sin Caja"}), "exact")
        self.assertEqual(be.console_color("Joy-Con en colores azul y rojo"), "neon")

    def test_anomalous_mirror_quote_unknown(self):
        # Todas las PS5 del espejo (12/12/2026) tienen efectivo = vale: dato dudoso, no se usa
        self.conn.execute("INSERT INTO cex_catalog_mirror VALUES ('PS5D', 'Playstation 5 Edicion Digital, 825GB, "
                          "Blanca, Sin Caja', 'PS5 Consolas', 512, 512, 600, datetime('now'))")
        it = be.BundleItem("console", "Sony PlayStation 5", platform="ps5", uid="p")
        qs = be.cex_quotes_from_db(self.conn, it)
        self.assertEqual(len(qs), 1)
        v = be.value_item(it, qs)
        self.assertEqual(v.status, "unknown")
        self.assertEqual(v.rejected[0]["reason"], "cotizacion_anomala")

    def test_stale_quote_out_of_conservative(self):
        self.conn.execute("UPDATE cex_catalog_mirror SET last_synced = datetime('now', '-30 days')")
        inv = be.inventory_from_structured("t", [owner_item("game", "Mario Kart 8 Deluxe", platform="switch")],
                                           source="owner")
        a = self.ev(inv, price=10)["strategies"]["A_cex_cash"]
        self.assertEqual(a["conservative"]["income"], 0.0)
        self.assertEqual(a["expected"]["income"], 25.0)

    def test_structured_output_validated(self):
        inv = be.inventory_from_structured("t", [{"category": "game", "product": "X", "cash": 9999},
                                                 {"category": "spaceship", "product": "Y"}, "texto suelto",
                                                 {"category": "game", "product": ""}], source="vision:qwen")
        self.assertEqual(len(inv.items), 1)
        self.assertEqual(len(inv.notes), 3)
        self.assertFalse(inv.complete)
        self.assertEqual(inv.items[0].inclusion, be.PROBABLE)  # visto en foto ≠ incluido


# -------------------------------------------------------------------------------------------------------------------
# Persistencia, migración y vuelta atrás
# -------------------------------------------------------------------------------------------------------------------
class PersistenceTest(unittest.TestCase):
    def _sample_ev(self):
        inv = be.inventory_from_structured("WALLAPOP:x", V4_OWNER, source="owner")
        return be.evaluate(dict(V4_LISTING, item_id="x"), inv, lambda it: [], detection={"type": "t", "mode": "m"})

    def test_roundtrip_and_sales(self):
        conn = sqlite3.connect(":memory:")
        ev = self._sample_ev()
        eid = be.save_evaluation(conn, ev, source="manual", deal_id="WAL_x")
        eid2 = be.save_evaluation(conn, ev, source="manual", deal_id="WAL_x")  # idempotente por versión y origen
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM bundle_evaluations").fetchone()[0], 1)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM bundle_items").fetchone()[0], len(V4_OWNER))
        loaded = be.load_evaluation(conn, "WALLAPOP", "x")
        self.assertEqual(loaded["id"], eid2)
        self.assertEqual(len(loaded["items"]), len(V4_OWNER))
        uid = loaded["items"][0]["uid"]
        be.record_item_sale(conn, "cex_cash", 81, evaluation_id=eid2, deal_id="WAL_x", uid=uid)
        be.record_item_sale(conn, "cex_voucher", 29, evaluation_id=eid2, deal_id="WAL_x")
        be.record_item_sale(conn, "p2p", 30, deal_id="WAL_x", fees=1.0)
        res = be.realized_results(conn, deal_id="WAL_x")
        self.assertEqual(res["cex_cash"]["net"], 81.0)
        self.assertEqual(res["cex_voucher"]["net"], 29.0)   # canal aparte
        self.assertEqual(res["p2p"]["net"], 29.0)
        with self.assertRaises(ValueError):
            be.record_item_sale(conn, "bitcoin", 1, deal_id="WAL_x")
        self.assertIsNotNone(eid)

    def test_additive_migration_on_production_copy_and_rollback(self):
        db = os.environ.get("DB_PATH")
        if not db or not os.path.exists(db):
            self.skipTest("sin copia de la BD")
        conn = sqlite3.connect(db)
        before = {r[0]: r[1] for r in conn.execute("SELECT name, sql FROM sqlite_master WHERE type='table'")}
        n_deals = conn.execute("SELECT COUNT(*) FROM deals").fetchone()[0]
        be.ensure_schema(conn)
        be.ensure_schema(conn)  # idempotente
        after = {r[0]: r[1] for r in conn.execute("SELECT name, sql FROM sqlite_master WHERE type='table'")}
        for name, sql in before.items():
            self.assertEqual(after[name], sql, name)  # ninguna tabla existente cambia
        self.assertEqual(set(after) - set(before) - {"sqlite_sequence"},
                         {"bundle_evaluations", "bundle_items", "bundle_item_sales"} - set(before))
        self.assertIsNone(be.load_evaluation(conn, "WALLAPOP", "no-existe"))
        be.rollback_schema(conn)
        final = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertFalse({"bundle_evaluations", "bundle_items", "bundle_item_sales"} & final)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM deals").fetchone()[0], n_deals)
        self.assertIsNone(be.load_evaluation(conn, "WALLAPOP", "x"))  # el código tolera que no existan
        conn.close()

    def test_summary_lines_for_discord(self):
        lines = be.summary_lines(self._sample_ev())
        self.assertTrue(lines[0].startswith("📦"))
        self.assertFalse(any("http" in ln for ln in lines))


# -------------------------------------------------------------------------------------------------------------------
# Modo sombra: aislado, sin efecto en las decisiones ni en las alertas
# -------------------------------------------------------------------------------------------------------------------
APP = _harness._APP


class ShadowIsolationTest(unittest.TestCase):
    def test_shadow_never_raises_and_can_be_disabled(self):
        cfg = ce.load_config()
        self.assertIsNone(be.scanner_shadow("Nintendo Switch + 3 juegos", "", 60, TARGETS["switch_std_lite"],
                                            dict(cfg, bundles={"shadow": False})))
        self.assertIsNone(be.scanner_shadow(None, None, None, "no-es-un-dict", None) or None)
        rec = be.scanner_shadow("Nintendo Switch + 3 juegos", "", 60, TARGETS["switch_std_lite"], cfg)
        self.assertEqual(rec["type"], "console_with_extras")
        self.assertEqual(rec["win"], "within_individual_cap")
        self.assertLess(len(json.dumps(rec)), 400)

    def test_filters_unchanged(self):
        cfg = ce.load_config()
        t = TARGETS["switch_std_lite"]
        cases = [("Nintendo Switch + 3 juegos", "", 60), ("Lote juegos switch", "", 40), ("Nintendo Switch", "", 65)]
        before = [ce.passes_filters(ti, de, p, t, cfg["global_blacklist"]) for ti, de, p in cases]
        for ti, de, p in cases:
            be.scanner_shadow(ti, de, p, t, cfg)
        self.assertEqual(before, [ce.passes_filters(ti, de, p, t, cfg["global_blacklist"]) for ti, de, p in cases])

    def test_scanners_call_shadow_before_filters_and_only_annotate(self):
        for mod in ("sniper.py", "vinted_sniper.py"):
            with open(os.path.join(APP, mod), encoding="utf-8") as fh:
                src = fh.read()
            first_shadow = src.find("_bundles.scanner_shadow(")
            first_filter = src.find("if not passes_filters(")
            self.assertGreater(first_shadow, 0, mod)
            self.assertLess(first_shadow, first_filter, mod)
            # el resultado solo se guarda en outcome["bundle"]: nunca condiciona un continue/reject
            for m in re.finditer(r"_bshadow = _bundles\.scanner_shadow\(.*\)\n(.*)\n(.*)\n", src):
                self.assertEqual(m.group(1).strip(), "if _bshadow:")
                self.assertEqual(m.group(2).strip(), 'ev.outcome["bundle"] = _bshadow')
            self.assertEqual(src.count("_bshadow"), src.count("_bundles.scanner_shadow(") * 3)

    def test_engine_module_has_no_network_or_ai(self):
        with open(os.path.join(APP, "bundle_engine.py"), encoding="utf-8") as fh:
            tree = ast.parse(fh.read())
        names = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names |= {a.name for a in node.names}
            elif isinstance(node, ast.ImportFrom):
                names.add(node.module)
            elif isinstance(node, ast.Attribute):
                names.add(node.attr)
        for bad in ("requests", "curl_cffi", "http_client", "ai_gateway_call", "_algolia_hits_cached", "fetch_cex_live",
                    "urllib"):
            self.assertNotIn(bad, names, bad)

    def test_legacy_engine_shares_platform_tables(self):
        self.assertIs(ce.RADAR_EXTRAS_PLATFORM, be.RADAR_EXTRAS_PLATFORM)
        self.assertIs(ce._EXTRAS_PLATFORM_PATTERNS, be.PLATFORM_PATTERNS)
        self.assertTrue(callable(ce.evaluate_bundle_cex_bonus))  # el motor efectivo sigue intacto


if __name__ == "__main__":
    unittest.main()
