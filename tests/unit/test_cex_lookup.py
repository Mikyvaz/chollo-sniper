"""T1.3: CeX con caché por consulta (hits crudos), espejo con frescura y caché negativa."""
import os
import sqlite3
import tempfile
import unittest
from unittest import mock

import _harness  # noqa: F401  (debe ir primero)
import core_engine as ce

TARGET = {t["id"]: t for t in ce.load_config()["targets"]}["ps5_consoles_gta6"]
Q = "PlayStation 5 Slim"
DIGITAL = "Playstation 5 Slim Digital, 825GB, Blanca, Sin Caja"
LECTOR = "Playstation 5 Slim, 1TB, Blanca, Sin Caja"


def _resp(hits, status=200):
    r = mock.Mock()
    r.status_code = status
    r.json.return_value = {"hits": hits}
    return r


class TestCexLookup(unittest.TestCase):
    def setUp(self):
        fd, self.path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        self.conn = sqlite3.connect(self.path)
        with mock.patch("core_engine.threading.Thread"):
            ce.init_db(self.conn)
        self.conn.execute("DELETE FROM cex_catalog_mirror")
        self.conn.commit()

    def tearDown(self):
        self.conn.close()
        os.unlink(self.path)

    def _mirror(self, box_id, name, cash, sell, age="0 hours"):
        self.conn.execute(
            "INSERT OR REPLACE INTO cex_catalog_mirror (box_id, box_name, category_name, cash_price, voucher_price, sell_price, last_synced)"
            " VALUES (?, ?, 'PS5 Consolas', ?, ?, ?, datetime('now', ?))",
            (box_id, name, cash, cash + 20, sell, f"-{age}"),
        )
        self.conn.commit()

    def _hit(self, box_id, name, cash, sell):
        return {"boxId": box_id, "boxName": name, "categoryFriendlyName": "PS5 Consolas",
                "cashPriceCalculated": cash, "exchangePriceCalculated": cash + 20, "sellPrice": sell}

    def _fetch(self, desc):
        return ce.fetch_cex_live(self.conn, Q, reference_price=280, target=TARGET,
                                 title_context="PS5 Slim", desc_context=desc)

    def test_el_contexto_decide_la_ficha_en_cada_llamada(self):
        self._mirror("A1", DIGITAL, 372, 429)
        self._mirror("B1", LECTOR, 437, 489)
        with mock.patch("core_engine.cex_client.post", side_effect=AssertionError("sin red")):
            a = self._fetch("Versión digital sin lector, como nueva")
            b = self._fetch("Con lector de discos, 1TB, como nueva")
        self.assertIn("Digital", a["box_name"])
        self.assertEqual(b["box_name"], LECTOR)
        self.assertEqual(b["cash"], 437)
        n = self.conn.execute("SELECT COUNT(*) FROM cex_cache").fetchone()[0]
        self.assertEqual(n, 0, "ya no se escribe cex_cache")

    def test_alias_acepta_radar_id(self):
        self._mirror("B1", LECTOR, 437, 489)
        res = ce.get_cex_Cached_or_live(self.conn, Q, radar_id="ps5_consoles_gta6", desc_context="con lector 1TB")
        self.assertEqual((res or {}).get("box_name"), LECTOR)

    def test_espejo_de_3_dias_se_ignora_y_se_recurre_a_algolia(self):
        self._mirror("B1", LECTOR, 437, 489, age="3 days")
        hit = self._hit("B1", LECTOR, 440, 495)
        with mock.patch("core_engine.cex_client.post", return_value=_resp([hit])) as post:
            res = self._fetch("Con lector de discos, 1TB")
        self.assertEqual(post.call_count, 1)
        self.assertEqual(res["cash"], 440)

    def test_cache_negativa_no_repite_algolia(self):
        with mock.patch("core_engine.cex_client.post", return_value=_resp([])) as post:
            self.assertIsNone(self._fetch("lector"))
            self.assertIsNone(self._fetch("lector"))
        self.assertEqual(post.call_count, 1)
        row = self.conn.execute("SELECT hits_json FROM cex_query_hits").fetchone()
        self.assertEqual(row[0], "[]")

    def test_cache_negativa_caduca_a_las_6_horas_y_positiva_a_las_24(self):
        with mock.patch("core_engine.cex_client.post", return_value=_resp([])) as post:
            self._fetch("lector")
            self.conn.execute("UPDATE cex_query_hits SET fetched_at = datetime('now','-7 hours')")
            self.conn.commit()
            self._fetch("lector")
        self.assertEqual(post.call_count, 2)
        hit = self._hit("B1", LECTOR, 440, 495)
        self.conn.execute("DELETE FROM cex_query_hits")
        self.conn.commit()
        with mock.patch("core_engine.cex_client.post", return_value=_resp([hit])) as post:
            self._fetch("lector")
            self.conn.execute("UPDATE cex_query_hits SET fetched_at = datetime('now','-10 hours')")
            self.conn.commit()
            self._fetch("lector")
            self.assertEqual(post.call_count, 1)
            self.conn.execute("UPDATE cex_query_hits SET fetched_at = datetime('now','-25 hours')")
            self.conn.commit()
            self._fetch("lector")
        self.assertEqual(post.call_count, 2)

    def test_hits_cacheados_se_reevaluan_con_otro_contexto(self):
        hits = [self._hit("A1", DIGITAL, 372, 429), self._hit("B1", LECTOR, 437, 489)]
        with mock.patch("core_engine.cex_client.post", return_value=_resp(hits)) as post:
            a = self._fetch("Versión digital sin lector")
            b = self._fetch("Con lector de discos, 1TB")
        self.assertEqual(post.call_count, 1)
        self.assertIn("Digital", a["box_name"])
        self.assertEqual(b["box_name"], LECTOR)

    def test_error_de_red_no_se_cachea(self):
        with mock.patch("core_engine.cex_client.post", return_value=_resp([], status=500)):
            self.assertIsNone(self._fetch("lector"))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM cex_query_hits").fetchone()[0], 0)

    def test_mantenimiento_y_purga_del_espejo(self):
        self.conn.execute("INSERT INTO cex_query_hits (query, hits_json, fetched_at) VALUES ('viejo','[]',datetime('now','-3 days'))")
        self.conn.execute("INSERT INTO cex_query_hits (query, hits_json) VALUES ('nuevo','[]')")
        self.conn.commit()
        ce.run_db_maintenance(self.conn)
        qs = [r[0] for r in self.conn.execute("SELECT query FROM cex_query_hits")]
        self.assertEqual(qs, ["nuevo"])
        self._mirror("OLD", "Viejo 8 dias", 10, 20, age="8 days")
        self._mirror("NEW", "Nuevo", 10, 20)
        with mock.patch("core_engine.cex_client.post", return_value=_resp([])):
            ce.sync_cex_catalog_mirror(self.conn, force=True, master_queries=["x"])
        ids = [r[0] for r in self.conn.execute("SELECT box_id FROM cex_catalog_mirror")]
        self.assertEqual(ids, ["NEW"])

    def test_ps5_digital_en_contexto_sin_frase_sin_lector(self):
        self._mirror("A1", DIGITAL, 372, 429)
        self._mirror("B1", LECTOR, 437, 489)
        with mock.patch("core_engine.cex_client.post", side_effect=AssertionError("sin red")):
            dig = ce.fetch_cex_live(
                self.conn, Q, reference_price=280, target=TARGET,
                title_context="PlayStation 5 Slim digital", desc_context="Edicion digital como nueva",
            )
            disc_with_code = ce.fetch_cex_live(
                self.conn, Q, reference_price=300, target=TARGET,
                title_context="PlayStation 5 Slim con lector", desc_context="Incluye FIFA codigo digital",
            )
        self.assertEqual(dig["box_name"], DIGITAL)
        self.assertEqual(dig["cash"], 372)
        self.assertEqual(disc_with_code["box_name"], LECTOR)
        self.assertEqual(disc_with_code["cash"], 437)



