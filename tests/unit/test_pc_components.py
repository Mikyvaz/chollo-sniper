"""Radares de componentes de PC y HDD por tope de chollo (26/11/2026).

- product_kind = "pc_component": la placa base, la caja o el disipador son el producto (no despiece).
- alert_rule = "price_cap": se avisa si el precio no supera el tope del modelo identificado, sin margen mínimo.
- Todos son compra para uso propio (mode = "personal"), decidido por el usuario el 26/11/2026.
"""
import sqlite3
import unittest

import _harness  # noqa: F401  (debe ir primero)
import core_engine as ce
from fraud_signals import evaluate_fraud_risk

CFG = ce.load_config()
TARGETS = {t["id"]: t for t in CFG["targets"]}
GB = CFG["global_blacklist"]
# Pausados en la iteración 2 (10/12/2026). Sus filtros se siguen probando sobre una copia activa.
PAUSED_IT2 = ("pc_cpus", "pc_motherboards", "pc_ram", "pc_cases", "pc_coolers", "rtx_gpus")


def passes(radar, title, desc, price):
    target = dict(TARGETS[radar], enabled=True) if radar in PAUSED_IT2 else TARGETS[radar]
    return ce.passes_filters(title, desc, price, target, GB)


def ai(model, valid=True, conf="alta", est=0):
    return {"is_valid_deal": valid, "is_pro_seller": False, "has_defect_or_missing_parts": False,
            "visual_confidence": conf, "identified_model": model, "cex_search_query": model,
            "estimated_resale_price": est}


def math(radar, price, model, landed=None, cex=None, est=0, **overrides):
    data = ai(model, est=est)
    target = dict(TARGETS[radar], **overrides)
    res = ce.evaluate_deal_math_and_score(price=price, landed_cost=landed if landed is not None else price,
                                          target=target, ai_data=data, cex_data=cex)
    return res, data


class TestConfig(unittest.TestCase):
    def test_ps5_pausado(self):
        self.assertFalse(TARGETS["ps5_consoles_gta6"]["enabled"])
        self.assertFalse(passes("ps5_consoles_gta6", "PS5 Slim lector", "Perfecta, con mando", 280))

    def test_radares_nuevos_activos_y_por_tope(self):
        for tid in ("pc_cpus", "pc_motherboards", "pc_ram", "pc_cases", "pc_coolers", "rtx_gpus", "hdd_server_storage"):
            t = TARGETS[tid]
            with self.subTest(radar=tid):
                self.assertEqual(t["enabled"], tid not in PAUSED_IT2)
                self.assertEqual(t["alert_rule"], "price_cap")
                self.assertEqual(t["product_kind"], "pc_component")
                self.assertTrue(t["require_submodel_match"])
                self.assertFalse(t["offer_sniping"], "sin zona de regateo: max_price es el tope de búsqueda")
                self.assertEqual(t["max_price"], max(c["max_price"] for c in t["submodel_price_caps"]))
                for c in t["submodel_price_caps"]:
                    if c["max_price"] > 5:
                        self.assertGreater(c["ref_price"], c["max_price"])
                self.assertEqual(t["mode"], "personal")
                self.assertIn("PERSONAL", t["name"])


