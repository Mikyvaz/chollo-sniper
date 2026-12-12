# -*- coding: utf-8 -*-
"""6B.4 · Referencias P2P locales y escenarios A–E (sin red). Títulos y precios: FIXTURES SINTÉTICAS."""
import _harness  # noqa: F401

import sqlite3
import time
import unittest

import bundle_engine as be
import p2p_value as pv

NOW = time.time()


def at(days_ago):
    return time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(NOW - days_ago * 86400))


def obs(price, ev=pv.LISTED, key="game:mk7-3ds", days=5, **kw):
    d = dict(category="game", platform="3ds", evidence_type=ev, source="test", observed_at=at(days), price=price,
             canonical_id=key.split(":", 1)[1])
    d.update(kw)
    return pv.Observation(key, **d)


class TestClasificacion(unittest.TestCase):
    def test_un_articulo(self):
        c = pv.classify_title("Mario Kart 7 Nintendo 3DS")
        self.assertEqual((c["product_key"], c["category"]), ("game:mk7-3ds", "game"))
        c = pv.classify_title("Pokemon Esmeralda GBA original completo")
        self.assertEqual((c["product_key"], c["completeness"]), ("game:pkmn-emerald-gba", "cib"))
        c = pv.classify_title("Nintendo 3DS XL azul")
        self.assertEqual(c["product_key"], "console:3ds:3ds xl")
        self.assertEqual(pv.classify_title("Pokemon Rubi GBA precintado")["completeness"], "sealed")
        self.assertEqual(pv.classify_title("Mario Kart 7 3DS no funciona")["condition"], "defect_claimed")

    def test_lotes_y_ruido_no_dan_precio(self):
        for t, why in (("Lote juegos 3DS", "lote"), ("Mario Kart 7 + Pokemon X 3DS", "lote"),
                       ("Mario Kart 7 Pokemon X 3DS", "lote"),           # dos títulos sin palabra de lote
                       ("Consola 3DS con Mario Kart 7", "lote"), ("Pack Switch 3 juegos", "lote"),
                       ("Pokemon Rojo Fuego GBA repro", "reproduccion"), ("R4 3DS con juegos", "lote"),
                       ("Codigo digital Pokemon Escarlata Switch", "digital"), ("Mario Kart 7", "sin_plataforma"),
                       ("Funda Nintendo 3DS XL", "accesorio"), ("Pokemon 3DS", "juego_sin_identificar"),
                       ("Caja vacia Pokemon X 3DS", "caja_vacia"), ("Cartucho 510 en 1 GBA", "multicart")):
            self.assertEqual(pv.classify_title(t).get("skip"), why, t)


class TestAgregacion(unittest.TestCase):
    def test_poca_evidencia_es_desconocido(self):
        r = pv.aggregate([obs(20), obs(22)], now=NOW)
        self.assertEqual((r["status"], r["kind"], r["mid"]), ("insufficient", None, None))
        self.assertTrue(r["uncertainty"][0].startswith("evidencia_insuficiente"))

    def test_desaparecido_no_es_venta(self):
        os_ = [obs(None, pv.DISAPPEARED, data_quality=["dias_publicado:2.0"]) for _ in range(6)]
        r = pv.aggregate(os_ + [obs(25), obs(26), obs(27), obs(28)], now=NOW)
        self.assertEqual(r["kind"], "listed")              # los 6 desaparecidos no hacen una referencia «sold»
        self.assertEqual(r["liquidity"]["disappeared_without_sale_mark"], 6)
        self.assertEqual(r["liquidity"]["sales_seen"], 0)
        self.assertEqual(r["liquidity"]["days_listed_until_gone_median"], 2.0)

    def test_ventas_mandan_y_atipicos_fuera(self):
        os_ = [obs(p, pv.OWN_SALE) for p in (30, 31, 32)] + [obs(p) for p in (40, 41, 42, 43, 400)]
        r = pv.aggregate(os_, now=NOW)
        self.assertEqual((r["kind"], r["mid"], r["n"]), ("sold", 31.0, 3))
        self.assertEqual(r["listed"]["n_outliers"], 1)       # 400 €: fuera
        self.assertEqual(r["listed"]["max"], 43.0)

    def test_venta_externa_al_precio_anunciado(self):
        r = pv.aggregate([obs(40, pv.EXTERNAL_SALE) for _ in range(3)], now=NOW)
        self.assertEqual(r["mid"], 38.0)                     # 0,95 × anunciado (hipótesis declarada)
        self.assertIn("ventas_al_precio_anunciado", r["uncertainty"])

    def test_tope_de_busqueda_trunca(self):
        r = pv.aggregate([obs(p) for p in (60, 64, 66, 68, 69)], now=NOW, cap=70)
        self.assertIn("precios_truncados_por_tope:70", r["uncertainty"])
        self.assertEqual(r["confidence"], "low")
        caps = pv.platform_caps([{"id": "switch_std_lite", "enabled": True, "max_price": 70},
                                 {"id": "switch_oled", "enabled": True, "max_price": 130},
                                 {"id": "ps5_consoles_gta6", "enabled": False, "max_price": 300}])
        self.assertEqual(caps, {"switch": 130.0})

    def test_edad_y_dispersion(self):
        r = pv.aggregate([obs(30, days=400) for _ in range(6)], now=NOW)
        self.assertEqual(r["status"], "insufficient")
        r = pv.aggregate([obs(p) for p in (10, 20, 40, 60, 80)], now=NOW)
        self.assertEqual(r["status"], "insufficient")
        self.assertTrue(r["uncertainty"][0].startswith("dispersion_alta"))


