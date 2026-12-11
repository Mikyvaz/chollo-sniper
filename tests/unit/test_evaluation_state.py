"""4A.1: deduplicación independiente por radar, evaluaciones aplazadas persistentes, reclamaciones entre procesos,
aviso único y migración sin reevaluación masiva (incluido el bucle real de Wallapop y de Vinted con dobles)."""
import _harness  # noqa: F401  (debe ir primero)

import io
import multiprocessing
import os
import shutil
import sqlite3
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest import mock

import core_engine as ce
import evaluation_state as evs

RADAR_A = {"id": "switch_std", "name": "Switch", "max_price": 130, "mode": "resale"}
RADAR_B = {"id": "switch_oled", "name": "OLED", "max_price": 130, "mode": "resale",
           "submodel_price_caps": {"oled": {"max_price": 120}}}


def fresh_db(path=":memory:"):
    conn = sqlite3.connect(path, timeout=30)
    if path != ":memory:":
        conn.execute("PRAGMA journal_mode=WAL")
    with mock.patch("core_engine.threading.Thread"), redirect_stdout(io.StringIO()):
        ce.init_db(conn)
    return conn


def observe(conn, item_id="1", price=125.0, title="Switch OLED", desc="como nueva", reserved=False, now=None):
    return evs.observe(conn, "WALLAPOP", item_id, title, price, reserved=reserved,
                       content_sig=evs.content_signature(title, desc), now=now)


def run_to_decision(conn, target, owner="p1", status="rejected", stage="filters", now=None, **obs_kw):
    """Observa, decide, reclama y cierra con el estado dado. Devuelve la decisión."""
    obs = observe(conn, now=now, **obs_kw)
    ev, d = evs.begin(conn, obs, target, owner, drop_pct=15, drop_eur=10, now=now)
    if ev is None:
        return d
    if status == "rejected":
        ev.reject(stage)
    elif status == "evaluated":
        ev.approve(stage)
    elif status in evs.DEFER_POLICY:
        ev.defer(status)
    return d


class PerRadarTest(unittest.TestCase):
    def setUp(self):
        self.conn = fresh_db()

    def tearDown(self):
        self.conn.close()

    def test_same_listing_two_radars_independent_decisions(self):
        d_a = run_to_decision(self.conn, RADAR_A, status="rejected", stage="prescreen")
        d_b = run_to_decision(self.conn, RADAR_B, status="evaluated", stage="alerted")
        self.assertEqual((d_a.reason, d_b.reason), ("new", "new"))
        rows = dict(self.conn.execute("SELECT radar_id, status FROM radar_evaluations").fetchall())
        self.assertEqual(rows, {"switch_std": "rejected", "switch_oled": "evaluated"})
        # Ninguno se repite sin cambios
        for target in (RADAR_A, RADAR_B):
            self.assertEqual(evs.decide(self.conn, observe(self.conn), target).action, "skip")

    def test_rejection_by_one_radar_does_not_block_approval_by_another(self):
        run_to_decision(self.conn, RADAR_A, status="rejected", stage="filters")
        obs = observe(self.conn)
        d = evs.decide(self.conn, obs, RADAR_B)
        self.assertEqual((d.action, d.reason), ("evaluate", "new"))

    def test_item_level_verdict_is_shared_between_radars(self):
        obs = observe(self.conn)
        ev, _ = evs.begin(self.conn, obs, RADAR_A, "p1", drop_pct=15, drop_eur=10)
        ev.reject("fraud", item_verdict="fraud")
        self.assertEqual(evs.decide(self.conn, observe(self.conn), RADAR_B).reason, "item_fraud")
        # Una rebaja relevante invalida el veredicto global
        self.assertEqual(evs.decide(self.conn, observe(self.conn, price=100.0), RADAR_B).action, "evaluate")

    def test_price_crossing_cap_without_general_threshold(self):
        run_to_decision(self.conn, RADAR_A, price=140.0)          # por encima del tope de 130
        d = evs.decide(self.conn, observe(self.conn, price=128.0), RADAR_A)  # -8,6 %, -12 €: no llega al 15 %
        self.assertEqual((d.action, d.reason), ("evaluate", "cap_crossed"))
        self.assertTrue(d.price_drop_info["cap_crossed"])
        # Bajar sin cruzar ningún tope ni el umbral no reabre
        run_to_decision(self.conn, RADAR_A, price=128.0)
        self.assertEqual(evs.decide(self.conn, observe(self.conn, price=126.0), RADAR_A).action, "skip")

    def test_submodel_cap_and_raised_cap(self):
        run_to_decision(self.conn, RADAR_B, price=125.0)          # por encima del tope de submodelo (120)
        self.assertEqual(evs.decide(self.conn, observe(self.conn, price=119.0), RADAR_B).reason, "cap_crossed")
        run_to_decision(self.conn, RADAR_A, item_id="2", price=140.0)
        raised = dict(RADAR_A, max_price=150)                     # el propietario sube el tope
        self.assertEqual(evs.decide(self.conn, observe(self.conn, item_id="2", price=140.0), raised).reason,
                         "cap_crossed")

    def test_general_price_drop_reopens(self):
        run_to_decision(self.conn, RADAR_A, price=100.0)
        d = evs.decide(self.conn, observe(self.conn, price=80.0), RADAR_A)
        self.assertEqual((d.reason, d.price_drop_info["drop_eur"]), ("price_drop", 20.0))

    def test_content_change_reopens_with_a_limit(self):
        run_to_decision(self.conn, RADAR_A)
        for i in range(evs.MAX_CONTENT_REVISIONS):
            d = evs.decide(self.conn, observe(self.conn, desc=f"edición {i}"), RADAR_A)
            self.assertEqual(d.reason, "content_changed")
            run_to_decision(self.conn, RADAR_A, desc=f"edición {i}")
        self.assertEqual(evs.decide(self.conn, observe(self.conn, desc="otra más"), RADAR_A).action, "skip")

    def test_reserved_listing_waits_and_release_reopens(self):
        run_to_decision(self.conn, RADAR_A)
        self.assertEqual(evs.decide(self.conn, observe(self.conn, reserved=True), RADAR_A).reason, "reserved")
        d = evs.decide(self.conn, observe(self.conn, reserved=False), RADAR_A)
        self.assertEqual(d.reason, "reservation_released")
        # Un anuncio nuevo ya reservado no se evalúa hasta que se libere
        self.assertEqual(evs.decide(self.conn, observe(self.conn, item_id="9", reserved=True), RADAR_A).action, "skip")
        self.assertEqual(evs.decide(self.conn, observe(self.conn, item_id="9"), RADAR_A).reason, "new")
        # Vendido: nunca
        sold = evs.observe(self.conn, "WALLAPOP", "8", "x", 50, sold=True)
        self.assertEqual(evs.decide(self.conn, sold, RADAR_A).reason, "sold")

    def test_unchanged_listing_does_not_write(self):
        observe(self.conn)
        before = self.conn.total_changes
        for _ in range(5):
            observe(self.conn)
        self.assertEqual(self.conn.total_changes, before)