class TestFiltrosComponentes(unittest.TestCase):
    def test_pasan(self):
        casos = [
            ("pc_cpus", "Intel Core i5-12400", "Procesador con gráfica integrada, funciona perfecto", 60),
            ("pc_cpus", "i5 12600K", "Sin overclock, con caja original", 85),
            ("pc_cpus", "Intel i5-13500 LGA1700", "Desmontado de mi equipo", 125),
            ("pc_motherboards", "Placa base ASUS PRIME B760-PLUS D4", "DDR4, con chapa I/O", 55),
            ("pc_motherboards", "Asus Prime H770-Plus D4", "Funciona perfecta", 75),
            ("pc_motherboards", "MSI PRO Z690-A WIFI DDR4", "Placa base LGA1700", 95),
            ("pc_ram", "Kingston Fury DDR4 32GB (2x16GB) 3200MHz", "Memoria de sobremesa, no ECC", 85),
            ("pc_ram", "Crucial Ballistix 64GB 2x32GB DDR4 3200", "Kit de sobremesa", 160),
            ("pc_cases", "Caja Fractal Design Define R5", "Torre ATX, compatible ATX, Micro-ATX y Mini-ITX", 30),
            ("pc_cases", "Fractal Meshify 2 negra", "Caja ATX con 3 ventiladores", 55),
            ("pc_coolers", "Disipador Thermalright Peerless Assassin 120 SE", "Con anclajes AM4 y LGA1700", 15),
            ("rtx_gpus", "RTX 3060 12GB MSI Ventus", "La saco de mi ordenador, funciona perfecta", 200),
            ("rtx_gpus", "Gigabyte RTX3060 12GB", "Sin minería", 210),
            ("rtx_gpus", "RTX 4060 Ti 16GB ASUS Dual", "Con factura", 340),
            ("rtx_gpus", "Zotac RTX 5060 Ti 16GB", "Como nueva", 440),
            ("rtx_gpus", "EVGA RTX 3090 FTW3 24GB", "Perfecta", 800),
            ("rtx_gpus", "RTX 3060 12GB Gigabyte", "Es la de 12GB, no la versión de 8GB", 200),
            ("rtx_gpus", "RTX 3060 12GB Asus Dual", "Tiene más VRAM que la 3060 Ti", 210),
            ("rtx_gpus", "RTX 4060 Ti 16GB", "No es la de 8 GB", 330),
            ("hdd_server_storage", "Seagate Exos X16 12TB", "SATA, salud buena en CrystalDiskInfo", 230),
            ("hdd_server_storage", "Toshiba MG08ACA16TE 16TB", "Disco SATA 3.5, no es SAS", 290),
            ("hdd_server_storage", "WD Ultrastar DC HC520 12TB", "HUH721212ALE600 SATA", 235),
            ("hdd_server_storage", "Seagate Exos 7E8 4TB", "SATA 3.5", 60),
        ]
        for radar, title, desc, price in casos:
            with self.subTest(title=title):
                self.assertTrue(passes(radar, title, desc, price))

    def test_bloqueados(self):
        casos = [
            ("pc_cpus", "Intel Core i5-12400F", "Sin gráfica", 55),
            ("pc_cpus", "i5 12600KF", "", 80),
            ("pc_cpus", "Intel i5-12400", "", 70),                       # por encima de 65 €
            ("pc_cpus", "Portátil con i5-13500H", "", 120),
            ("pc_motherboards", "ASUS PRIME B760-PLUS DDR5", "", 55),
            ("pc_motherboards", "ASUS TUF GAMING B760-PLUS WIFI D4", "", 55),
            ("pc_motherboards", "MSI PRO Z690-A DDR4", "", 110),           # por encima de 100 €
            ("pc_ram", "Kingston 32GB DDR4 3200 SODIMM", "Para portátil", 60),
            ("pc_ram", "Samsung 64GB DDR4 RDIMM ECC registered", "", 120),
            ("pc_ram", "Corsair Vengeance DDR4 32GB 2x16", "", 95),          # por encima de 90 €
            ("pc_ram", "Kingston 16GB 2x8GB DDR4 3200", "", 40),
            ("pc_cases", "Fractal Meshify 2 Compact", "", 50),
            ("pc_cases", "Fractal Define R5", "", 40),                     # por encima de 35 €
            ("pc_coolers", "Peerless Assassin 120 SE", "", 18),
            ("rtx_gpus", "RTX 4060 Ti 8GB", "", 300),
            ("rtx_gpus", "RTX 3060 Ti", "", 200),
            ("rtx_gpus", "RTX 4060 Dual", "", 250),
            ("rtx_gpus", "RTX 3060 12GB", "", 230),                       # por encima de 220 €
            ("rtx_gpus", "PC gaming completo RTX 3090", "pc completo con i9", 800),
            ("hdd_server_storage", "Seagate Exos X16 12TB SAS", "12Gb/s", 200),
            ("hdd_server_storage", "Seagate Exos 2TB", "", 30),
            ("hdd_server_storage", "Seagate Exos X18 18TB", "", 290),
            ("hdd_server_storage", "Toshiba MG07ACA12TE 12TB", "", 210),      # MG07: tope 200 €
            ("hdd_server_storage", "Disco duro WD Blue 12TB", "", 150),       # no es de servidor
            ("hdd_server_storage", "Seagate Exos X16", "SATA", 100),          # sin capacidad no hay tope
            # El modelo en la descripción no convierte otro producto en candidato (anuncios reales del 26/11)
            ("rtx_gpus", "Xbox Series S 500gb", "También vendo una RTX 3060 12GB", 150),
            ("rtx_gpus", "CPU Intel Core i9-14900KF", "Probado con una RTX 3090", 370),
            ("pc_ram", "Chromebook Lenovo 14e (sin cargador)", "4GB DDR4, 64GB eMMC", 85),
            ("pc_ram", "BA RADIO GPS ANDROID 10 VW SEAT", "2GB DDR4 64GB", 58),
        ]
        for radar, title, desc, price in casos:
            with self.subTest(title=title, price=price):
                self.assertFalse(passes(radar, title, desc, price))

    def test_consolas_siguen_bloqueando_despiece(self):
        self.assertFalse(passes("switch_oled", "Placa base Nintendo Switch OLED", "Para reparar", 60))
        self.assertFalse(passes("switch_oled", "Nintendo Switch OLED", "Vendo la placa base suelta", 90))
        self.assertFalse(passes("rtx_gpus", "RTX 3060 12GB", "Para piezas, no da imagen", 150))