class TestIndiceYMotor(unittest.TestCase):
    def setUp(self):
        base = [obs(p) for p in (24, 25, 26, 27, 28)]
        special = [obs(p, edition="special") for p in (80, 85, 90, 95)]
        broken = [obs(p, condition="defect_claimed") for p in (5, 6, 7, 8)]
        cons = [obs(p, pv.OWN_SALE, key="console:3ds:new 3ds xl", category="console", canonical_id=None,
                    variant="New 3DS XL") for p in (120, 125, 130)]
        self.idx = pv.P2PIndex(base + special + broken + cons, now=NOW)

    def item(self, **kw):
        d = dict(attributes={"canonical_id": "mk7-3ds"}, platform="3ds")
        d.update(kw)
        return be.BundleItem("game", "Mario Kart 7", **d)

    def test_referencia_por_edicion_y_estado(self):
        ref, _ = self.idx.reference(self.item())
        self.assertEqual((ref["kind"], ref["mid"]), ("listed", 26.0))    # ni la especial ni las averiadas
        ref, _ = self.idx.reference(self.item(edition="Edición coleccionista"))
        self.assertEqual(ref["mid"], 87.5)
        ref, why = self.idx.reference(self.item(condition="no funciona"))
        self.assertEqual((ref, why), (None, "estado_con_defecto_sin_referencia"))
        ref, why = self.idx.reference(be.BundleItem("game", "Pokemon", platform="3ds"))
        self.assertEqual(why, "sin_clave_de_producto")

    def test_lote_rentable_solo_por_p2p(self):
        con = be.BundleItem("console", "Nintendo 3DS", platform="3ds", variant="New 3DS XL",
                            identification=be.CONFIRMED, inclusion=be.CONFIRMED)
        inv = be.Inventory("T:1", items=[con], complete=True)
        ev = be.evaluate({"platform": "T", "item_id": "1", "price": 60, "landed_cost": 62}, inv, self.idx.quotes)
        st = ev["strategies"]
        self.assertIsNone(st["A_cex_cash"]["conservative"]["income"] or None)     # sin CeX
        self.assertEqual(st["B_p2p"]["conservative"]["income"], 122.5)           # p25 de ventas propias
        self.assertGreater(st["B_p2p"]["conservative"]["net_profit"], 0)
        self.assertIsNone(st["B_p2p"]["conservative"]["capital_recovered_short_term"])   # sin plazo inventado
        self.assertEqual(ev["summary"]["items_p2p"]["sold"], 1)

    def test_anunciado_descontado_y_sin_e_sin_evidencia(self):
        it = self.item(identification=be.CONFIRMED, inclusion=be.CONFIRMED)
        inv = be.Inventory("T:2", items=[it], complete=True)
        ev = be.evaluate({"platform": "T", "item_id": "2", "price": 10}, inv, self.idx.quotes)
        self.assertEqual(ev["strategies"]["B_p2p"]["conservative"]["income"], round(25 * 0.85, 2))
        e = ev["strategies"]["E_lot_sale"]
        self.assertEqual(e["expected"]["status"], "sin_evidencia_comparable")
        self.assertIsNone(e["expected"]["net_profit"])
        self.assertNotEqual(ev["best_strategy"], "E_lot_sale")

    def test_e_con_lotes_comparables(self):
        it = self.item(identification=be.CONFIRMED, inclusion=be.CONFIRMED)
        lq = be.PriceQuote("p2p_lot_test", "sold", "lot", p2p_low=90, p2p_mid=100, p2p_high=110, n=4)
        ev = be.evaluate({"platform": "T", "item_id": "3", "price": 50}, be.Inventory("T:3", items=[it], complete=True),
                         self.idx.quotes, lot_quote=lq)
        e = ev["strategies"]["E_lot_sale"]
        self.assertEqual((e["conservative"]["income"], e["conservative"]["net_profit"]), (90.0, 39.0))
        inc = be.evaluate({"platform": "T", "item_id": "4", "price": 50},
                          be.Inventory("T:4", items=[self.item(identification=be.CONFIRMED,
                                                               inclusion=be.CONFIRMED)], complete=False),
                          self.idx.quotes, lot_quote=lq)["strategies"]["E_lot_sale"]
        self.assertEqual(inc["conservative"]["status"], "inventario_incompleto")

    def test_lo_conservado_no_es_ingreso(self):
        a = self.item(identification=be.CONFIRMED, inclusion=be.CONFIRMED)
        inv = be.Inventory("T:5", items=[a], complete=True)
        be.normalize_inventory(inv)          # los uid se asignan al normalizar
        ev = be.evaluate({"platform": "T", "item_id": "5", "price": 10}, inv, self.idx.quotes, keep=[a.uid])
        d = ev["strategies"]["D_keep"]["expected"]
        self.assertEqual(d["income"], 0.0)
        self.assertGreater(d["inventory_value_kept"], 0)
        self.assertEqual(d["net_profit"], -10.0)


