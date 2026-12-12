# -*- coding: utf-8 -*-
"""6B.2 · Product Intelligence: identidad canónica de productos (sin red, sin IA, sin BD).

Los nombres son reales y anonimizados: salen de las identificaciones de la visión y de los títulos de las alertas
guardadas (sin vendedor, URL ni precios)."""
import _harness  # noqa: F401

import unittest

import bundle_engine as be
import product_catalog as pc


def ident(name, platform=None):
    return pc.identify(name, "game", platform, also=be.EXTRAS_COMPATIBLE_PLATFORMS.get(platform or "", ()))


class TestPlataformas(unittest.TestCase):
    def test_fuente_unica(self):
        self.assertIs(be.PLATFORM_PATTERNS, pc.PLATFORM_PATTERNS)
        self.assertIs(be.platforms_in, pc.platforms_in)

    def test_canonica_desde_texto_libre_de_un_modelo(self):
        self.assertEqual(pc.canonical_platform("Nintendo 3DS"), "3ds")
        self.assertEqual(pc.canonical_platform("PlayStation Portable"), "psp")
        self.assertEqual(pc.canonical_platform("PS Vita"), "ps vita")
        self.assertEqual(pc.canonical_platform("Game Boy Micro"), "gba")      # la Micro solo lee GBA
        self.assertEqual(pc.canonical_platform("Nintendo Switch 2"), "switch 2")
        self.assertEqual(pc.canonical_platform("Wii U"), "wii u")            # no se confunde con nada buscado
        self.assertIsNone(pc.canonical_platform("Accesorios varios"))


class TestVariantes(unittest.TestCase):
    def test_familias_prioritarias(self):
        cases = [("switch", "Nintendo Switch OLED blanca", "OLED"), ("switch", "Switch Lite turquesa", "Lite"),
                 ("switch", "Switch HAC-001-01 caja roja", "V2"), ("switch", "Switch HAC-001", "V1"),
                 ("3ds", "New Nintendo 3DS XL", "New 3DS XL"), ("3ds", "New 2DS XL", "New 2DS XL"),
                 ("3ds", "Nintendo 3DS XL", "3DS XL"), ("3ds", "Nintendo 2DS", "2DS"),
                 ("ds", "Nintendo DSi XL", "DSi XL"), ("ds", "DSi", "DSi"), ("ds", "DS Lite rosa", "DS Lite"),
                 ("gba", "Game Boy Advance SP AGS-101", "SP"), ("gba", "Game Boy Micro", "Micro"),
                 ("game boy", "Game Boy Pocket", "Pocket"), ("psp", "PSP 3004 negra", "3000"),
                 ("psp", "PSP-2004", "2000"), ("psp", "PSP 1004", "1000"), ("psp", "PSP Go", "Go"),
                 ("psp", "PSP E1004 Street", "E1000"), ("ps vita", "PS Vita Slim PCH-2016", "2000"),
                 ("ps vita", "PS Vita PCH-1004 3G", "1000")]
        for plat, text, want in cases:
            self.assertEqual(pc.console_variant(plat, text), want, (plat, text))

    def test_variante_desconocida_se_conserva(self):
        self.assertIsNone(pc.console_variant("switch", "Nintendo Switch con caja"))
        self.assertIsNone(pc.console_variant("psp", "PSP negra"))
        # «slim» deja dos variantes plausibles: no se elige
        self.assertEqual(pc.variant_candidates("psp", "PSP slim negra"), ["2000", "3000"])
        self.assertEqual(len(pc.variant_candidates("psp", "PSP negra")), 5)

    def test_variante_de_la_ficha_cex(self):
        self.assertEqual(pc.cex_box_variant("psp", "PSP Slim & Lite 3000 Negra, Caja"), "3000")
        self.assertEqual(pc.cex_box_variant("psp", "PSP Basic Pack Negra, Sin Caja"), "1000")
        self.assertEqual(pc.cex_box_variant("ps vita", "PS Vita Slim Negro Wifi, Caja"), "2000")
        self.assertEqual(pc.cex_box_variant("ps vita", "PS Vita Negro 3G, Caja"), "1000")
        self.assertEqual(pc.cex_box_variant("3ds", "Nintendo 3DS XL (Sin Cargador), Roja, Caja"), "3DS XL")
        self.assertEqual(pc.cex_box_variant("switch", "Nintendo Switch, HAC-001-01 32GB + Joy-Con Gris, Caja"), "V2")
        self.assertIsNone(pc.cex_box_variant("switch", "Nintendo Switch, 32GB + Joy-Con Gris, Caja"))

    def test_psp_3004_ya_no_es_incompatible_con_slim_lite_3000(self):
        # 6A comparaba «3004» con los tokens de la ficha y la daba por incompatible (4 PSP sin valorar)
        it = be.BundleItem("console", "Sony PSP", platform="psp", variant="3004")
        self.assertEqual(be._console_variant_match(it, {"box_name": "PSP Slim & Lite 3000 Negra, Sin Caja"}), "exact")
        self.assertEqual(be._console_variant_match(it, {"box_name": "PSP Slim & Lite 2000 Negra, Sin Caja"}),
                         "mismatch")
        n3ds = be.BundleItem("console", "Nintendo 3DS", platform="3ds", variant="New 3DS XL")
        self.assertEqual(be._console_variant_match(n3ds, {"box_name": "Nintendo 3DS XL (Sin Cargador), Roja, "
                                                                       "Sin Caja"}), "mismatch")


