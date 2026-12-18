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


# 5A · MUESTRAS DE AJUSTE (no de validación): los cuatro falsos rechazos sintéticos de la revisión externa y los
# controles escritos para la regla. Se usaron para modificar las reglas (clf-2026.12.11.4), así que no miden su
# acierto: la validación es la muestra humana de 4B (generada con .3 y nunca usada para ajustar) y los periodos
# limpios futuros.
AJUSTE_5A_DERIVAR = (
    ("psp_consoles", "Funda PSP", "Incluye consola PSP 3000 y 5 juegos."),
    ("switch_std_lite", "Funda Nintendo Switch", "Incluye consola Nintendo Switch Lite y 5 juegos."),
    ("switch_std_lite", "Nintendo Switch con caja vacía de Mario", "Consola incluida."),
    ("psp_consoles", "PSP con 5 juegos y caja vacía", "Consola incluida."),
)
AJUSTE_5A_RECHAZAR = (
    ("psp_consoles", "Funda PSP", "", "accessory"),
    ("psp_consoles", "Funda PSP", "Funda para PSP 3000, no incluye consola.", "accessory"),
    ("psp_consoles", "Funda PSP", "Funda para consola PSP 3000 en buen estado.", "accessory"),
    ("switch_std_lite", "Funda Nintendo Switch", "Sin consola, solo la funda.", "accessory"),
    ("switch_std_lite", "Funda Nintendo Switch", "Incluye 2 juegos de Switch.", "accessory"),
    ("switch_std_lite", "Funda Nintendo Switch", "Compatible con la consola Nintendo Switch Lite.", "accessory"),
    ("switch_std_lite", "Caja vacía Nintendo Switch", "Solo la caja, consola no incluida.", "empty_box"),
    ("switch_std_lite", "Nintendo Switch caja vacía", "", "empty_box"),
    ("psp_consoles", "Caja vacía PSP 3000", "Consola no incluida.", "empty_box"),
    ("switch_std_lite", "Mario Kart 8 Deluxe Nintendo Switch", "Juego en perfecto estado, incluye caja.", "loose_game"),
)


class TestRevision5A(unittest.TestCase):
    def test_inclusion_explicita_del_producto_deriva_a_la_ia(self):
        for radar, title, desc in AJUSTE_5A_DERIVAR:
            c = lc.classify(title, desc, T[radar])
            self.assertEqual(c.action, "ask_ai", (title, desc))
            self.assertEqual(c.kind, "lot", (title, desc))
            self.assertTrue(c.evidence, (title, desc))

    def test_accesorios_y_cajas_inequivocos_siguen_rechazandose(self):
        for radar, title, desc, reason in AJUSTE_5A_RECHAZAR:
            self.assertEqual(act(radar, title, desc), ("reject", reason), (title, desc))

    def test_lo_que_la_descripcion_no_desmiente_sigue_rechazado(self):
        # roto, pirata y búsqueda no se derivan aunque la descripción diga «consola incluida»
        self.assertEqual(act("psp_consoles", "PSP 3004 para piezas", "Consola incluida."), ("reject", "defective"))
        self.assertEqual(act("switch_std_lite", "Busco Nintendo Switch Lite", "Con la consola incluida."),
                         ("reject", "wanted_ad"))

    def test_solo_titulo_sin_cambios(self):
        # sin descripción, la regla nueva del título solo afecta a «producto + conector + caja vacía»
        self.assertEqual(act("switch_oled", "Caja vacía Nintendo Switch OLED"), ("reject", "empty_box"))
        self.assertEqual(act("switch_std_lite", "Nintendo Switch con caja vacía")[0], "ask_ai")
        self.assertEqual(act("switch_std_lite", "Funda Nintendo Switch Lite"), ("reject", "accessory"))

    def test_politica_sigue_apagada(self):
        pol = lc.policy(CFG)
        self.assertFalse(pol["bypass_prescreen"] or pol["flash_filter"])
        g = lc.scanner_gate("Funda PSP", "Incluye consola PSP 3000 y 5 juegos.", T["psp_consoles"], CFG)
        self.assertEqual(g["clf"]["action"], "ask_ai")
        self.assertFalse(g["reject"] or g["bypass"])


class TestRevision5B1(unittest.TestCase):
    def test_leggere_descrizione_no_rechaza_por_si_sola(self):
        for radar, title in (("psp_consoles", "PSP 3004 leggere descrizione"),
                             ("switch_std_lite", "Nintendo Switch leggere bene la descrizione"),
                             ("psp_consoles", "PSP 3004 leggere info"),
                             ("switch_std_lite", "Nintendo Switch lire l'annonce")):
            self.assertEqual(act(radar, title), ("ask_ai", "description_signal"), title)
        # una descripción que lo pide tampoco rechaza: solo impide saltarse la Puerta 1
        self.assertEqual(act("psp_consoles", "PSP 3004", "Leggere descrizione."), ("ask_ai", "description_signal"))
        # la frase no cuenta como palabras de otro producto
        self.assertNotEqual(act("switch_std_lite", "Bellissima Nintendo Switch leggere descrizione")[0], "reject")

    def test_averia_o_accesorio_explicitos_siguen_rechazandose(self):
        self.assertEqual(act("psp_consoles", "PSP rotta leggere descrizione"), ("reject", "defective"))
        self.assertEqual(act("switch_std_lite", "Cover Nintendo Switch leggere descrizione"), ("reject", "accessory"))

    def test_motivos_precisos_de_manuales_bolsas_y_categorias_ajenas(self):
        self.assertEqual(act("psp_consoles", "Libretto istruzioni psp fat"), ("reject", "accessory"))
        self.assertEqual(act("switch_std_lite", "Originele Nintendo DS Pokémon Diamant & Perle Opbergtas (2007) • "
                                                "Switch N Carry + Doekje"), ("reject", "accessory"))
        self.assertEqual(act("psp_consoles", "Llanta Mavic M 231 Profil PSP"), ("reject", "not_main_product"))
        # el manual como extra de una consola no la convierte en accesorio
        self.assertNotEqual(act("psp_consoles", "PSP 3004 completa di libretto")[0], "reject")

    def test_inclusion_en_la_descripcion_sigue_derivando(self):
        c = lc.classify("Llanta Mavic M 231 Profil PSP", "Incluye consola PSP 3000.", T["psp_consoles"])
        self.assertEqual(c.action, "ask_ai")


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
        # prueba controlada de 1 semana (desde 18/12): enforce_reject solo en dos radares; el resto, apagado
        pol = lc.policy(CFG)
        self.assertTrue(pol["shadow"])
        self.assertTrue(pol["enforce_reject"])
        self.assertEqual(pol["radars"], ["switch_std_lite", "psp_consoles"])
        self.assertFalse(pol["bypass_prescreen"] or pol["flash_filter"])
        g = lc.scanner_gate("Funda Nintendo Switch Lite", "", T["switch_std_lite"], CFG)
        self.assertEqual(g["clf"]["action"], "reject")
        self.assertTrue(g["reject"])
        self.assertFalse(g["bypass"] or g["flash_filter"])
        # fuera de los dos radares el clasificador solo registra
        g = lc.scanner_gate("Caja vacía Nintendo Switch OLED", "", T["switch_oled"], CFG)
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