class TestAntifraudeComponentes(unittest.TestCase):
    def test_placa_base_no_es_defecto_en_componentes(self):
        r = evaluate_fraud_risk("Placa base ASUS PRIME B760-PLUS D4", "Funciona perfecta", 55,
                                radar_id="pc_motherboards", product_kind="pc_component")
        self.assertNotIn("PRODUCT_DEFECT", [h["code"] for h in r["hits"]])

    def test_placa_base_sigue_siendo_defecto_en_consolas(self):
        r = evaluate_fraud_risk("Nintendo Switch", "Solo la placa base", 40, radar_id="switch_std_lite")
        self.assertIn("PRODUCT_DEFECT", [h["code"] for h in r["hits"]])

    def test_firma_con_diccionarios(self):
        item = {"title": "Placa base MSI PRO Z690-A DDR4", "description": "Perfecta", "price": 90}
        r = evaluate_fraud_risk(item, TARGETS["pc_motherboards"])
        self.assertNotIn("PRODUCT_DEFECT", [h["code"] for h in r["hits"]])
        self.assertTrue(evaluate_fraud_risk(item, {"id": "x"})["hits"])

    def test_averia_real_sigue_bloqueando(self):
        r = evaluate_fraud_risk("Placa base B760-PLUS D4", "No enciende", 30, radar_id="pc_motherboards",
                                product_kind="pc_component")
        self.assertIn("PRODUCT_DEFECT", [h["code"] for h in r["hits"]])


class TestPromptsIntactos(unittest.TestCase):
    """Los textos de Puerta 1 y 2 del resto de radares no cambian (su caché de IA depende del prompt)."""

    def test_resto_de_radares_byte_a_byte(self):
        for tid in ("switch_oled", "new_3ds_family", "apple_high_liquidity", "simracing_wheels"):
            t = TARGETS[tid]
            with self.subTest(radar=tid):
                self.assertEqual(ce._prescreen_not_product_examples(t), "caja vacía, funda, manual, cables, juego suelto")
                self.assertEqual(ce._vision_photo_rule(t),
                                 "1. FOTOS: Si solo hay juego/funda/caja vacía o consola incompleta (ej: Switch sin Joy-Cons) "
                                 "-> is_valid_deal=false, has_defect_or_missing_parts=true.\n")

    def test_componentes_no_rechazan_la_caja_de_pc(self):
        t = TARGETS["pc_cases"]
        self.assertNotIn("caja vacía", ce._prescreen_not_product_examples(t))
        self.assertIn("torre", ce._vision_photo_rule(t))

    def test_guias_caben_en_los_prompts(self):
        for tid in ("pc_cpus", "pc_motherboards", "pc_ram", "pc_cases", "pc_coolers", "rtx_gpus", "hdd_server_storage"):
            guide = TARGETS[tid]["ai_valuation_guide"]
            with self.subTest(radar=tid):
                self.assertTrue(guide.startswith("RECHAZA"), "las reglas duras primero (Puerta 1 corta a 250)")
                self.assertLessEqual(len(guide), 450)