class ContentSignatureTest(unittest.TestCase):
    """4A.2: una observación parcial no es un cambio de contenido (el primer dry-run vio 11.648 «cambios» al firmar
    solo el título contra huellas con descripción)."""

    def setUp(self):
        self.conn = fresh_db()

    def tearDown(self):
        self.conn.close()

    def _decide(self, **kw):
        return evs.decide(self.conn, observe(self.conn, **kw), RADAR_A)

    def test_downgrade_for_rollback_restores_4a1_signatures(self):
        full = evs.content_signature("Nintendo Switch OLED", "Como nueva, con caja")
        part = evs.content_signature("Nintendo Switch OLED")
        for iid, sig in (("1", full), ("2", part)):
            self.conn.execute("INSERT INTO market_seen_items (platform, item_id, title, price, content_sig) "
                              "VALUES ('WALLAPOP', ?, 't', 100, ?)", (iid, sig))
        self.conn.commit()
        self.assertEqual(evs.downgrade_signatures(self.conn)["market_seen_items"], 2)
        got = dict(self.conn.execute("SELECT item_id, content_sig FROM market_seen_items WHERE item_id IN ('1','2')"))
        # Exactamente lo que calculaba 4A.1 para la misma observación
        self.assertEqual(got["1"], evs._legacy_signature("Nintendo Switch OLED", "Como nueva, con caja"))
        self.assertEqual(got["2"], evs._legacy_signature("Nintendo Switch OLED"))
        self.assertEqual(evs.downgrade_signatures(self.conn)["market_seen_items"], 0)  # idempotente
        # Y 4A.2 sigue aceptándolas al volver a desplegarse
        self.assertFalse(evs.signature_changed(got["1"], full))
        self.assertFalse(evs.signature_changed(got["2"], part))

    def test_new_listing_full_signature_identical_content_is_not_reevaluated(self):
        run_to_decision(self.conn, RADAR_A, desc="Como nueva, con caja")
        for _ in range(3):
            self.assertEqual(self._decide(desc="Como nueva, con caja").action, "skip")

    def test_missing_description_is_partial_not_a_change(self):
        run_to_decision(self.conn, RADAR_A, desc="Como nueva, con caja")
        self.assertEqual(self._decide(desc="").action, "skip")
        self.assertEqual(self._decide(desc=None).action, "skip")
        # La observación parcial no borra el cuerpo conocido: al volver la descripción, sigue sin cambio
        self.assertEqual(self._decide(desc="Como nueva, con caja").action, "skip")
        sig = self.conn.execute("SELECT content_sig FROM market_seen_items").fetchone()[0]
        self.assertNotEqual(evs._parse_sig(sig)[2], None)

    def test_real_description_change_reopens(self):
        run_to_decision(self.conn, RADAR_A, desc="Como nueva, con caja")
        self.assertEqual(self._decide(desc="").action, "skip")
        d = self._decide(desc="Pantalla rota, para piezas")
        self.assertEqual((d.action, d.reason), ("evaluate", "content_changed"))

    def test_real_title_change_reopens_even_without_description(self):
        run_to_decision(self.conn, RADAR_A, desc="Como nueva")
        d = evs.decide(self.conn, observe(self.conn, title="Switch Lite rota", desc=""), RADAR_A)
        self.assertEqual(d.reason, "content_changed")

    def test_irrelevant_formatting_variations(self):
        base = evs.content_signature("Nintendo Switch OLED", "Cámara y mandos. ¡Como nueva!")
        for title, desc in [("nintendo  switch oled ", "camara y mandos como nueva"),
                            ("NINTENDO SWITCH OLED!!", "Cámara&nbsp;y mandos... ¡¡Como nueva!! 😀"),
                            ("Nintendo Switch OLED", "Cámara y mandos https://x.y/z ¡Como nueva!"),
                            ("Nintendo-Switch-OLED", "C&aacute;mara y mandos, como nueva")]:
            self.assertFalse(evs.signature_changed(base, evs.content_signature(title, desc)), (title, desc))
        self.assertTrue(evs.signature_changed(base, evs.content_signature("Nintendo Switch OLED", "Sin mandos")))

    def test_reappearance_after_restart_without_changes(self):
        path = os.path.join(tempfile.mkdtemp(), "s.db")
        try:
            conn = fresh_db(path)
            run_to_decision(conn, RADAR_A, desc="Como nueva")
            conn.close()
            conn = fresh_db(path)  # reinicio: nueva conexión y migración idempotente
            before = conn.total_changes
            for desc in ("Como nueva", "", "como  NUEVA"):
                self.assertEqual(evs.decide(conn, observe(conn, desc=desc), RADAR_A).action, "skip")
            self.assertEqual(conn.total_changes, before)  # sin escrituras: misma huella completada
            conn.close()
        finally:
            shutil.rmtree(os.path.dirname(path), ignore_errors=True)

    def test_signatures_stored_by_4a1_are_compared_without_rewrite_storm(self):
        """Filas y decisiones con la huella de 4A.1 (16 hex): la misma observación completa o parcial no es cambio;
        un cambio real con observación completa sí."""
        old_full = evs._legacy_signature("Switch OLED", "Como nueva")
        old_title = evs._legacy_signature("Switch OLED")
        for stored in (old_full, old_title):
            self.assertFalse(evs.signature_changed(stored, evs.content_signature("Switch OLED", "Como nueva")))
            self.assertFalse(evs.signature_changed(stored, evs.content_signature("Switch OLED")))
        self.assertTrue(evs.signature_changed(old_full, evs.content_signature("Switch OLED", "Rota")))
        # Fila de radar decidida con huella de 4A.1
        run_to_decision(self.conn, RADAR_A, desc="Como nueva")
        self.conn.execute("UPDATE radar_evaluations SET content_sig = ?", (old_full,))
        self.conn.execute("UPDATE market_seen_items SET content_sig = ?", (old_full,))
        self.assertEqual(self._decide(desc="Como nueva").action, "skip")
        self.assertEqual(self._decide(desc="").action, "skip")
        self.assertEqual(self._decide(desc="Rota").reason, "content_changed")

    def test_legacy_row_keeps_reference_until_a_radar_evaluates_the_change(self):
        self.conn.execute("INSERT INTO market_seen_items (platform, item_id, title, price, state, seen_at, content_sig)"
                          " VALUES ('WALLAPOP', '9', 'Switch OLED', 125, 'seen', CURRENT_TIMESTAMP, ?)",
                          (evs._legacy_signature("Switch OLED", "Como nueva"),))
        self.assertEqual(evs.decide(self.conn, observe(self.conn, item_id="9", desc="Como nueva"), RADAR_A).reason,
                         "legacy")
        for _ in range(2):  # el cambio sigue visible mientras ningún radar lo evalúe
            d = evs.decide(self.conn, observe(self.conn, item_id="9", desc="Rota"), RADAR_A)
            self.assertEqual(d.reason, "content_changed")

    def test_vinted_fallback_parsers_do_not_sign_invented_fields(self):
        full = evs.content_signature("Switch OLED", "Nintendo", "Muy bueno")
        partial = evs.content_signature("Switch OLED")
        self.assertFalse(evs.signature_changed(full, partial))
        self.assertFalse(evs.signature_changed(partial, full))


class DeferredTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "e.db")
        self.conn = fresh_db(self.path)

    def tearDown(self):
        self.conn.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_provider_failure_backs_off_and_never_becomes_a_rejection(self):
        t0 = 1_000_000.0
        run_to_decision(self.conn, RADAR_A, status="ai_error", now=t0)
        self.assertEqual(evs.decide(self.conn, observe(self.conn, now=t0 + 10), RADAR_A, now=t0 + 10).reason,
                         "backoff")
        now = t0
        for attempt in range(2, 7):
            now += 3600 + 1
            d = evs.decide(self.conn, observe(self.conn, now=now), RADAR_A, now=now)
            self.assertEqual((d.reason, d.was_deferred), ("deferred_due", True))
            run_to_decision(self.conn, RADAR_A, status="ai_error", now=now)
        status, attempts = self.conn.execute("SELECT status, attempts FROM radar_evaluations").fetchone()
        self.assertEqual((status, attempts), ("expired", 6))
        # Caducado no es rechazo: una rebaja lo reabre
        self.assertEqual(evs.decide(self.conn, observe(self.conn, price=100.0, now=now), RADAR_A, now=now).reason,
                         "price_drop")

    def test_budget_deferral_waits_while_paused_and_survives_restart(self):
        t0 = 2_000_000.0
        run_to_decision(self.conn, RADAR_A, status="budget", now=t0)
        later = t0 + 3600
        d = evs.decide(self.conn, observe(self.conn, now=later), RADAR_A, now=later, budget_paused=lambda: True)
        self.assertEqual(d.reason, "budget_paused")
        self.conn.close()  # reinicio del proceso
        self.conn = sqlite3.connect(self.path)
        d = evs.decide(self.conn, observe(self.conn, now=later), RADAR_A, now=later, budget_paused=lambda: False)
        self.assertEqual((d.action, d.reason, d.was_deferred, d.defer_reason),
                         ("evaluate", "deferred_due", True, "budget"))
        attempts = self.conn.execute("SELECT attempts FROM radar_evaluations").fetchone()[0]
        self.assertEqual(attempts, 0)  # el presupuesto no es un fallo del anuncio

    def test_maintenance_expires_stale_deferrals(self):
        t0 = time.time() - 40 * 3600
        run_to_decision(self.conn, RADAR_A, status="budget", now=t0)
        with redirect_stdout(io.StringIO()):
            res = ce.run_db_maintenance(self.conn)
        self.assertEqual(res["deleted"]["radar_evaluations_expired"], 1)
        self.assertEqual(self.conn.execute("SELECT status FROM radar_evaluations").fetchone()[0], "expired")

    def test_recoveries_are_capped_and_go_after_fresh_listings(self):
        t0 = 3_000_000.0
        for i in range(6):
            run_to_decision(self.conn, RADAR_A, item_id=f"d{i}", status="budget", now=t0)
        later = t0 + 700
        obs = [(observe(self.conn, item_id=f"d{i}", now=later), f"d{i}") for i in range(6)]
        obs.append((observe(self.conn, item_id="fresh", now=later), "fresh"))
        planned = evs.plan(self.conn, RADAR_A, obs, now=later, budget_paused=lambda: False)
        self.assertEqual([p[2] for p in planned], ["fresh", "d0", "d1", "d2"])

    def test_abandoned_claim_is_recovered_after_lease(self):
        t0 = 4_000_000.0
        obs = observe(self.conn, now=t0)
        ev, _ = evs.begin(self.conn, obs, RADAR_A, "dead-process", drop_pct=15, drop_eur=10, now=t0)
        self.assertIsNotNone(ev)  # el proceso muere sin cerrar
        self.assertEqual(evs.decide(self.conn, obs, RADAR_A, now=t0 + 60).reason, "claimed")
        later = t0 + evs.CLAIM_LEASE_S + 1
        ev2, d2 = evs.begin(self.conn, observe(self.conn, now=later), RADAR_A, "new-process", drop_pct=15,
                            drop_eur=10, now=later)
        self.assertEqual((d2.reason, d2.was_deferred), ("abandoned", True))
        self.assertTrue(ev2.approve())
        self.assertFalse(evs.finish(self.conn, ev.decision, "dead-process", "rejected", stage="late"))  # ya no es suya
        self.assertEqual(self.conn.execute("SELECT status FROM radar_evaluations").fetchone()[0], "evaluated")