class TestJuegos(unittest.TestCase):
    def test_alias_multilingues_y_cex(self):
        for name, plat, want in [("pokemon esmeralda gba", None, "pkmn-emerald-gba"),
                                 ("Pokemon Emerald, Sin Caja", "gba", "pkmn-emerald-gba"),
                                 ("Pokémon Émeraude", "gba", "pkmn-emerald-gba"),
                                 ("Pokémon Smeraldo", "gba", "pkmn-emerald-gba"),
                                 ("pokemon perle", "ds", "pkmn-pearl-ds"),
                                 ("Pokémon Edición Platino", "ds", "pkmn-platinum-ds"),
                                 ("pokemon omega ruby 3ds", None, "pkmn-oras-or-3ds"),
                                 ("pokemon rubí omega 3ds", None, "pkmn-oras-or-3ds"),
                                 ("Pokémon Sun", "3ds", "pkmn-sun-3ds"),
                                 ("animal crossing new leaf 3ds", None, "acnl-3ds"),
                                 ("Animal Crossing: New Leaf - Welcome amiibo", "3ds", "acnl-amiibo-3ds"),
                                 ("luigi's mansion 2 3ds", None, "lm2-3ds"),
                                 ("gta liberty city stories psp", None, "gtalcs-psp"),
                                 ("ratchet & clank el tamaño importa psp", None, "rcsm-psp"),
                                 ("super mario party switch 2", None, "smpj-sw2"),
                                 ("Leyendas Pokemon: Z-A", "switch", "pkmn-za-sw")]:
            self.assertEqual(ident(name, plat)["canonical_id"], want, name)

    def test_franquicia_no_es_juego(self):
        for name, plat in [("Mario Kart", "switch"), ("mario party", "switch"), ("pokemon", "switch"),
                           ("Zelda", "3ds"), ("super smash bros", "switch"), ("mario", "3ds")]:
            r = ident(name, plat)
            self.assertIsNone(r["canonical_id"], name)
            self.assertTrue(r["franchise_only"], name)

    def test_numeros_y_ediciones_distinguen_juegos(self):
        self.assertEqual(ident("pokemon negra 2", "ds")["canonical_id"], "pkmn-black2-ds")
        self.assertEqual(ident("pokemon negra", "ds")["canonical_id"], "pkmn-black-ds")
        self.assertEqual(ident("mario kart 7", "3ds")["canonical_id"], "mk7-3ds")
        self.assertIsNone(ident("mario kart 8", "3ds")["canonical_id"])        # no existe en 3DS
        self.assertEqual(ident("super mario party", "switch")["canonical_id"], "smp-sw")
        self.assertNotEqual(ident("super mario party switch 2")["canonical_id"], "smp-sw")

    def test_plataforma_original_frente_a_remake(self):
        self.assertEqual(ident("pokemon rojo", "game boy")["canonical_id"], "pkmn-red-gb")
        self.assertEqual(ident("pokemon rojo fuego", "gba")["canonical_id"], "pkmn-firered-gba")
        self.assertEqual(ident("pokemon oro", "game boy color")["canonical_id"], "pkmn-gold-gbc")
        self.assertIsNone(ident("pokemon oro", "ds")["canonical_id"])          # ¿HeartGold? no consta
        self.assertEqual(ident("pokemon heartgold", "ds")["canonical_id"], "pkmn-heartgold-ds")

    def test_sin_plataforma_no_se_identifica(self):
        self.assertIsNone(ident("Pokemon X")["canonical_id"])
        self.assertIsNone(ident("tetris")["canonical_id"])

    def test_pokemon_y_no_es_la_conjuncion(self):
        self.assertEqual(ident("Pokemon Y", "3ds")["canonical_id"], "pkmn-y-3ds")
        self.assertIsNone(ident("pokemon y zelda", "3ds")["canonical_id"])

    def test_senales(self):
        self.assertTrue(ident("caja vacia pokemon x", "3ds")["empty_box"])
        self.assertTrue(ident("pokemon rojo repro", "game boy")["reproduction"])
        self.assertTrue(ident("cartucho multijuegos game boy")["multicart"])
        self.assertTrue(ident("510 en 1 game boy")["multicart"])
        self.assertTrue(ident("codigo descarga mario kart 8", "switch")["digital"])
        self.assertTrue(ident("juego ps vita")["generic"])
        self.assertEqual(ident("Monster Hunter edicion coleccionista", "3ds")["edition"], "coleccionista")

    def test_titulos_en_texto(self):
        ids = [g for g, _s, _e in pc.find_titles("Lote: Pokemon Platino, pokemon perla y mario kart ds")]
        self.assertEqual(sorted(ids), ["mkds-ds", "pkmn-pearl-ds", "pkmn-platinum-ds"])
        self.assertEqual([g for g, *_ in pc.find_titles("pokemon negra 2")], ["pkmn-black2-ds"])

    def test_sin_ids_repetidos_y_plataformas_validas(self):
        valid = {p for p, _ in pc.PLATFORM_PATTERNS}
        for g in pc.GAMES:
            self.assertIn(g.platform, valid, g.id)
            self.assertTrue(g.res, g.id)


