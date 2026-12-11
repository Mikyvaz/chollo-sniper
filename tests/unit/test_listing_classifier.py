"""4B: clasificador determinista de anuncios (sin IA): acciones, motivos, protección de lotes y política (apagada)."""
import _harness  # noqa: F401  (debe ir primero)

import unittest
from unittest import mock

import core_engine as ce
import listing_classifier as lc

CFG = ce.load_config()
T = {t["id"]: dict(t, enabled=True) for t in CFG["targets"]}


def act(radar, title, desc=""):
    c = lc.classify(title, desc, T[radar])
    return c.action, c.reason


class TestConsoles(unittest.TestCase):
    def test_consola_con_accesorios_es_lote_no_rechazo(self):
        for title in ("Nintendo Switch Lite + funda y cargador", "Consola Nintendo Switch con mando pro y juegos",
                      "Je vends une Nintendo switch avec la câble et une manette",
                      "Playstation P PSP avec housse", "Playstation Portable (PSP) met accessoires"):
            radar = "psp_consoles" if "psp" in title.lower() else "switch_std_lite"
            self.assertNotEqual(act(radar, title)[0], "reject", title)

    def test_accesorio_sin_consola(self):
        for title in ("Funda Nintendo Switch Lite", "Joy-Con Nintendo Switch originales", "Joycon switch rojo",
                      "Manette switch pro", "Cargador para Nintendo Switch", "Cámara Sony para PSP"):
            radar = "psp_consoles" if "psp" in title.lower() else "switch_std_lite"
            self.assertEqual(act(radar, title), ("reject", "accessory"), title)

    def test_juego_suelto_en_radar_de_consola(self):
        for title in ("Mario Kart 8 Deluxe Nintendo Switch", "Final Fantasy I PSP Square Enix",
                      "Let's Go Pikachu - Nintendo Switch"):
            radar = "psp_consoles" if "psp" in title.lower() else "switch_std_lite"
            self.assertEqual(act(radar, title), ("reject", "loose_game"), title)

    def test_lotes_con_titulo_generico_se_protegen(self):
        for title in ("Lote consola PSP 3004 con juegos", "Pack Nintendo Switch + 3 juegos",
                      "Mi Nintendo Switch con juegos", "Funda + Nintendo Switch Lite turquesa"):
            radar = "psp_consoles" if "psp" in title.lower() else "switch_std_lite"
            self.assertIn(act(radar, title)[0], ("lot", "ask_ai"), title)

    def test_producto_roto_y_lote_con_roto(self):
        self.assertEqual(act("psp_consoles", "PSP 3004 para piezas"), ("reject", "defective"))
        self.assertEqual(act("switch_std_lite", "Nintendo Switch no enciende"), ("reject", "defective"))
        self.assertEqual(act("psp_consoles", "Lote PSP rota + PSP 3004 con juegos")[0], "lot")

    def test_caja_vacia(self):
        self.assertEqual(act("switch_oled", "Caja vacía Nintendo Switch OLED"), ("reject", "empty_box"))
        self.assertEqual(act("switch_std_lite", "Caja Nintendo Switch"), ("reject", "empty_box"))
        # «con caja y manual» es un producto completo, no un embalaje
        self.assertNotEqual(act("apple_high_liquidity", 'iPad 10" con caja y manual. Sin arañazos.')[0], "reject")

    def test_anuncio_de_busqueda(self):
        self.assertEqual(act("switch_std_lite", "Busco Nintendo Switch Lite")[0], "reject")
        self.assertEqual(act("switch_std_lite", "Busco Nintendo Switch Lite")[1], "wanted_ad")

    def test_candidato_claro_y_variantes_de_formato(self):
        for title in ("Consola Nintendo Switch Lite turquesa", "CONSOLA NINTENDO SWITCH LITE", "Console Sony PSP E1004",
                      "PSP 3004 blanca"):
            radar = "psp_consoles" if "psp" in title.lower() else "switch_std_lite"
            self.assertEqual(act(radar, title)[0], "advance", title)

    def test_ambiguo_va_a_la_ia(self):
        self.assertEqual(act("switch_std_lite", "Nintendo Switch edición Zelda Tears of the Kingdom")[0], "ask_ai")
        self.assertEqual(act("switch_std_lite", "Vendo cosas de Nintendo")[0], "ask_ai")
        self.assertEqual(act("switch_std_lite", "")[0], "ask_ai")