def _claimer(path, barrier, results, idx):
    conn = sqlite3.connect(path, timeout=30)
    conn.execute("PRAGMA busy_timeout=30000")
    obs = evs.observe(conn, "WALLAPOP", "race", "Switch OLED", 120.0, content_sig="s")
    d = evs.decide(conn, obs, RADAR_A)
    barrier.wait()
    won_eval = d.action == "evaluate" and evs.claim(conn, d, f"proc{idx}")
    barrier.wait()
    won_notify = evs.claim_notification(conn, "WALLAPOP", "race", RADAR_A["id"], 120.0, f"proc{idx}")
    results.put((idx, bool(won_eval), bool(won_notify)))
    conn.close()


class ConcurrencyTest(unittest.TestCase):
    def test_concurrent_processes_claim_once_and_notify_once(self):
        d = tempfile.mkdtemp()
        try:
            path = os.path.join(d, "c.db")
            fresh_db(path).close()
            ctx = multiprocessing.get_context("fork")
            n = 6
            barrier, results = ctx.Barrier(n), ctx.Queue()
            procs = [ctx.Process(target=_claimer, args=(path, barrier, results, i)) for i in range(n)]
            for p in procs:
                p.start()
            for p in procs:
                p.join(60)
            out = [results.get(timeout=5) for _ in range(n)]
            self.assertEqual(sum(1 for _, e, _n in out if e), 1, out)
            self.assertEqual(sum(1 for _, _e, nt in out if nt), 1, out)
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_two_radars_approving_at_once_send_a_single_alert(self):
        conn = fresh_db()
        self.assertTrue(evs.claim_notification(conn, "VINTED", "7", "A", 90, "p1"))
        self.assertFalse(evs.claim_notification(conn, "VINTED", "7", "B", 90, "p1"))
        self.assertTrue(evs.claim_notification(conn, "VINTED", "7", "B", 90, "p1", now=time.time() + 49 * 3600))


