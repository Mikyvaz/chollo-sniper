"""6C.5: muestra cruda de los resultados de CeX (campos de precio de los primeros resultados de unas consultas
maestras), apagada por defecto, sin peticiones nuevas y sin afectar nunca a la sincronización. Sin red."""
import _harness  # noqa: F401  (debe ir primero)

import io
import json
import os
import shutil
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

import core_engine as ce

PS5 = "PlayStation 5 Consola"
SWITCH = "Nintendo Switch Consola"


class Resp:
    status_code = 200

    def __init__(self, hits):
        self._hits = hits

    def json(self):
        return {"hits": self._hits}


def raw_hit(i, extra=None):
    h = {"boxId": f"B{i}", "boxName": f"Consola {i}", "categoryFriendlyName": "PS5 Consolas",
         "cashPriceCalculated": 80.0, "exchangePriceCalculated": 80.0, "sellPrice": 100.0,
         "cashBuyPrice": 45.0, "exchangePrice": 60.0, "inStockOnline": True,
         "objectID": "abc", "_highlightResult": {"boxName": {"value": "x"}}, "imageUrl": "https://x/y.png"}
    h.update(extra or {})
    return h


class TestSettings(unittest.TestCase):
    def test_apagada_por_defecto_y_solo_true_la_enciende(self):
        for cfg in (None, {}, {"cex_raw_sample": None}, {"cex_raw_sample": {}}, {"cex_raw_sample": {"enabled": False}},
                    {"cex_raw_sample": {"enabled": "true"}}, {"cex_raw_sample": {"enabled": 1}}, {"cex_raw_sample": []}):
            self.assertIsNone(ce.cex_raw_sample_settings(cfg), cfg)

    def test_valores_por_defecto_y_topes(self):
        s = ce.cex_raw_sample_settings({"cex_raw_sample": {"enabled": True}})
        self.assertEqual(s, {"queries": [PS5, SWITCH], "max_hits": 3})
        s = ce.cex_raw_sample_settings({"cex_raw_sample": {"enabled": True, "queries": ["a", " b "] + ["c"] * 9,
                                                           "max_hits": 99}})
        self.assertEqual(s["max_hits"], 5)
        self.assertEqual(len(s["queries"]), 5)
        self.assertEqual(s["queries"][1], "b")
        self.assertEqual(ce.cex_raw_sample_settings({"cex_raw_sample": {"enabled": True, "max_hits": 0}})["max_hits"], 1)
        self.assertEqual(ce.cex_raw_sample_settings({"cex_raw_sample": {"enabled": True, "max_hits": "x"}})["max_hits"], 3)
        self.assertEqual(ce.cex_raw_sample_settings({"cex_raw_sample": {"enabled": True, "queries": [1, 2]}})["queries"],
                         [PS5, SWITCH])


class TestFetch(unittest.TestCase):
    def fetch(self, hits, **kw):
        with mock.patch("core_engine.cex_client.post", return_value=Resp(hits)):
            return ce._fetch_cex_master_query(PS5, **kw)

    def test_la_muestra_no_cambia_las_filas_ni_la_firma_antigua(self):
        hits = [raw_hit(i) for i in range(6)]
        sin = self.fetch(hits)
        sink = {}
        con = self.fetch(hits, raw_sink=sink, raw_max=2)
        self.assertEqual(sin, con)
        self.assertEqual(len(sin[0]), 6)

    def test_guarda_solo_campos_de_precio_y_recorta(self):
        sink = {}
        self.fetch([raw_hit(i) for i in range(6)], raw_sink=sink, raw_max=2)
        s = sink[PS5]
        self.assertEqual(s["total"], 6)
        self.assertEqual(len(s["hits"]), 2)
        self.assertIn("cashBuyPrice", s["hits"][0])
        self.assertEqual(s["hits"][0]["cashPriceCalculated"], 80.0)
        self.assertIn("objectID", s["keys"])            # los nombres de todos los campos sí se listan...
        self.assertNotIn("objectID", s["hits"][0])      # ...pero sus valores no se guardan
        self.assertNotIn("imageUrl", s["hits"][0])
        self.assertNotIn("_highlightResult", s["hits"][0])

    def test_valores_largos_o_anidados_se_recortan(self):
        sink = {}
        self.fetch([raw_hit(0, {"boxName": "N" * 500, "cashPrices": {"a": "z" * 500}})], raw_sink=sink)
        h = sink[PS5]["hits"][0]
        self.assertLessEqual(len(h["boxName"]), 120)
        self.assertLessEqual(len(h["cashPrices"]), 200)

    def test_fallo_de_la_muestra_no_afecta_a_la_consulta(self):
        with mock.patch.object(ce, "_cex_raw_sample", side_effect=RuntimeError("x")):
            rows, err = self.fetch([raw_hit(0)], raw_sink={})
        self.assertEqual(err, "")
        self.assertEqual(len(rows), 1)

    def test_error_http_no_guarda_nada(self):
        sink = {}
        r = Resp([])
        r.status_code = 403
        with mock.patch("core_engine.cex_client.post", return_value=r):
            rows, err = ce._fetch_cex_master_query(PS5, sink, 3)
        self.assertIsNone(rows)
        self.assertEqual(sink, {})