class TestTopeDeChollo(unittest.TestCase):
    def test_aprueba_en_el_tope_aunque_el_margen_sea_pequeno(self):
        (ok, score, opt, net, _, msg), data = math("pc_cpus", 65, "Intel Core i5-12400")
        self.assertTrue(ok, msg)
        self.assertEqual((opt, net), (90, 25))
        self.assertEqual(data["deal_type"], "direct_chollo")
        self.assertTrue(data["price_cap_hit"])
        self.assertEqual(score, 8)

    def test_rechaza_por_encima_del_tope(self):
        (ok, *_rest), _ = math("pc_cpus", 70, "Intel Core i5-12400")
        self.assertFalse(ok)

    def test_tope_del_modelo_identificado_no_el_del_radar(self):
        (ok, *_rest), _ = math("pc_cpus", 120, "Intel Core i5-12400")    # 120 < tope del radar (130), > 65
        self.assertFalse(ok)

    def test_modelo_fuera_del_radar(self):
        (ok, _s, _o, _n, _c, msg), _ = math("pc_cpus", 60, "Intel Core i5-11400")
        self.assertFalse(ok)
        self.assertIn("fuera de los buscados", msg)

    def test_variante_bloqueada_por_la_ia(self):
        (ok, *_rest), _ = math("pc_cpus", 50, "Intel Core i5-12400F")
        self.assertFalse(ok)
        (ok, *_rest), _ = math("rtx_gpus", 300, "RTX 4060 Ti 8GB")
        self.assertFalse(ok)

    def test_nota_10_solo_con_respaldo_real_de_cex_y_en_reventa(self):
        cex = {"cash": 250.0, "voucher": 300.0, "sell": 375.0, "box_name": "MSI GeForce RTX 3060 Ventus 2X 12G OC"}
        (ok, score, *_r), data = math("rtx_gpus", 210, "RTX 3060 12GB", landed=220, cex=cex, mode="resale")
        self.assertTrue(ok)
        self.assertEqual(score, 10)
        self.assertTrue(ce.is_top_deal(data["deal_type"], score, "resale"))
        (ok, score, *_r), _ = math("rtx_gpus", 210, "RTX 3060 12GB", landed=220, mode="resale")
        self.assertEqual(score, 8)
        # Compra personal: nunca «compra asistida» (nota 10 / ntfy prioridad 5), aunque CeX pague más
        (ok, score, *_r), data = math("rtx_gpus", 210, "RTX 3060 12GB", landed=220, cex=cex)
        self.assertTrue(ok)
        self.assertLess(score, 10)
        self.assertFalse(ce.is_top_deal(data["deal_type"], score, "personal"))

    def test_hdd_personal_no_depende_de_la_estimacion_de_la_ia(self):
        # La IA estima 180 € (por debajo del precio): en modo ahorro se habría descartado.
        (ok, score, opt, net, _, msg), data = math("hdd_server_storage", 230, "Seagate Exos X16 12TB", est=180)
        self.assertTrue(ok, msg)
        self.assertEqual(opt, 330)
        self.assertFalse(ce.is_top_deal(data["deal_type"], score, "personal"))

    def test_hdd_toshiba_mg07_tiene_tope_propio(self):
        (ok, *_r), _ = math("hdd_server_storage", 210, "Toshiba MG07ACA12TE 12TB")
        self.assertFalse(ok)
        (ok, *_r), data = math("hdd_server_storage", 195, "Toshiba MG07ACA12TE 12TB")
        self.assertTrue(ok)
        self.assertEqual(data["ref_price"], 300)

    def test_hdd_fuera_de_rango(self):
        for model in ("Seagate Exos 2TB", "Seagate Exos X18 18TB"):
            with self.subTest(model=model):
                (ok, *_r), _ = math("hdd_server_storage", 30, model)
                self.assertFalse(ok)

    def test_precio_anomalo_marca_alto_riesgo(self):
        (ok, score, *_r), data = math("rtx_gpus", 250, "RTX 3090 24GB")
        self.assertTrue(ok)
        self.assertEqual(data["deal_type"], "high_risk_opportunity")

    def test_pre_gate_cex_no_filtra_radares_por_tope(self):
        item = {"price": 200, "title": "RTX 3060 12GB"}
        self.assertEqual(ce.pre_gate_cex_offer_margin(None, item, TARGETS["rtx_gpus"]), (True, "personal_or_no_price"))
        resale = dict(TARGETS["rtx_gpus"], mode="resale")
        self.assertEqual(ce.pre_gate_cex_offer_margin(None, item, resale), (True, "price_cap_radar"))