class MigrationTest(unittest.TestCase):
    def legacy_db(self):
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE TABLE market_seen_items (platform TEXT, item_id TEXT, title TEXT, price REAL, "
                     "state TEXT DEFAULT 'seen', seen_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, "
                     "PRIMARY KEY (platform, item_id))")
        conn.executemany("INSERT INTO market_seen_items (platform, item_id, title, price, state) VALUES (?, ?, ?, ?, ?)",
                         [("WALLAPOP", "old", "Switch", 100.0, "seen"), ("WALLAPOP", "res", "Switch", 100.0, "reserved")])
        conn.commit()
        with mock.patch("core_engine.threading.Thread"), redirect_stdout(io.StringIO()):
            ce.init_db(conn)
        return conn

    def test_additive_migration_does_not_reevaluate_history(self):
        conn = self.legacy_db()
        cols = {r[1] for r in conn.execute("PRAGMA table_info(market_seen_items)")}
        self.assertTrue({"first_seen_at", "content_sig", "item_verdict"} <= cols)
        for target in (RADAR_A, RADAR_B):
            d = evs.decide(conn, evs.observe(conn, "WALLAPOP", "old", "Switch", 100.0,
                                                content_sig=evs.content_signature("Switch", "x")), target)
            self.assertEqual((d.action, d.reason), ("skip", "legacy"))
        # Un cambio relevante sí lo reabre para cada radar, y el fin de una reserva antigua también
        self.assertEqual(evs.decide(conn, evs.observe(conn, "WALLAPOP", "old", "Switch", 80.0), RADAR_A).reason,
                         "price_drop")
        self.assertEqual(evs.decide(conn, evs.observe(conn, "WALLAPOP", "res", "Switch", 100.0), RADAR_A).reason,
                         "reservation_released")
        # La huella de referencia de una fila legacy no se pisa: un cambio posterior se detecta
        self.assertEqual(evs.decide(conn, evs.observe(conn, "WALLAPOP", "old", "Switch", 100.0,
                                                   content_sig=evs.content_signature("Switch", "y")),
                                    RADAR_A).reason, "content_changed")

    def test_rollback_previous_code_keeps_working_on_migrated_schema(self):
        conn = self.legacy_db()
        run_to_decision(conn, RADAR_A, item_id="new1")
        # Código anterior: INSERT OR REPLACE y lectura de precio y estado
        conn.execute("INSERT OR REPLACE INTO market_seen_items (platform, item_id, title, price, state, seen_at) "
                     "VALUES ('WALLAPOP', 'new2', 't', 50, 'seen', CURRENT_TIMESTAMP)")
        conn.commit()
        self.assertEqual(ce.check_item_seen_or_dropped(conn, "WALLAPOP", "new1", 125.0), (True, None))
        self.assertEqual(ce.check_item_seen_or_dropped(conn, "WALLAPOP", "new2", 50.0), (True, None))
        # Lo que escribió el código anterior cuenta como decidido para todos al volver a 4A.1
        d = evs.decide(conn, evs.observe(conn, "WALLAPOP", "new2", "t", 50.0), RADAR_B)
        self.assertEqual(d.reason, "legacy")
        # mark_item_seen (UPSERT) conserva first_seen_at
        ce.mark_item_seen(conn, "WALLAPOP", "new1", "Switch OLED", 125.0)
        self.assertIsNotNone(conn.execute("SELECT first_seen_at FROM market_seen_items WHERE item_id='new1'"
                                          ).fetchone()[0])

    def test_no_mass_reevaluation_on_production_copy(self):
        """Repite los anuncios heredados (anteriores a 4A.1, sin huella ni first_seen_at) vistos en los últimos 3 días
        contra todos los radares activos con el mismo precio y sin reserva: ninguno debe volver a evaluarse. Las filas
        que 4A.1 ya ha tocado en producción (huella con descripción, anuncios nuevos) no se pueden reproducir con
        solo el título y se excluyen."""
        src = os.environ.get("DB_PATH")
        if not src or not os.path.exists(src):
            self.skipTest("sin copia de la BD de producción")
        d = tempfile.mkdtemp()
        try:
            path = os.path.join(d, "prod.db")
            s = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
            dst = sqlite3.connect(path)
            s.backup(dst)
            s.close()
            dst.close()
            conn = fresh_db(path)
            rows = conn.execute("SELECT platform, item_id, title, price FROM market_seen_items WHERE platform IN "
                                "('WALLAPOP', 'VINTED') AND state = 'seen' AND seen_at >= datetime('now', '-3 days')"
                                "  AND first_seen_at IS NULL AND content_sig IS NULL"
                                ).fetchall()
            targets = [t for t in ce.load_config().get("targets", []) if t.get("enabled", True)]
            if not rows or not targets:
                self.skipTest("copia sin anuncios recientes o sin radares activos")
            evaluate, reasons, t0, changes = 0, {}, time.perf_counter(), conn.total_changes
            for plat, item_id, title, price in rows:
                obs = evs.observe(conn, plat, item_id, title, price, content_sig=evs.content_signature(title))
                for target in targets:
                    if plat.lower() in target.get("platforms", ["wallapop", "vinted"]):
                        dec = evs.decide(conn, obs, target)
                        if dec.action == "evaluate":
                            evaluate += 1
                            reasons[dec.reason] = reasons.get(dec.reason, 0) + 1
            elapsed = time.perf_counter() - t0
            print(f"\n[4A.1] reproducción: {len(rows)} anuncios x {len(targets)} radares -> {evaluate} reevaluaciones,"
                  f" {conn.total_changes - changes} escrituras (huella de referencia, una vez), {elapsed:.2f} s")
            print(reasons)
            self.assertEqual(evaluate, 0)
            # 4A.2: las filas que 4A.1 ya firmó con descripción, observadas ahora solo con el título (observación
            # parcial), tampoco cuentan como cambio de contenido (antes: 11.648 falsos «cambios»)
            touched = conn.execute(
                "SELECT platform, item_id, title, price FROM market_seen_items WHERE platform IN ('WALLAPOP', 'VINTED')"
                " AND state = 'seen' AND content_sig IS NOT NULL AND seen_at >= datetime('now', '-3 days')").fetchall()
            changed = 0
            for plat, item_id, title, price in touched:
                # La columna `title` solo se reescribe al cambiar el precio; la huella sí recoge un título editado
                # por el vendedor (ya evaluado como cambio real). Esas filas no se pueden reproducir con la columna.
                stored = evs._parse_sig(conn.execute("SELECT content_sig FROM market_seen_items WHERE platform = ?"
                                                     " AND item_id = ?", (plat, item_id)).fetchone()[0])
                if stored and stored[0] == "v2" and stored[1] and stored[1] != evs._h(evs._fold(title)):
                    continue
                sig_now = conn.execute("SELECT content_sig FROM market_seen_items WHERE platform = ? AND item_id = ?",
                                       (plat, item_id)).fetchone()[0]
                obs = evs.observe(conn, plat, item_id, title, price, content_sig=evs.content_signature(title))
                for target in targets:
                    if plat.lower() in target.get("platforms", ["wallapop", "vinted"]):
                        row = conn.execute("SELECT content_sig FROM radar_evaluations WHERE platform = ? AND item_id = ?"
                                           " AND radar_id = ?", (plat, item_id, target["id"])).fetchone()
                        if row and evs.signature_changed(row[0], sig_now):
                            continue  # edición real del anuncio aún sin evaluar por este radar: no es un falso cambio
                        radar_sig = evs._parse_sig(row[0]) if row else None
                        if radar_sig and radar_sig[0] == "v2" and radar_sig[1] and radar_sig[1] != evs._h(evs._fold(title)):
                            continue  # el radar ya evaluó un título editado (huella del mercado aún en formato 4A.1)
                        changed += evs.decide(conn, obs, target).reason == "content_changed"
            print(f"[4A.2] observación parcial sobre {len(touched)} anuncios firmados -> {changed} cambios de contenido")
            self.assertEqual(changed, 0)
            conn.close()
        finally:
            shutil.rmtree(d, ignore_errors=True)