class TestSync(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.conn = sqlite3.connect(os.path.join(self.dir, "c.db"), timeout=30)
        with mock.patch("core_engine.threading.Thread"), redirect_stdout(io.StringIO()):
            ce.init_db(self.conn)
        self.calls = []
        p = mock.patch("core_engine.cex_client.post", side_effect=self.fake_post)
        p.start()
        self.addCleanup(p.stop)

    def tearDown(self):
        self.conn.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    def fake_post(self, url, json=None, **_k):
        self.calls.append(json["query"])
        return Resp([raw_hit(i) for i in range(5)])

    def sync(self, cfg):
        with mock.patch.object(ce, "load_config", return_value=cfg), redirect_stdout(io.StringIO()):
            return ce.sync_cex_catalog_mirror(self.conn, force=True)

    def table(self):
        try:
            return self.conn.execute("SELECT query, total_hits, keys_json, hits_json FROM cex_raw_samples "
                                     "ORDER BY query").fetchall()
        except sqlite3.OperationalError:
            return None

    def test_apagada_no_crea_tabla_ni_cambia_nada(self):
        n = self.sync({})
        self.assertGreater(n, 0)
        self.assertIsNone(self.table())

    def test_encendida_guarda_una_fila_por_consulta_y_no_pide_mas(self):
        n_off = self.sync({})
        calls_off = list(self.calls)
        self.calls.clear()
        n_on = self.sync({"cex_raw_sample": {"enabled": True}})
        self.assertEqual(n_off, n_on)
        self.assertEqual(sorted(calls_off), sorted(self.calls))   # ninguna petición nueva
        rows = self.table()
        self.assertEqual([r[0] for r in rows], [SWITCH, PS5])
        self.assertEqual(len(json.loads(rows[0][3])), 3)
        self.assertEqual(rows[0][1], 5)

    def test_se_sustituye_en_cada_sincronizacion(self):
        self.sync({"cex_raw_sample": {"enabled": True}})
        self.sync({"cex_raw_sample": {"enabled": True, "queries": [PS5], "max_hits": 1}})
        rows = {r[0]: r for r in self.table()}
        self.assertEqual(len(json.loads(rows[PS5][3])), 1)
        self.assertEqual(len(rows), 2)                      # no se acumulan filas por sincronización

    def test_un_fallo_al_guardar_no_afecta_a_la_sincronizacion(self):
        with mock.patch.object(ce, "_save_cex_raw_samples", side_effect=sqlite3.OperationalError("boom")):
            n = self.sync({"cex_raw_sample": {"enabled": True}})
        self.assertGreater(n, 0)
        status = self.conn.execute("SELECT status FROM cex_sync_runs ORDER BY id DESC LIMIT 1").fetchone()[0]
        self.assertEqual(status, "ok")

    def test_con_lista_maestra_propia_no_toca_la_muestra(self):
        with mock.patch.object(ce, "load_config", return_value={"cex_raw_sample": {"enabled": True}}), \
                redirect_stdout(io.StringIO()):
            ce.sync_cex_catalog_mirror(self.conn, force=True, master_queries=[PS5])
        self.assertIsNone(self.table())


class TestRepoConfig(unittest.TestCase):
    def test_config_del_repo_define_la_muestra(self):
        # diagnóstico de PS5 completado (18/12): la muestra queda apagada en el repositorio, con su definición intacta
        cfg = ce.load_raw_config()
        self.assertIsNone(ce.cex_raw_sample_settings(cfg))
        on = dict(cfg, cex_raw_sample=dict(cfg["cex_raw_sample"], enabled=True))
        self.assertEqual(ce.cex_raw_sample_settings(on), {"queries": [PS5, SWITCH], "max_hits": 3})


if __name__ == "__main__":
    unittest.main()
