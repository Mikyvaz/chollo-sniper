# -*- coding: utf-8 -*-
"""6C.6 · Correcciones de la auditoría de 6C Fase 1 (18/12/2026): consolas sin valorar en lotes, basura en la cola del
catálogo y fichas ajenas en el espejo, y la columna `inventory_complete` frente a `summary.incomplete`.

Sin red, sin IA. Las fichas CeX reproducen nombres y precios del espejo de producción del 18/12/2026; las salidas de
visión son FIXTURES SINTÉTICAS con la forma del esquema v2 y no contienen datos de vendedores."""
import _harness  # noqa: F401  (debe ir primero)

import sqlite3
import time
import unittest

import bundle_engine as be
import catalog_intel as ci
import core_engine as ce
import vision_adapter as va

BOXES = [
    # Switch 2 (espejo del 18/12/2026): la consola de serie lleva «(Sin DLC)»; la edición Zelda es otra cosa
    ("S2_S", "Switch 2, 256GB BEE-001(-01) + Negro Joy-Con 2, (Sin DLC) Sin Caja", "Switch 2 Consolas", 279, 324, 450),
    ("S2_C", "Switch 2 Consola, 256GB + Joy-Con 2 Negro, (Sin DLC) Caja", "Switch 2 Consolas", 285, 331, 460),
    ("S2_R", "Switch 2 Consola, 256GB + Joy-Con 2 Negro, (Sin DLC) Rebajada", "Switch 2 Consolas", 266, 309, 430),
    ("S2_Z", "Switch 2, 256GB Legend of Zelda 40th Edición + Verde Joy-Con 2, Caja", "Switch 2 Consolas", 407, 434, 550),
    # Switch V1/V2 (nombres de CeX con los Joy-Con de color: el cuerpo es negro en todas)
    ("SWN_S", "Nintendo Switch, 32GB + Joy-Con Azul/Rojo Neon, Sin Caja", "Switch Consolas", 70, 99, 160),
    ("SWG_S", "Nintendo Switch, 32GB + Joy-Con Gris, Sin Caja", "Switch Consolas", 72, 101, 165),
    ("SWLG", "Nintendo Switch Lets Go+Joy-Con Amarillo/Marron (Sin Juego/Ball), Sin Caja", "Switch Consolas", 79, 112, 180),
    # PSP-1000: CeX la llama «Basic Pack» / «Value Pack»; la E1000 «Street» es otro modelo
    ("PB_N", "PSP Basic Pack Negra, Sin Caja", "PSP Consolas", 52, 74, 110),
    ("PV_S", "Sony PSP Value Pack Sin Caja Disc (2.0)", "PSP Consolas", 55, 78, 115),
    ("PE_N", "PSP E1000 \"Street\" Negra, Sin Caja", "PSP Consolas", 41, 58, 90),
    ("P3_B", "PSP Slim & Lite 3000 Blanca, Caja", "PSP Consolas", 92, 130, 190),
    ("MK8", "Mario Kart 8 Deluxe", "Switch Juegos", 25, 32, 45),
]


def mirror():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE cex_catalog_mirror (box_id TEXT PRIMARY KEY, box_name TEXT, category_name TEXT,"
                 " cash_price REAL, voucher_price REAL, sell_price REAL, last_synced TIMESTAMP)")
    conn.executemany("INSERT INTO cex_catalog_mirror VALUES (?, ?, ?, ?, ?, ?, datetime('now'))", BOXES)
    conn.execute("CREATE TABLE cex_query_hits (query TEXT PRIMARY KEY, hits_json TEXT, fetched_at TIMESTAMP)")
    return conn


def console(product, platform, variant=None, **kw):
    return be.BundleItem("console", product, platform=platform, variant=variant, identification=be.CONFIRMED,
                         inclusion=be.CONFIRMED, **kw)


def ids(quotes, match=("exact", "compatible")):
    return sorted(q.ref["box_id"] for q in quotes if q.variant_match in match)


TARGETS = {t["id"]: t for t in ce.load_config()["targets"]}