# ==================== BUCLE REAL DE LOS ESCÁNERES CON DOBLES ====================

class StopLoop(Exception):
    pass


class FakeScheduler:
    def __init__(self, tasks):
        self.queue = list(tasks)
        self.tasks = list(tasks) or [None]
        self.bucket = SimpleNamespace(rate=1.0)

    def describe(self):
        return "fake"

    def reload_if_changed(self):
        return False

    def is_night_time(self):
        return False

    def next(self):
        if not self.queue:
            raise StopLoop()
        return self.queue.pop(0)

    def done(self, task, yield_count=0):
        pass

    def yield_score(self, c, a):
        return 0


def task_for(target, query="switch"):
    return SimpleNamespace(target=target, query=query, min_price=0, max_price=999, radar_id=target["id"], tier="hot",
                           effective_interval=30.0, cost=1.0, yield_rate=0.0)


class LoopBase(unittest.TestCase):
    """Ejecuta el main() real del escáner sobre una BD temporal, con la red, la IA y Discord sustituidos."""
    module = None
    platform = None

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "loop.db")
        conn = fresh_db(self.path)
        conn.execute("INSERT INTO market_seen_items (platform, item_id, title, price) VALUES (?, 'seed', 's', 1)",
                     (self.platform,))  # sin arranque en frío
        conn.commit()
        conn.close()
        self.alerts, self.prescreens, self.visions = [], [], []
        self.vision_result = {"is_valid_deal": True, "identified_model": "Switch OLED", "visual_confidence": "alta"}
        self.p1 = {}  # radar -> decisión de la Puerta 1

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def fake_prescreen(self, platform, title, desc, price, landed, target, **_k):
        self.prescreens.append(target["id"])
        return self.p1.get(target["id"], "proceed"), "motivo", "alta", False

    def fake_vision(self, platform, title, desc, price, landed, foreign, target=None, **_k):
        self.visions.append(target["id"])
        r = self.vision_result
        return dict(r) if isinstance(r, dict) else r

    def fake_alert(self, **kw):
        """send_discord_alert real (reclamación, deals, decisión y trabajos en una transacción) sin la entrega."""
        with mock.patch.object(ce, "dispatch_notification_jobs", return_value={}):
            ce.send_discord_alert(**kw)
        if kw["result"].get("status") in ("queued", "delivered"):
            self.alerts.append((kw["item_id"], kw["target"]["id"]))

    def common_patches(self, m):
        return [
            mock.patch.object(m, "init_db", side_effect=lambda: sqlite3.connect(self.path, timeout=30)),
            mock.patch.object(m, "send_startup_ping"),
            mock.patch.object(m, "health_monitor", mock.MagicMock(is_in_cooldown=lambda: False)),
            mock.patch.object(m, "passes_filters", return_value=True),
            mock.patch.object(m, "is_duplicate_recent_deal", return_value=False),
            mock.patch.object(m, "enrich_seller_profile"),
            mock.patch.object(m, "estimate_cex_from_title", return_value={"cash": 0}),
            mock.patch.object(m, "evaluate_fraud_risk", return_value={"risk": 0, "hits": []}),
            mock.patch.object(m, "pre_gate_cex_offer_margin", return_value=(True, "")),
            mock.patch.object(m, "make_image_hash_prefetcher",
                              return_value=(lambda: None, {"photos": [], "dhash": None})),
            mock.patch.object(m, "prescreen_item_text", side_effect=self.fake_prescreen),
            mock.patch.object(m, "evaluate_semantic_duplicate", return_value=("vision", None, "", None, None)),
            mock.patch.object(m, "download_item_images", return_value=[]),
            mock.patch.object(m, "analyze_and_generate_kit", side_effect=self.fake_vision),
            mock.patch.object(m, "save_item_embedding"),
            mock.patch.object(m, "fetch_cex_live", return_value={"cash": 200, "voucher": 220, "sell": 300}),
            mock.patch.object(m, "evaluate_deal_math_and_score", return_value=(True, 10, 150, 50, 0, "")),
            mock.patch.object(m, "send_discord_alert", side_effect=self.fake_alert),
            mock.patch.object(m, "send_one_tap_ntfy_alert"),
            mock.patch.object(m, "drain_notification_outbox"),
        ] + ([mock.patch.object(m, "maybe_sync_cex_mirror")] if hasattr(m, "maybe_sync_cex_mirror") else []) + [
            mock.patch.object(m, "send_flash_discord_alert", return_value=None),
            mock.patch.object(m, "is_ai_budget_paused", return_value=False),
            mock.patch.object(m, "log_metric"),
            mock.patch.object(m, "touch_heartbeat"),
            mock.patch.object(m, "set_platform_bucket"),
        ]

    def run_loop(self, tasks, extra=()):
        m = self.module
        patches = self.common_patches(m) + list(extra) + [
            mock.patch.object(m.QueryScheduler, "from_config", return_value=FakeScheduler(tasks)),
            mock.patch.object(m, "load_config", return_value={"targets": [t.target for t in tasks]}),
        ]
        for p in patches:
            p.start()
        try:
            with redirect_stdout(io.StringIO()), self.assertRaises(StopLoop):
                m.main()
        finally:
            for p in reversed(patches):
                p.stop()

    def statuses(self):
        conn = sqlite3.connect(self.path)
        try:
            return dict(((r, i), s) for r, i, s in conn.execute(
                "SELECT radar_id, item_id, status FROM radar_evaluations"))
        finally:
            conn.close()