class TestOtherRadars(unittest.TestCase):
    def test_juego_original_en_radar_de_juegos(self):
        for title in ("Pokemon Platino DS completo", "Pokémon Esmeralda GBA original"):
            self.assertNotEqual(act("pokemon_ds_gba", title)[0], "reject", title)
        self.assertEqual(act("pokemon_ds_gba", "Pokemon Esmeralda GBA repro")[1], "digital_or_pirate")
        self.assertEqual(act("pokemon_ds_gba", "Consola Nintendo DS Lite con Pokemon Perla")[0], "lot")

    def test_producto_que_es_un_accesorio_por_nombre(self):
        # el modelo del radar va antes del «para»: es el producto (volante), no un accesorio para él
        self.assertEqual(act("simracing_wheels", "Volante Logitech G29 para PS4 y PS5")[0], "ask_ai")
        self.assertEqual(act("simracing_wheels", "Soporte para volante G29"), ("reject", "accessory"))
        self.assertEqual(act("apple_high_liquidity", "Magic Keyboard para iPad Air/Pro"), ("reject", "accessory"))
        # «Funda iPad Air» no se rechaza sin IA: el token del radar va antes de cualquier «para» (decisión conservadora)
        self.assertEqual(act("apple_high_liquidity", "Funda iPad Air")[0], "ask_ai")
        self.assertNotEqual(act("personal_gpus", "Tarjeta Gráfica Asus GTX 1660 Super 6GB")[0], "reject")


class TestContract(unittest.TestCase):
    def test_determinista_con_version_y_evidencia_sin_puntuacion(self):
        a = lc.classify("Funda Nintendo Switch Lite", "", T["switch_std_lite"]).as_dict()
        b = lc.classify("Funda Nintendo Switch Lite", "", T["switch_std_lite"]).as_dict()
        self.assertEqual(a, b)
        self.assertEqual(a["v"], lc.RULES_VERSION)
        self.assertTrue(a["evidence"])
        self.assertIn(a["action"], lc.ACTIONS)
        self.assertFalse({"score", "probability", "confidence"} & set(a))

    def test_motivos_en_el_catalogo_comun(self):
        from text_rules import REJECT_REASONS
        for title in ("Funda Nintendo Switch Lite", "Mario Kart 8 Deluxe Nintendo Switch", "Caja vacía Switch OLED",
                      "Switch para piezas", "Busco Switch"):
            c = lc.classify(title, "", T["switch_std_lite"])
            self.assertIn(c.reason, REJECT_REASONS, title)

    def test_politica_apagada_por_defecto(self):
        pol = lc.policy(CFG)
        self.assertTrue(pol["shadow"])
        self.assertFalse(pol["enforce_reject"] or pol["bypass_prescreen"] or pol["flash_filter"])
        g = lc.scanner_gate("Funda Nintendo Switch Lite", "", T["switch_std_lite"], CFG)
        self.assertEqual(g["clf"]["action"], "reject")
        self.assertFalse(g["reject"] or g["bypass"] or g["flash_filter"])

    def test_politica_por_radar_y_reversible(self):
        cfg = dict(CFG, classifier={"enforce_reject": True, "radars": ["psp_consoles"]})
        self.assertFalse(lc.scanner_gate("Funda Nintendo Switch Lite", "", T["switch_std_lite"], cfg)["reject"])
        self.assertTrue(lc.scanner_gate("Funda para PSP", "", T["psp_consoles"], cfg)["reject"])
        off = dict(CFG, classifier={"shadow": False})
        self.assertIsNone(lc.scanner_gate("Funda PSP 3004", "", T["psp_consoles"], off))

    def test_un_error_del_clasificador_no_rompe_el_embudo(self):
        with mock.patch.object(lc, "classify", side_effect=RuntimeError("x")), mock.patch("builtins.print"):
            self.assertIsNone(lc.scanner_gate("t", "", T["psp_consoles"], CFG))

    def test_politica_flash(self):
        ok, why = lc.flash_verdict(lc.classify("Funda Nintendo Switch Lite", "", T["switch_std_lite"]))
        self.assertEqual((ok, why), (False, "accessory"))
        self.assertTrue(lc.flash_verdict(lc.classify("Consola Nintendo Switch Lite", "", T["switch_std_lite"]))[0])
        self.assertTrue(lc.flash_verdict(lc.classify("Consola Nintendo Switch + 3 juegos", "",
                                                     T["switch_std_lite"]))[0])  # lote con la consola: sale
        # posible lote con la consola (sin «consola» en el título): la IA decide, pero la flash no se suprime
        self.assertEqual(lc.flash_verdict(lc.classify("Pack Nintendo Switch + 3 juegos", "", T["switch_std_lite"])),
                         (True, "possible_lot"))
        self.assertEqual(lc.flash_verdict(lc.classify("Vendo cosas de Nintendo", "", T["switch_std_lite"])),
                         (False, "sin_producto_principal"))
        self.assertEqual(lc.flash_verdict(None), (True, "sin_clasificar"))


if __name__ == "__main__":
    unittest.main()