def vision(items, product="Nintendo Switch"):
    return {"main_product_present": True, "product": product, "variant": "", "items": items,
            "authenticity": "no_verificable", "condition": "ok", "confidence": "alta", "evaluable": True, "notes": ""}


def vitem(name, cat, **kw):
    d = {"name": name, "category": cat, "qty": 1, "inclusion": "confirmada", "photos": [1]}
    d.update(kw)
    return d


# ---------------------------------------------------------------------------------------------------------------------
# BUG 1 · consolas sin valorar en lotes
# ---------------------------------------------------------------------------------------------------------------------
class TestConsolasEnLotes(unittest.TestCase):
    def setUp(self):
        self.conn = mirror()

    def test_switch2_de_serie_empareja_con_sin_dlc(self):
        qs = be.cex_quotes_from_db(self.conn, console("Nintendo Switch 2", "switch 2"))
        self.assertEqual(ids(qs), ["S2_C", "S2_S"])                  # «(Sin DLC)» es la de serie
        self.assertNotIn("S2_Z", ids(qs))                              # edición Zelda: solo si el lote la dice
        self.assertNotIn("S2_R", ids(qs))                              # «Rebajada» es otro estado
        v = be.value_item(console("Nintendo Switch 2", "switch 2"), qs)
        self.assertEqual(v.status, "partial")                          # caja sin fijar: rango, sin elegir cara
        self.assertEqual((v.cex_range["cash_low"], v.cex_range["cash_high"]), (279.0, 285.0))
        self.assertEqual(v.cex.cash, 279.0)                            # el conservador toma la más baja

    def test_switch2_con_caja_es_exacta_en_grado(self):
        it = console("Nintendo Switch 2", "switch 2", packaging={"box": True})
        self.assertEqual(ids(be.cex_quotes_from_db(self.conn, it)), ["S2_C"])

    def test_edicion_zelda_solo_si_el_lote_la_dice(self):
        it = console("Nintendo Switch 2", "switch 2", edition="Legend of Zelda 40th")
        self.assertIn("S2_Z", ids(be.cex_quotes_from_db(self.conn, it)))

    def test_psp_1000_empareja_con_basic_y_value_pack(self):
        qs = be.cex_quotes_from_db(self.conn, console("Sony PSP", "psp", "1000"))
        self.assertEqual(ids(qs, ("exact",)), ["PB_N", "PV_S"])
        self.assertNotIn("PE_N", ids(qs))                              # E1000 «Street»: otro modelo
        self.assertNotIn("P3_B", ids(qs))
        self.assertEqual(be.value_item(console("Sony PSP", "psp", "1000"), qs).cex.cash, 52.0)

    def test_lets_go_es_edicion_especial(self):
        qs = be.cex_quotes_from_db(self.conn, console("Nintendo Switch", "switch"))
        self.assertNotIn("SWLG", ids(qs))
        self.assertEqual(ids(qs), ["SWG_S", "SWN_S"])                  # V1/V2 sin fijar: rango de la familia

    def test_color_sin_ficha_no_deja_la_consola_sin_valorar(self):
        # «negro» es el cuerpo de cualquier Switch: ninguna ficha lo nombra → valen todas las del modelo (rango)
        it = console("Nintendo Switch", "switch", attributes={"color": "negro"})
        qs = be.cex_quotes_from_db(self.conn, it)
        self.assertEqual(ids(qs), ["SWG_S", "SWN_S"])
        self.assertFalse(any(q.variant_match == "exact" for q in qs))
        v = be.value_item(it, qs)
        self.assertEqual((v.status, v.cex.cash), ("partial", 70.0))

    def test_color_con_ficha_descarta_los_demas_colores(self):
        it = console("Nintendo Switch", "switch", attributes={"color": "gris"})
        self.assertEqual(ids(be.cex_quotes_from_db(self.conn, it)), ["SWG_S"])

    def test_dock_con_otros_nombres_y_tarjetas_ar_van_con_la_consola(self):
        sw = be.BundleItem("console", "Nintendo Switch", platform="switch")
        for name in ("Estación de acoplamiento", "Base de Nintendo Switch", "Docking station", "Dock"):
            self.assertTrue(be._is_console_part(sw, be.BundleItem("accessory", name, platform="switch")), name)
        self.assertFalse(be._is_console_part(sw, be.BundleItem("accessory", "Funda de transporte", platform="switch")))
        ds = be.BundleItem("console", "Nintendo 3DS", platform="3ds", variant="3DS")
        self.assertTrue(be._is_console_part(ds, be.BundleItem("accessory", "Tarjetas AR", platform="3ds")))

    def test_titulo_switch2_y_foto_switch_es_una_sola_consola(self):
        # Lote 1 de la auditoría: el título dice Switch 2, la foto muestra una Switch. Valorar las dos fichas
        # inventaría un lote de dos consolas (+300 €); solo cuenta la que se ve.
        raw = vision([vitem("Nintendo Switch", "consola", color="Negro",
                            uncertainty="El texto menciona Switch 2, la foto muestra una Switch estándar"),
                      vitem("Mario Kart 8 Deluxe", "juego", platform="Nintendo Switch", format="fisico")])
        inv, _res = va.inventory_for_listing("V:1", "Nintendo Switch 2 con Mario Kart", "", TARGETS["switch2_consoles"],
                                             vision_raw=raw)
        cons = {i.platform: i for i in inv.items if i.category == "console"}
        self.assertEqual(cons["switch 2"].inclusion, be.CONTRADICTORY)
        self.assertIn("texto_y_fotos_no_coinciden", cons["switch 2"].uncertainty)
        self.assertNotEqual(cons["switch"].inclusion, be.CONTRADICTORY)
        self.assertFalse(inv.complete)
        ev = be.evaluate({"platform": "V", "item_id": "1", "price": 220.0, "landed_cost": 220.0}, inv,
                         lambda it: be.cex_quotes_from_db(self.conn, it))
        for sc in be.SCENARIOS:
            income = ev["strategies"]["A_cex_cash"][sc]["income"] or 0
            self.assertLess(income, 279.0, sc)                         # la Switch 2 no entra en ningún escenario

    def test_lote_con_dos_consolas_de_verdad_no_se_toca(self):
        raw = vision([vitem("Nintendo Switch", "consola"), vitem("Nintendo Switch 2", "consola")])
        inv, _ = va.inventory_for_listing("V:2", "Switch 2 y Switch", "", TARGETS["switch2_consoles"], vision_raw=raw)
        self.assertFalse(any(i.inclusion == be.CONTRADICTORY for i in inv.items if i.category == "console"))


