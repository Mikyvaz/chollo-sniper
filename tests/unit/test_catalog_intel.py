# -*- coding: utf-8 -*-
"""6B.3, 6C.2 y 6C.3 · Catálogo CeX: cuarentena, origen de los precios, cola y ampliación selectiva (sin red).
Las fichas y evaluaciones de este archivo son FIXTURES SINTÉTICAS."""
import _harness  # noqa: F401

import io
import json
import os
import shutil
import sqlite3
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from unittest import mock

import bundle_engine as be
import catalog_intel as ci
import core_engine as ce

ACTIVE = {"new_3ds_family", "switch_oled", "psp_consoles"}
ON = {"cex_catalog_expansion": {"enabled": True}}


def row(cat, name, cash, voucher, sell, box="B1"):
    return {"box_id": box, "box_name": name, "category_name": cat, "cash_price": cash, "voucher_price": voucher,
            "sell_price": sell}


def ev(lot, radar, items):
    """Evaluación mínima con la forma de `bundle_engine.evaluate` (inventario + valoraciones)."""
    inv, vals = [], []
    for i, (it, val) in enumerate(items):
        d = {"uid": f"u{i}", "category": "game", "platform": "3ds", "quantity": 1, "counts_as": "standalone",
             "identification": "probable", "uncertainty": [], "attributes": {}, "digital": False}
        d.update(it)
        inv.append(d)
        vals.append(dict({"uid": f"u{i}", "status": "unknown", "rejected": []}, **val))
    return {"listing": {"platform": "WALLAPOP", "item_id": lot, "radar_id": radar},
            "inventory": {"items": inv}, "valuations": vals}


class TestPrecios(unittest.TestCase):
    def test_cuarentena_sin_borrar(self):
        ps5 = row("PS5 Consolas", "PlayStation 5 Slim, B", 320.0, 320.0, 400.0)
        self.assertEqual(ci.classify_row(ps5)["status"], "quarantine")
        self.assertIn("efectivo_igual_o_mayor_que_vale", ci.classify_row(ps5)["issues"])
        ok = row("3DS Consolas", "New Nintendo 3DS XL Negra, B", 70.0, 99.0, 160.0)
        self.assertEqual(ci.classify_row(ok)["status"], "ok")
        self.assertEqual(ci.classify_row(row("PSP Consolas", "PSP 1004", 0, 0, 60))["status"], "not_buying")
        self.assertEqual(ci.price_issue(50, 51, 100), "vale_casi_igual_al_efectivo")
        self.assertEqual(ci.price_issue(50, 70, 40), "efectivo_mayor_que_venta")
        gpu = ci.classify_row(row("Tarjetas Graficas - PCi-E", "RTX", 200, 220, 300))
        self.assertEqual((gpu["status"], gpu["gaming"]), ("ok", False))

    def test_consola_con_nombre_de_otra_plataforma(self):
        c = ci.classify_row(row("Switch Consolas", "PSP 3004 Negra", 30, 42, 70))
        self.assertIn("plataforma_del_nombre_distinta", c["issues"])
        # un accesorio puede servir a varias plataformas
        self.assertEqual(ci.classify_row(row("PS4 Accesorios", "Mando PS5 compatible PS4", 20, 28, 45))["status"], "ok")

    def test_motor_rechaza_la_ficha_en_cuarentena(self):
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE TABLE cex_catalog_mirror (box_id TEXT PRIMARY KEY, box_name TEXT, category_name TEXT, "
                     "cash_price REAL, voucher_price REAL, sell_price REAL, last_synced DATETIME)")
        conn.execute("CREATE TABLE cex_query_hits (query TEXT PRIMARY KEY, hits_json TEXT, fetched_at TIMESTAMP)")
        conn.execute("INSERT INTO cex_catalog_mirror VALUES ('P1','Pokemon X','3DS Juegos',30,30,40,"
                     "datetime('now'))")
        item = be.BundleItem("game", "Pokémon X", platform="3ds", attributes={"canonical_id": "pkmn-x-3ds"})
        qs = be.cex_quotes_from_db(conn, item)
        self.assertEqual(len(qs), 1)
        self.assertTrue(qs[0].note.startswith("anomala"))
        v = be.value_item(item, qs)
        self.assertIsNone(v.cex)
        self.assertEqual(v.rejected[0]["reason"], "cotizacion_anomala")

    def test_auditoria(self):
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE TABLE cex_catalog_mirror (box_id TEXT PRIMARY KEY, box_name TEXT, category_name TEXT, "
                     "cash_price REAL, voucher_price REAL, sell_price REAL, last_synced DATETIME)")
        for i in range(6):
            conn.execute("INSERT INTO cex_catalog_mirror VALUES (?,?,?,?,?,?,datetime('now'))",
                         (f"P{i}", f"PS5 modelo {i}", "PS5 Consolas", 80.0 * (i + 1), 80.0 * (i + 1), 100.0 * (i + 1)))
        conn.execute("INSERT INTO cex_catalog_mirror VALUES ('A','Pokemon X, Sin Caja','3DS Juegos',10,14,25,"
                     "datetime('now'))")
        conn.execute("INSERT INTO cex_catalog_mirror VALUES ('B','Pokemon X, Sin Caja','3DS Juegos',10,14,25,"
                     "datetime('now'))")
        a = ci.audit_mirror(conn)
        self.assertEqual(a["by_status"]["quarantine"], 6)
        self.assertTrue(a["categories"]["PS5 Consolas"]["uniform_ratio"])
        self.assertEqual(a["duplicates_same_grade"], [["A", "B"]])
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM cex_catalog_mirror").fetchone()[0], 8)  # nada borrado