class WallapopLoopTest(LoopBase):
    platform = "WALLAPOP"

    def setUp(self):
        import sniper
        self.module = sniper
        super().setUp()
        self.items = [{"id": "w1", "title": "Nintendo Switch OLED", "description": "con joycons",
                       "price": {"amount": 120}, "shipping": {"item_is_shippable": True},
                       "created_at": int(time.time() * 1000), "web_slug": "w1", "location": {"city": "Madrid"}}]

    def loop(self, tasks):
        self.run_loop(tasks, [mock.patch.object(self.module, "fetch_wallapop",
                                                side_effect=lambda *a, **k: [dict(i) for i in self.items])])

    def test_rejected_by_one_radar_then_alerted_by_another(self):
        self.p1 = {"switch_std": "reject"}
        self.loop([task_for(RADAR_A), task_for(RADAR_B), task_for(RADAR_A), task_for(RADAR_B)])
        self.assertEqual(self.prescreens, ["switch_std", "switch_oled"])  # sin repeticiones en el 2.º sondeo
        self.assertEqual(self.alerts, [("w1", "switch_oled")])
        self.assertEqual(self.statuses(), {("switch_std", "w1"): "rejected", ("switch_oled", "w1"): "evaluated"})

    def test_two_radars_approving_send_one_alert(self):
        self.loop([task_for(RADAR_A), task_for(RADAR_B)])
        self.assertEqual(len(self.alerts), 1)
        self.assertEqual(self.visions, ["switch_std", "switch_oled"])
        self.assertEqual(set(self.statuses().values()), {"evaluated"})

    def test_provider_failure_is_retried_after_restart_without_flash(self):
        self.vision_result = None  # caída del proveedor
        self.loop([task_for(RADAR_A)])
        self.assertEqual(self.statuses(), {("switch_std", "w1"): "deferred"})
        conn = sqlite3.connect(self.path)
        conn.execute("UPDATE radar_evaluations SET next_attempt_at = 0")  # vence el backoff
        conn.commit()
        conn.close()
        self.vision_result = {"is_valid_deal": True, "identified_model": "Switch OLED", "visual_confidence": "alta"}
        flash = mock.patch.object(self.module, "send_flash_discord_alert", return_value=None)
        with flash as f:  # nuevo proceso (reinicio): el aplazado se recupera de la BD
            self.loop([task_for(RADAR_A)])
        f.assert_not_called()
        self.assertEqual(self.alerts, [("w1", "switch_std")])
        self.assertEqual(self.statuses(), {("switch_std", "w1"): "evaluated"})

    def test_budget_pause_defers_instead_of_marking_seen(self):
        self.vision_result = ce._budget_pause_verdict("x")
        self.loop([task_for(RADAR_A), task_for(RADAR_A)])
        self.assertEqual(self.statuses(), {("switch_std", "w1"): "deferred"})
        self.assertEqual(len(self.visions), 1)  # el 2.º sondeo respeta la espera