class TestAvisoSonoro(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.seller = {"seller_reviews_count": 12, "seller_rating": 4.8}

    def test_hdd_personal_suena_al_llegar_al_tope(self):
        push, why = ce.decide_alert_push(self.conn, "WALLAPOP", "direct_chollo", 5, mode="personal",
                                         seller=self.seller, score=8, price_cap_hit=True)
        self.assertTrue(push, why)

    def test_personal_sin_tope_sigue_exigiendo_margen(self):
        push, _ = ce.decide_alert_push(self.conn, "WALLAPOP", "direct_chollo", 5, mode="personal",
                                       seller=self.seller, score=8)
        self.assertFalse(push)

    def test_reventa_por_tope_con_poco_margen_va_en_silencio(self):
        push, why = ce.decide_alert_push(self.conn, "WALLAPOP", "direct_chollo", 25, mode="resale",
                                         seller=self.seller, score=8, price_cap_hit=True)
        self.assertFalse(push)
        self.assertIn("margen", why)

    def test_seguridad_no_cambia(self):
        push, why = ce.decide_alert_push(self.conn, "WALLAPOP", "direct_chollo", 50, mode="personal",
                                         seller={"seller_reviews_count": 0}, score=8, price_cap_hit=True)
        self.assertFalse(push)
        self.assertIn("sin valoraciones", why)


class TestCexComponentes(unittest.TestCase):
    def test_ram_no_se_cruza_con_pcs(self):
        self.assertFalse(ce._box_matches_query_and_radar(
            "Lenovo M715Q Tiny/Ryz 3 PRO 8300G/4GB DDR4/32GB SSD/W10/B", "PC Sobremesa - Windows",
            "DDR4 32GB 3200", target=TARGETS["pc_ram"]))

    def test_cpu_no_se_cruza_con_la_version_f(self):
        q = "Intel Core i5-12400"
        self.assertFalse(ce._box_matches_query_and_radar(
            "Intel Core i5-12400F (0EC + 6PC/12T @ 4.4GHz) LGA1700", "Intel Procesadores", q, target=TARGETS["pc_cpus"]))
        self.assertTrue(ce._box_matches_query_and_radar(
            "Intel Core i5-12400 (0EC + 6PC/12T @ 4.4GHz) LGA1700", "Intel Procesadores", q, target=TARGETS["pc_cpus"]))

    def test_gpu_16gb_no_se_cruza_con_8gb(self):
        self.assertFalse(ce._box_matches_query_and_radar(
            "Asus GeForce RTX 4060 Ti Dual OC 8GB GDDR6", "Tarjetas Graficas - PCi-E", "GeForce RTX 4060 Ti 16GB",
            target=TARGETS["rtx_gpus"], context_text="RTX 4060 Ti 16GB"))
        self.assertTrue(ce._box_matches_query_and_radar(
            "MSI GeForce RTX 3060 Ventus 2X 12G OC 12GB GDDR6", "Tarjetas Graficas - PCi-E", "GeForce RTX 3060 12GB",
            target=TARGETS["rtx_gpus"], context_text="RTX 3060 12GB"))


if __name__ == "__main__":
    unittest.main()