class TestCameraGenerations(unittest.TestCase):
    """A12-06 (S1.4): una consulta RX100 M4 no puede quedarse con la ficha de CeX de la M5."""

    CAM = {t["id"]: t for t in ce.load_config()["targets"]}["digicams_premium"]
    # Nombres reales del espejo de CeX (18/11): la generación va pegada al modelo
    M4 = "Sony DSC-RX100M4 20M WiFi NFC, B"
    M5 = "Sony DSC-RX100M5 20M 4K WiFi NFC, B"

    def setUp(self):
        fd, self.path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        self.conn = sqlite3.connect(self.path)
        with mock.patch("core_engine.threading.Thread"):
            ce.init_db(self.conn)
        self.conn.execute("DELETE FROM cex_catalog_mirror")
        self.conn.commit()

    def tearDown(self):
        self.conn.close()
        os.unlink(self.path)

    def mirror(self, box_id, name, cash, sell):
        self.conn.execute(
            "INSERT OR REPLACE INTO cex_catalog_mirror (box_id, box_name, category_name, cash_price, voucher_price,"
            " sell_price, last_synced) VALUES (?, ?, 'Camaras Digitales Compactas', ?, ?, ?, datetime('now'))",
            (box_id, name, cash, cash + 20, sell))
        self.conn.commit()

    def hit(self, box_id, name, cash, sell):
        return {"boxId": box_id, "boxName": name, "categoryFriendlyName": "Camaras Digitales Compactas",
                "cashPriceCalculated": cash, "exchangePriceCalculated": cash + 20, "sellPrice": sell}

    def fetch(self, query="Sony RX100 M4", algolia=()):
        with mock.patch("core_engine.cex_client.post", return_value=_resp(list(algolia))):
            return ce.fetch_cex_live(self.conn, query, reference_price=300, target=self.CAM,
                                     title_context=query + " como nueva", desc_context="")

    def test_the_right_box_is_accepted(self):
        # Control: si el resto de tests rechazan, es por la generación y no por otro filtro
        self.mirror("M4", self.M4, 176, 300)
        self.assertEqual(self.fetch()["box_name"], self.M4)

    def test_m4_query_never_returns_the_m5_box(self):
        self.mirror("M5", self.M5, 360, 480)
        self.assertIsNone(self.fetch())

    def test_algolia_fallback_also_rejects_other_generations(self):
        self.mirror("M5", self.M5, 360, 480)
        self.assertIsNone(self.fetch(algolia=[self.hit("M5", self.M5, 360, 480)]))
        self.conn.execute("DELETE FROM cex_query_hits")  # los hits de Algolia se cachean por consulta 24 h
        self.conn.commit()
        res = self.fetch(algolia=[self.hit("M5", self.M5, 360, 480), self.hit("M4", self.M4, 260, 360)])
        self.assertEqual(res["box_name"], self.M4)

    def test_with_both_boxes_the_m4_is_chosen(self):
        self.mirror("M5", self.M5, 360, 480)
        self.mirror("M4", self.M4, 260, 360)
        self.assertEqual(self.fetch()["box_name"], self.M4)
        self.assertEqual(self.fetch("Sony RX100 Mark IV")["box_name"], self.M4)

    def test_mark_in_the_query_does_not_hide_the_box_named_without_it(self):
        self.mirror("G1", "Canon PowerShot G7X 20M, B", 123, 250)
        self.mirror("G2", "Canon PowerShot G7X II 20M, B", 242, 550)
        self.mirror("G3", "Canon Powershot G7X MARK III 20.1MP, B", 206, 450)
        self.assertEqual(self.fetch("Canon G7X Mark II")["box_name"], "Canon PowerShot G7X II 20M, B")
        self.assertEqual(self.fetch("Canon G7X Mark III")["box_name"], "Canon Powershot G7X MARK III 20.1MP, B")
        self.assertEqual(self.fetch("Canon G7X")["box_name"], "Canon PowerShot G7X 20M, B")

    def test_generation_forms_are_equivalent(self):
        g = ce._camera_generation
        for text, gen in (("sony rx100 m4", 4), ("sony dsc rx100m4 20m wifi nfc, b", 4), ("sony dsc rx100 iv", 4),
                          ("rx100 mark iv", 4), ("rx100 mk4", 4), ("rx100 m5a", 5), ("sony rx100 va", 5),
                          ("sony dsc rx100m5 20m 4k wifi nfc", 5), ("canon powershot g7x ii 20m", 2),
                          ("canon powershot g7x mark iii 20.1mp", 3), ("x t30 ii", 2), ("sony dsc rx100 20m", None),
                          ("sony rx100 20m 2 baterias", None), ("olympus om d e m10 mark iv", 4),
                          ("lumix g80 micro 4 3", None)):
            self.assertEqual(g(text), gen, text)

    def test_base_model_query_does_not_take_a_later_generation(self):
        self.mirror("M5", self.M5, 360, 480)
        self.assertIsNone(self.fetch("Sony RX100"))

    def test_non_camera_radars_keep_their_rules(self):
        apple = {t["id"]: t for t in ce.load_config()["targets"]}["apple_high_liquidity"]
        self.assertTrue(ce._box_matches_query_and_radar("Apple Mac mini M2 8GB 256GB", "Apple Mac", "Mac mini M2",
                                                        target=apple, context_text="Mac mini M2 8GB"))


if __name__ == "__main__":
    unittest.main()