class VintedLoopTest(LoopBase):
    platform = "VINTED"

    def setUp(self):
        import vinted_sniper
        self.module = vinted_sniper
        super().setUp()
        self.details_calls = []

    def fake_details(self, url, priority=True):
        self.details_calls.append(priority)
        return ("con mandos", [], "hace 5 minutos", {"id": "s1", "country_code": "ES"})

    def loop(self, tasks):
        client = mock.MagicMock()
        client.search_items.side_effect = lambda *a, **k: [{"id": 11, "title": "Switch OLED", "price": 100.0,
                                                           "url": "https://www.vinted.es/items/11",
                                                           "brand_title": "Nintendo", "status": "Muy bueno"}]
        client.fetch_item_details.side_effect = self.fake_details
        client.remaining_pause.return_value = 0
        client.is_in_cooldown.return_value = False
        self.run_loop(tasks, [mock.patch.object(self.module, "VintedClient", return_value=client)])

    def test_two_radars_share_one_details_request_and_one_alert(self):
        self.p1 = {"switch_std": "reject"}
        self.loop([task_for(RADAR_A), task_for(RADAR_B), task_for(RADAR_B)])
        self.assertEqual(self.details_calls, [True])  # la ficha se reutiliza entre radares
        self.assertEqual(self.alerts, [(11, "switch_oled")])
        self.assertEqual(self.statuses(), {("switch_std", "11"): "rejected", ("switch_oled", "11"): "evaluated"})

    def test_details_failure_is_deferred_and_retry_uses_normal_token(self):
        failing = mock.patch.object(self, "fake_details", side_effect=lambda url, priority=True:
                                    self.details_calls.append(priority))
        with failing:
            self.loop([task_for(RADAR_A)])
        self.assertEqual(self.statuses(), {("switch_std", "11"): "deferred"})
        conn = sqlite3.connect(self.path)
        conn.execute("UPDATE radar_evaluations SET next_attempt_at = 0")
        conn.commit()
        conn.close()
        self.loop([task_for(RADAR_A)])
        self.assertEqual(self.details_calls, [True, False])  # el reintento no usa token prioritario
        self.assertEqual(self.alerts, [(11, "switch_std")])


if __name__ == "__main__":
    unittest.main()