class TestCola(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")

    def evals(self):
        return [
            ev("1", "new_3ds_family", [({"product": "Mario Kart 7", "attributes": {"canonical_id": "mk7-3ds"}}, {}),
                                       ({"product": "Zelda", "identification": "unknown",
                                         "uncertainty": ["solo_franquicia:zelda"]}, {}),
                                       ({"product": "Pokémon X"}, {"rejected": [{"reason": "cotizacion_anomala"}]}),
                                       ({"product": "Pokémon Y"}, {"status": "partial"})]),
            # el mismo juego sin id (consulta de la visión): misma clave
            ev("2", "new_3ds_family", [({"product": "Mario Kart 7 3ds"}, {}),
                                       ({"category": "console", "product": "Nintendo 3DS", "variant": "New 3DS XL"},
                                        {"rejected": [{"reason": "variante_incompatible"}]})]),
            ev("3", "ps5_consoles_gta6", [({"product": "FIFA 23", "platform": "ps5"}, {})]),
            ev("4", "switch_oled", [({"category": "accessory", "product": "Funda rara", "platform": None}, {})]),
        ]

    def test_agrupa_deduplica_y_explica(self):
        entries = ci.collect_missing(self.evals())
        keys = {e["key"]: e for e in entries}
        self.assertIn("game:mk7-3ds", keys)
        self.assertEqual(keys["game:mk7-3ds"]["occurrences"], 2)
        self.assertEqual(keys["game:mk7-3ds"]["lots"], ["WALLAPOP:1", "WALLAPOP:2"])
        self.assertEqual(keys["game:mk7-3ds"]["query"], "Mario Kart 7 3DS")
        self.assertEqual(keys["console:3ds:new 3ds xl"]["reason"], "variante_sin_ficha")
        # saga sola, ficha en cuarentena y artículo ya valorado: no son problemas de catálogo
        self.assertFalse(any("zelda" in k or "pkmn" in k for k in keys))
        ci.enqueue(self.conn, entries, ACTIVE)
        st = dict(self.conn.execute("SELECT key, status FROM catalog_queue").fetchall())
        self.assertEqual(st["game:mk7-3ds"], "pending")
        self.assertEqual(st["game:ps5:fifa 23"], "paused")           # PS5 en pausa
        self.assertNotIn("accessory:?:funda rara", st)              # 6C.6: una funda no se cataloga nunca
        comp = json.loads(self.conn.execute("SELECT priority_json FROM catalog_queue WHERE key='game:mk7-3ds'")
                          .fetchone()[0])
        self.assertIn("radares_activos", comp)

    def test_reencolar_suma_lotes_nuevos_y_no_reabre_lo_resuelto(self):
        ci.enqueue(self.conn, ci.collect_missing(self.evals()), ACTIVE)
        self.conn.execute("UPDATE catalog_queue SET status='resolved' WHERE key='game:mk7-3ds'")
        self.conn.commit()
        again = ci.collect_missing(self.evals()[:1])
        sql = "SELECT occurrences, status FROM catalog_queue WHERE key='game:mk7-3ds'"
        ci.enqueue(self.conn, again, ACTIVE)                    # el mismo lote, evaluado otra vez: no suma
        self.assertEqual(self.conn.execute(sql).fetchone(), (2, "resolved"))
        new = self.evals()[0]
        new["listing"]["item_id"] = "99"
        ci.enqueue(self.conn, ci.collect_missing([new]), ACTIVE)
        self.assertEqual(self.conn.execute(sql).fetchone(), (3, "resolved"))

    def test_un_error_no_deja_la_cola_a_medias(self):
        ci.enqueue(self.conn, ci.collect_missing(self.evals()[:1]), ACTIVE)
        before = self.conn.execute("SELECT * FROM catalog_queue").fetchall()
        with self.assertRaises(KeyError):
            ci.enqueue(self.conn, ci.collect_missing(self.evals()[1:2]) + [{"key": "x"}], ACTIVE)
        self.assertEqual(self.conn.execute("SELECT * FROM catalog_queue").fetchall(), before)
        self.assertFalse(self.conn.in_transaction)


class TestAmpliacion(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        ents = ci.collect_missing(TestCola.evals(None))
        ci.enqueue(self.conn, ents, ACTIVE)

    def test_apagada_por_defecto(self):
        self.assertFalse(ci.expansion_policy({})["enabled"])
        self.assertFalse(ci.expansion_policy({"cex_catalog_expansion": {"enabled": "true"}})["enabled"])
        self.assertEqual(ci.plan_expansion(self.conn, {}), [])
        fetch = mock.Mock()
        self.assertEqual(ci.run_expansion(self.conn, {}, fetch), [])
        fetch.assert_not_called()

    def test_config_del_repositorio_respeta_las_cuotas(self):
        """6C.2: preparada en config.json; producción no la ve hasta `config_diff.py --apply`."""
        with open(os.path.join(_harness._ROOT, "config.json"), encoding="utf-8") as f:
            cfg = json.load(f)
        pol = ci.expansion_policy(cfg)
        self.assertEqual(pol, dict(ci.EXPANSION_DEFAULTS, enabled=True))
        for i in range(30):
            e = {"key": f"game:x{i}", "kind": "game", "platform": "3ds", "canonical_id": None, "variant": None,
                 "display": f"X{i}", "query": f"Juego {i} 3DS", "reason": "sin_ficha", "occurrences": 9,
                 "lots": [f"W:{i}"], "radars": ["new_3ds_family"]}
            ci.enqueue(self.conn, [e], ACTIVE)
        now, asked = time.time(), []

        def fetch(q):
            asked.append(q)
            return [], ""
        for _ in range(4):                                     # cuatro completas el mismo día
            ci.run_expansion(self.conn, cfg, fetch, exclude=["Juego 0 3DS"])
            self.conn.commit()
        self.assertEqual(len(asked), 10)                       # 5 + 5 y nada más
        self.assertEqual(len(set(asked)), 10)                  # caché negativa: ninguna repetida
        self.assertNotIn("Juego 0 3DS", asked)                 # ya es consulta maestra
        self.assertGreater(time.time(), now)

    def test_plan_con_cuota_sin_pausados_ni_maestras(self):
        plan = ci.plan_expansion(self.conn, ON, exclude=["Mario Kart 7 3DS"])
        qs = [q for _k, q in plan]
        self.assertNotIn("Mario Kart 7 3DS", qs)                      # ya es consulta maestra
        self.assertEqual(qs, ["New 3DS XL Consola"])
        self.assertFalse(any("FIFA" in q for q in qs))                 # en pausa
        self.assertEqual(len(ci.plan_expansion(self.conn, {"cex_catalog_expansion": {
            "enabled": True, "max_queries_per_run": 1}})), 1)

    def test_resuelto_negativo_y_agotado(self):
        now = time.time()
        rows = [("X1", "Mario Kart 7", "3DS Juegos", 8.0, 11.0, 20.0)]
        m = ci.record_expansion(self.conn, "game:mk7-3ds", "Mario Kart 7 3DS", rows, now=now)
        self.assertEqual(len(m), 1)
        self.assertEqual(self.conn.execute("SELECT status FROM catalog_queue WHERE key='game:mk7-3ds'").fetchone()[0],
                         "resolved")
        k = "console:3ds:new 3ds xl"
        other = [("Y1", "Nintendo 2DS Blanca, B", "3DS Consolas", 30.0, 42.0, 70.0)]
        for n, expect in ((1, "negative"), (2, "negative"), (3, "negative"), (4, "exhausted")):
            ci.record_expansion(self.conn, k, "New 3DS XL Consola", other, now=now)
            st, nxt = self.conn.execute("SELECT status, next_attempt_at FROM catalog_queue WHERE key=?", (k,)).fetchone()
            self.assertEqual(st, expect, n)
        # caché negativa: nada se replanifica antes de su espera
        self.assertEqual(ci.plan_expansion(self.conn, ON, now=now), [])

    def test_cuota_diaria_con_el_registro(self):
        now = time.time()
        for i in range(10):
            self.conn.execute("INSERT INTO catalog_expansion_log (ts, key, query, status) VALUES (?,?,?,?)",
                              (now - 60, f"k{i}", "q", "negative"))
        self.assertEqual(ci.plan_expansion(self.conn, ON, now=now), [])

    def test_ficha_en_cuarentena_no_resuelve(self):
        bad = [("X1", "Mario Kart 7", "3DS Juegos", 8.0, 8.0, 10.0)]
        self.assertEqual(ci.record_expansion(self.conn, "game:mk7-3ds", "q", bad), [])


class TestEngancheSincronizacion(unittest.TestCase):
    """La ampliación va dentro de `sync_cex_catalog_mirror`: apagada no cambia ni una petición."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.conn = sqlite3.connect(os.path.join(self.dir, "c.db"), timeout=30)
        with mock.patch("core_engine.threading.Thread"), redirect_stdout(io.StringIO()):
            ce.init_db(self.conn)
        ci.enqueue(self.conn, ci.collect_missing(TestCola.evals(None)), ACTIVE)
        self.calls = []

    def tearDown(self):
        self.conn.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    def fetch(self, q):
        self.calls.append(q)
        if q == "New 3DS XL Consola":
            return [("N1", "New Nintendo 3DS XL Negra, B", "3DS Consolas", 70.0, 99.0, 160.0, "cashPriceCalculated",
                     "exchangePriceCalculated")], ""
        return [("M-" + q, q, "Otros", 5.0, 7.0, 10.0, "cashPrice", None)], ""

    def sync(self, cfg):
        with mock.patch.object(ce, "CEX_MASTER_QUERIES", ["Nintendo 3DS Consola"]), \
                mock.patch.object(ce, "_fetch_cex_master_query", side_effect=self.fetch), \
                mock.patch.object(ce, "load_config", return_value=cfg), redirect_stdout(io.StringIO()):
            return ce.sync_cex_catalog_mirror(self.conn, force=True)

    def test_apagada_solo_maestras(self):
        self.sync({"targets": []})
        self.assertEqual(self.calls, ["Nintendo 3DS Consola"])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM catalog_expansion_log").fetchone()[0], 0)

    def test_encendida_dentro_de_la_cuota_y_al_espejo(self):
        written = self.sync({"targets": [], "cex_catalog_expansion": {"enabled": True, "max_queries_per_run": 2}})
        self.assertEqual(self.calls[0], "Nintendo 3DS Consola")
        self.assertEqual(len(self.calls), 3)
        self.assertIn("New 3DS XL Consola", self.calls)
        self.assertEqual(written, 2)   # 6C.6: maestra + la ficha que encaja; la consulta negativa no escribe nada
        self.assertIsNone(self.conn.execute("SELECT 1 FROM cex_catalog_mirror WHERE category_name='Otros' AND "
                                            "box_id != 'M-Nintendo 3DS Consola'").fetchone())
        self.assertEqual(self.conn.execute("SELECT cash_src, voucher_src FROM cex_catalog_mirror WHERE box_id='N1'")
                         .fetchone(), ("cashPriceCalculated", "exchangePriceCalculated"))
        run = self.conn.execute("SELECT status, queries_ok, queries_total FROM cex_sync_runs").fetchone()
        self.assertEqual(run, ("ok", 1, 1))   # la ampliación no cuenta como consulta maestra
        self.assertEqual(self.conn.execute("SELECT status FROM catalog_queue WHERE key='console:3ds:new 3ds xl'")
                         .fetchone()[0], "resolved")


class TestOrigenDePrecios(unittest.TestCase):
    """6C.3: de qué campo de Algolia sale cada precio. Los `hits` son FIXTURES."""

    OLD_SCHEMA = ("CREATE TABLE cex_catalog_mirror (box_id TEXT PRIMARY KEY, box_name TEXT, category_name TEXT, "
                  "cash_price REAL, voucher_price REAL, sell_price REAL, last_synced DATETIME)")
    OLD_INSERT = ("INSERT OR REPLACE INTO cex_catalog_mirror (box_id, box_name, category_name, cash_price, voucher_price, "
                  "sell_price, last_synced) VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)")

    CASES = (
        ({"cashPriceCalculated": 50, "cashBuyPrice": 40, "cashPrice": 30, "exchangePriceCalculated": 70,
          "exchangePrice": 60}, (50.0, "cashPriceCalculated", 70.0, "exchangePriceCalculated")),
        ({"cashPriceCalculated": 0, "cashBuyPrice": 40, "exchangePriceCalculated": None, "exchangePrice": 60},
         (40.0, "cashBuyPrice", 60.0, "exchangePrice")),
        ({"cashPrice": "30"}, (30.0, "cashPrice", 0.0, None)),
        ({}, (0.0, None, 0.0, None)),
    )

    def test_consulta_maestra_y_busqueda_en_vivo(self):
        hits = [dict(h, boxId=f"B{i}", boxName="X", categoryFriendlyName="PS5 Consolas", sellPrice=100)
                for i, (h, _e) in enumerate(self.CASES)]
        resp = mock.Mock(status_code=200, json=mock.Mock(return_value={"hits": hits}))
        with mock.patch.object(ce.cex_client, "post", return_value=resp) as post:
            rows, err = ce._fetch_cex_master_query("PS5")
        self.assertEqual(post.call_count, 1)
        self.assertEqual(err, "")
        for (_h, exp), row_, hit in zip(self.CASES, rows, hits):
            self.assertEqual((row_[3], row_[6], row_[4], row_[7]), exp)
            self.assertEqual(len(row_), 8)
            n = ce._normalize_algolia_hit(hit)
            self.assertEqual((n["cash"], n["cash_src"], n["voucher"], n["voucher_src"]), exp)

    def test_migracion_aditiva_idempotente_y_vuelta_atras(self):
        conn = sqlite3.connect(":memory:")
        conn.execute(self.OLD_SCHEMA)
        conn.execute(self.OLD_INSERT, ("A", "PS5 Slim", "PS5 Consolas", 528, 528, 660))
        self.assertEqual(ci.price_sources(conn), {})                          # antes de migrar no falla
        for _ in range(2):
            ce.ensure_cex_price_sources(conn)
        cols = [r[1] for r in conn.execute("PRAGMA table_info(cex_catalog_mirror)")]
        self.assertEqual(cols[-2:], ["cash_src", "voucher_src"])
        self.assertEqual(conn.execute("SELECT cash_price, cash_src FROM cex_catalog_mirror").fetchone(), (528, None))
        conn.execute("UPDATE cex_catalog_mirror SET cash_src='cashPrice', voucher_src='exchangePrice'")
        self.assertEqual(ci.price_sources(conn), {"PS5 Consolas": {"cashPrice / exchangePrice": 1}})
        conn.execute(self.OLD_INSERT, ("A", "PS5 Slim", "PS5 Consolas", 520, 520, 650))   # escribe el código anterior
        self.assertEqual(conn.execute("SELECT cash_price, cash_src FROM cex_catalog_mirror").fetchone(), (520, None))
        self.assertEqual(ci.price_sources(conn), {"PS5 Consolas": {"? / ?": 1}})

    def test_bd_nueva_y_tabla_ausente(self):
        conn = sqlite3.connect(":memory:")
        ce.ensure_cex_price_sources(conn)                                      # sin tabla: no hace nada
        with mock.patch("core_engine.threading.Thread"), redirect_stdout(io.StringIO()):
            ce.init_db(conn)
        self.assertLessEqual({"cash_src", "voucher_src"},
                             {r[1] for r in conn.execute("PRAGMA table_info(cex_catalog_mirror)")})

    def test_la_cuarentena_no_cambia(self):
        self.assertIn("efectivo_igual_o_mayor_que_vale",
                      ci.classify_row(row("PS5 Consolas", "PlayStation 5 Slim, B", 528, 528, 660))["issues"])


if __name__ == "__main__":
    unittest.main()