# ---------------------------------------------------------------------------------------------------------------------
# BUG 2 · cola del catálogo y ampliación
# ---------------------------------------------------------------------------------------------------------------------
JUNK = ("Tarjetas AR", "Base de Nintendo Switch", "Cable USB", "Housse de transport", "Custodia rigida",
        "Funda protectora", "Funda para consola con diseño de perro", "Estación de acoplamiento", "Pouch",
        "Grip para Joy-Con", "Protector de pantalla", "Carrying case", "Cargador", "Stylus", "Correas",
        "Manuales y documentos", "Tarjeta de memoria 2 GB", "Funda Pro Controller")


class TestColaDelCatalogo(unittest.TestCase):
    def test_basura_y_piezas_incluidas_no_se_catalogan(self):
        for name in JUNK:
            self.assertFalse(ci.worth_cataloging("accessory", name), name)
        for name in ("Pro Controller", "Amiibo Mario", "Memory Stick Pro Duo 4GB", "Joy-Con Neon"):
            self.assertTrue(ci.worth_cataloging("accessory", name), name)
        self.assertTrue(ci.worth_cataloging("game", "Ape Escape P"))
        self.assertTrue(ci.worth_cataloging("console", "Sony PSP", "1000", "variante_sin_ficha"))
        self.assertFalse(ci.worth_cataloging("console", "Nintendo Switch 2", None, "variante_sin_ficha"))

    def test_consola_sin_variante_no_va_a_revision(self):
        item = {"uid": "u", "category": "console", "product": "Nintendo Switch", "platform": "switch", "variant": None,
                "counts_as": "standalone", "identification": "probable", "uncertainty": []}
        val = {"uid": "u", "status": "unknown", "rejected": [{"reason": "variante_incompatible"}]}
        self.assertIsNone(ci.missing_reason(val, item))               # las fichas existen: no es cosa del catálogo
        item_v = dict(item, variant="OLED")
        self.assertEqual(ci.missing_reason(val, item_v), "variante_sin_ficha")

    def _ev(self, items):
        inv, vals = [], []
        for i, (cat, name) in enumerate(items):
            inv.append({"uid": f"u{i}", "category": cat, "product": name, "platform": "switch", "quantity": 1,
                        "counts_as": "standalone", "identification": "probable", "uncertainty": [], "attributes": {}})
            vals.append({"uid": f"u{i}", "status": "unknown", "rejected": []})
        return {"listing": {"platform": "VINTED", "item_id": "1", "radar_id": "switch_oled"},
                "inventory": {"items": inv}, "valuations": vals}

    def test_collect_missing_solo_juegos_y_accesorios_con_valor(self):
        ev = self._ev([("accessory", n) for n in JUNK] + [("game", "Splatoon 3"), ("accessory", "Pro Controller")])
        got = sorted(e["display"] for e in ci.collect_missing([ev]))
        self.assertEqual(got, ["Pro Controller", "Splatoon 3"])

    def _queue_with_junk(self, conn):
        ci.ensure_queue(conn)
        now = time.time()
        rows = [("accessory:3ds:tarjetas ar", "accessory", "3ds", "Tarjetas AR", "Tarjetas AR 3DS", 15.6),
                ("accessory:switch:base de nintendo switch", "accessory", "switch", "Base de Nintendo Switch",
                 "Base de Nintendo Switch", 14.0),
                ("accessory:switch 2:housse de transport", "accessory", "switch 2", "Housse de transport",
                 "Housse de transport Switch 2", 13.0),
                ("accessory:psp:custodia rigida", "accessory", "psp", "Custodia rigida", "Custodia rigida PSP", 12.5),
                ("game:splatoon3-switch", "game", "switch", "Splatoon 3", "Splatoon 3 Switch", 9.0)]
        for key, kind, plat, disp, q, prio in rows:
            conn.execute("INSERT INTO catalog_queue (key, kind, platform, display, query, reason, priority, status, "
                         "first_seen, last_seen) VALUES (?,?,?,?,?,'sin_ficha',?,'pending',?,?)",
                         (key, kind, plat, disp, q, prio, now, now))
        conn.execute("INSERT INTO catalog_queue (key, kind, platform, display, query, reason, priority, status, "
                     "first_seen, last_seen) VALUES ('console:switch 2:', 'console', 'switch 2', 'Nintendo Switch 2', "
                     "NULL, 'variante_sin_ficha', 10, 'review', ?, ?)", (now, now))
        conn.commit()

    def test_plan_expansion_salta_la_basura_que_ya_estaba_en_la_cola(self):
        conn = sqlite3.connect(":memory:")
        self._queue_with_junk(conn)
        plan = ci.plan_expansion(conn, {"cex_catalog_expansion": {"enabled": True, "max_queries_per_run": 5}})
        self.assertEqual(plan, [("game:splatoon3-switch", "Splatoon 3 Switch")])

    def test_retirar_basura_es_opcional_y_por_defecto_solo_lista(self):
        conn = sqlite3.connect(":memory:")
        self._queue_with_junk(conn)
        listed = ci.retire_unworthy(conn)
        self.assertEqual(len(listed), 5)                                # 4 accesorios + la Switch 2 sin variante
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM catalog_queue WHERE status='retired'").fetchone()[0], 0)
        ci.retire_unworthy(conn, apply=True)
        st = dict(conn.execute("SELECT key, status FROM catalog_queue").fetchall())
        self.assertEqual(st["game:splatoon3-switch"], "pending")
        self.assertEqual(sum(1 for v in st.values() if v == "retired"), 5)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM catalog_queue").fetchone()[0], 6)   # nada borrado

    def test_expansion_solo_devuelve_lo_que_encaja(self):
        conn = sqlite3.connect(":memory:")
        ci.ensure_queue(conn)
        now = time.time()
        for key, kind, plat, var, q in (("console:psp:1000", "console", "psp", "1000", "Sony PSP 1000 Consola"),
                                        ("game:splatoon3-switch", "game", "switch", None, "Splatoon 3 Switch")):
            conn.execute("INSERT INTO catalog_queue (key, kind, platform, variant, display, query, reason, priority, "
                         "status, first_seen, last_seen) VALUES (?,?,?,?,?,?,'sin_ficha',20,'pending',?,?)",
                         (key, kind, plat, var, q, q, now, now))
        conn.commit()
        hits = {
            "Sony PSP 1000 Consola": [("P1", "PSP Basic Pack Negra, Sin Caja", "PSP Consolas", 52.0, 74.0, 110.0),
                                      ("P3", "PSP Slim & Lite 3000 Blanca, Caja", "PSP Consolas", 92.0, 130.0, 190.0),
                                      ("M1", "Funda movil PSP", "Moviles Accesorios", 1.0, 2.0, 5.0)],
            # consulta negativa: solo fichas ajenas
            "Splatoon 3 Switch": [("X1", "Funda Splatoon", "Moviles Accesorios", 1.0, 2.0, 5.0),
                                  ("X2", "Splatoon 3 Camiseta", "Merchandising", 3.0, 5.0, 12.0)],
        }
        rows = ci.run_expansion(conn, {"cex_catalog_expansion": {"enabled": True}}, lambda q: (hits[q], ""), now=now)
        self.assertEqual([r[0] for r in rows], ["P1"])                 # ni la 3000 ni el accesorio de móvil
        st = dict(conn.execute("SELECT key, status FROM catalog_queue").fetchall())
        self.assertEqual(st, {"console:psp:1000": "resolved", "game:splatoon3-switch": "negative"})