class TestFichasCex(unittest.TestCase):
    def test_match_por_identidad_no_por_palabras(self):
        self.assertTrue(pc.match_cex_box("pkmn-emerald-gba", "Pokemon Emerald, Sin Caja", "gba"))
        self.assertTrue(pc.match_cex_box("pkmn-platinum-ds", "Pokémon Edición Platino", "ds"))
        self.assertFalse(pc.match_cex_box("pkmn-platinum-ds", "Pokémon Edición Platino", "3ds"))
        # regresión del replay 6B.7: CeX añade «Sega» al título europeo
        self.assertTrue(pc.match_cex_box("sasrt-vita", "Sonic & Sega All-Stars Racing Transformed", "ps vita"))
        self.assertFalse(pc.match_cex_box("pkmn-black-ds", "Pokémon Edición Negra 2", "ds"))
        self.assertTrue(pc.match_cex_box("pkmn-heartgold-ds", "Pokémon Edición Oro HeartGold (sin Pokéwalker)", "ds"))

    def test_grado_de_la_ficha(self):
        g = pc.cex_box_grade("Pokémon: Edición Cristal, + Manual, Caja")
        self.assertEqual((g["box"], g["manual"]), (True, True))
        g = pc.cex_box_grade("Pokémon Edición Plata SoulSilver + Pokéwalker, con Caja Exterior")
        self.assertIn("pokewalker", g["extras"])
        self.assertFalse(pc.box_compatible({}, g))                      # sin Pokéwalker no es esa ficha
        self.assertTrue(pc.box_compatible({"extras": ["pokewalker"]}, g))
        self.assertFalse(pc.box_compatible({"box": False}, pc.cex_box_grade("Pokémon Cristal, + Manual, Caja")))
        self.assertTrue(pc.box_compatible({}, pc.cex_box_grade("Pokémon: Edición Cristal, Sin Caja")))


class TestAccesoriosYEstado(unittest.TestCase):
    def test_accesorios(self):
        a = pc.accessory_info("Mando Pro Controller original Nintendo")
        self.assertEqual((a["canonical"], a["official"], a["value"]), ("Pro Controller", True, True))
        a = pc.accessory_info("mando compatible switch tipo pro controller")
        self.assertEqual((a["official"], a["value"], a["third_party"]), (False, False, True))
        self.assertEqual(pc.accessory_info("Pokéwalker")["canonical"], "Pokéwalker")
        self.assertFalse(pc.accessory_info("funda de transporte")["value"])

    def test_estado_desconocido_no_es_averia(self):
        self.assertEqual(pc.condition_state("Consola en buen estado"), pc.CONDITION_UNKNOWN)
        self.assertEqual(pc.condition_state("No enciende, para piezas"), pc.DEFECT_CLAIMED)
        self.assertEqual(pc.condition_state("Funciona perfectamente"), pc.WORKING_CLAIMED)
        self.assertEqual(pc.condition_state("No enciende", buyer_checked="broken"), pc.BROKEN_CONFIRMED)


class TestInventarioDeTexto(unittest.TestCase):
    T3DS = {"id": "new_3ds_family", "platforms": ["wallapop"]}

    def test_titulos_concretos_y_franquicia_cubierta(self):
        inv = be.inventory_from_text("X:1", "Lote 3DS con Pokemon X y Pokemon Y",
                                     "Incluye Mario Kart 7, Pokemon. No incluye el Zelda.", self.T3DS)
        games = {i.product: i for i in inv.items if i.category == "game"}
        self.assertIn("Pokémon X", games)
        self.assertIn("Pokémon Y", games)
        self.assertIn("Mario Kart 7", games)
        self.assertNotIn("Pokemon", games)                    # la mención suelta no es un tercer juego
        self.assertEqual(games["Zelda"].inclusion, be.EXCLUDED)
        self.assertIn("solo_franquicia:zelda", games["Zelda"].uncertainty)
        self.assertEqual(games["Pokémon X"].attributes["canonical_id"], "pkmn-x-3ds")
        self.assertEqual(games["Pokémon X"].provenance["identification"], [be.SELLER_CLAIM])

    def test_franquicia_sin_ficha(self):
        inv = be.inventory_from_text("X:2", "Switch con Mario Kart", "", {"id": "switch_std_lite"})
        mk = next(i for i in inv.items if i.category == "game")
        self.assertIn("titulo_exacto_pendiente", mk.uncertainty)
        be.normalize_inventory(inv)
        self.assertEqual(be.cex_quotes_from_db(object(), mk), [])  # ni siquiera consulta: franquicia sola


if __name__ == "__main__":
    unittest.main()