class TestDesdeLaBD(unittest.TestCase):
    def test_observaciones(self):
        c = sqlite3.connect(":memory:")
        c.execute("CREATE TABLE deals (deal_id TEXT, platform TEXT, item_id TEXT, title TEXT, sold_price REAL, "
                  "sold_at TEXT, status TEXT, radar_id TEXT)")
        c.execute("CREATE TABLE alert_outcomes (deal_id TEXT, platform TEXT, item_id TEXT, final_status TEXT, "
                  "last_price REAL, first_unavailable_at TEXT, published_at REAL, alert_at TEXT)")
        c.execute("CREATE TABLE market_seen_items (platform TEXT, item_id TEXT, title TEXT, price REAL, seen_at TEXT, "
                  "state TEXT)")
        c.executemany("INSERT INTO deals VALUES (?,?,?,?,?,?,?,?)", [
            ("d1", "WALLAPOP", "1", "Nintendo 3DS XL roja", 70, at(3), "sold", "new_3ds_family"),
            ("d2", "WALLAPOP", "2", "Mario Kart 7 3DS", None, None, "alerted", "new_3ds_family"),
            ("d3", "WALLAPOP", "3", "Lote 3DS con juegos", None, None, "alerted", "new_3ds_family"),
            ("d4", "WALLAPOP", "4", "Pokemon X 3DS", None, None, "alerted", "new_3ds_family")])
        c.executemany("INSERT INTO alert_outcomes VALUES (?,?,?,?,?,?,?,?)", [
            ("d2", "WALLAPOP", "2", "sold", 25, at(4), None, at(6)),
            ("d3", "WALLAPOP", "3", "sold", 90, at(4), None, at(6)),
            ("d4", "WALLAPOP", "4", "gone", 30, at(1), None, at(3))])
        c.executemany("INSERT INTO market_seen_items VALUES (?,?,?,?,?,?)", [
            ("WALLAPOP", "2", "Mario Kart 7 3DS", 25, at(5), "seen"),          # el mismo anuncio que d2
            ("VINTED", "9", "Mario Kart 7 3DS", 24, at(2), "reserved"),
            ("WALLAPOP", "10", "Mario Kart 7 3DS", 1, at(2), "seen")])
        st = {}
        os_ = pv.observations_from_db(c, now=NOW, stats=st)
        by = {(o.reference_id, o.evidence_type): o for o in os_}
        self.assertEqual(by[("deal:d1", pv.OWN_SALE)].price, 70)
        self.assertEqual(by[("WALLAPOP:2", pv.EXTERNAL_SALE)].price, 25)
        self.assertIsNone(by[("WALLAPOP:4", pv.DISAPPEARED)].price)          # desaparecido: sin precio
        self.assertIn("dias_publicado:2.0", by[("WALLAPOP:4", pv.DISAPPEARED)].data_quality)
        self.assertNotIn(("WALLAPOP:3", pv.EXTERNAL_SALE), by)              # el lote no da precio
        self.assertEqual(st["outcome:lote"], 1)
        self.assertEqual(st["listed:ya_en_resultados"], 1)
        self.assertIn("reservado", by[("VINTED:9", pv.LISTED)].data_quality)
        self.assertEqual(by[("WALLAPOP:10", pv.UNKNOWN_PRICE)].price, None)  # 1 €: precio de reclamo
        self.assertEqual(pv.save_observations(c, os_), len(os_))
        self.assertEqual(pv.save_observations(c, os_), len(os_))          # idempotente
        self.assertEqual(c.execute("SELECT COUNT(*) FROM p2p_observations").fetchone()[0], len(os_))


if __name__ == "__main__":
    unittest.main()