# ---------------------------------------------------------------------------------------------------------------------
# BUG 3 · inventory_complete coherente con summary.incomplete
# ---------------------------------------------------------------------------------------------------------------------
class TestInventarioCompleto(unittest.TestCase):
    def save(self, items, complete=True):
        conn = mirror()
        inv = be.inventory_from_structured("t", items, source="owner")
        inv.complete = complete
        ev = be.evaluate({"platform": "TEST", "item_id": "x", "price": 50.0, "landed_cost": 50.0}, inv,
                         lambda it: be.cex_quotes_from_db(conn, it))
        eid = be.save_evaluation(conn, ev)
        col = conn.execute("SELECT inventory_complete FROM bundle_evaluations WHERE id=?", (eid,)).fetchone()[0]
        return ev, col

    def test_inventario_cerrado_con_articulo_sin_valorar_es_incompleto(self):
        # Lote 4 de la auditoría: inventario cerrado, pero dos artículos sin ficha → resumen incompleto; antes la
        # columna decía 1
        ev, col = self.save([{"category": "game", "product": "Mario Kart 8 Deluxe", "platform": "switch"},
                             {"category": "game", "product": "Juego inventado que no existe", "platform": "switch"}])
        self.assertTrue(ev["inventory"]["complete"])
        self.assertTrue(ev["summary"]["incomplete"])
        self.assertEqual(col, 0)
        self.assertEqual(col, 0 if ev["summary"]["incomplete"] else 1)

    def test_todo_valorado_es_completo(self):
        ev, col = self.save([{"category": "game", "product": "Mario Kart 8 Deluxe", "platform": "switch"}])
        self.assertFalse(ev["summary"]["incomplete"])
        self.assertEqual(col, 1)

    def test_inventario_abierto_es_incompleto(self):
        ev, col = self.save([{"category": "game", "product": "Mario Kart 8 Deluxe", "platform": "switch"}],
                            complete=False)
        self.assertEqual((ev["summary"]["incomplete"], col), (True, 0))

    def test_flag_sin_resumen_cae_al_inventario(self):
        self.assertEqual(be.inventory_complete_flag({"inventory": {"complete": True}}), 1)
        self.assertEqual(be.inventory_complete_flag({"inventory": {"complete": True}, "summary": {"incomplete": True}}),
                         0)


if __name__ == "__main__":
    unittest.main()
