"""4A.2: salud funcional de los servicios. Una ronda correcta sin anuncios nuevos NO es un fallo."""
import _harness  # noqa: F401  (debe ir primero)

import io
import sqlite3
import time
import unittest
from contextlib import redirect_stdout
from unittest import mock

import core_engine as ce
import evaluation_state as evs
import service_health as svc

TARGET = {"id": "switch_std", "name": "Switch", "max_price": 130, "mode": "resale"}


class ServiceHealthTest(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        with mock.patch("core_engine.threading.Thread"), redirect_stdout(io.StringIO()):
            ce.init_db(self.conn)
        svc._last_beat.clear()
        self.now = time.time()

    def tearDown(self):
        self.conn.close()

    def state(self, name="wallapop-sniper", now=None):
        return svc.services(self.conn, now=now or self.now)[name]

    def test_correct_round_without_new_listings_is_not_a_failure(self):
        svc.record_start(self.conn, "wallapop-sniper", platform="WALLAPOP", now=self.now - 100)
        svc.record_round(self.conn, "wallapop-sniper", items=120, new=0, evaluated=0, duration_s=80, now=self.now)
        s = self.state()
        self.assertEqual(s["state"], "ok_sin_nuevos")
        self.assertEqual((s["last_round_items"], s["last_round_new"], s["consecutive_empty"]), (120, 0, 0))
        rep = svc.report(self.conn, now=self.now)
        self.assertFalse([p for p in rep["problems"] if "wallapop" in p])
        svc.record_round(self.conn, "wallapop-sniper", items=100, new=2, now=self.now + 60)
        self.assertEqual(self.state(now=self.now + 60)["state"], "ok")

    def test_repeated_empty_rounds_and_stale_source(self):
        svc.record_start(self.conn, "vinted-sniper", platform="VINTED", now=self.now - 100)
        svc.record_round(self.conn, "vinted-sniper", items=50, new=1, now=self.now - 90)
        for i in range(svc.CONSECUTIVE_EMPTY_ALERT):
            svc.record_round(self.conn, "vinted-sniper", items=0, new=0, now=self.now - 80 + i)
        self.assertEqual(self.state("vinted-sniper")["state"], "sin_lecturas")
        self.assertIn("vinted-sniper: sin_lecturas", svc.report(self.conn, now=self.now)["problems"])
        # Una ronda con lecturas lo normaliza
        svc.record_round(self.conn, "vinted-sniper", items=10, new=0, now=self.now)
        self.assertEqual(self.state("vinted-sniper")["state"], "ok_sin_nuevos")
        # Latido vivo pero sin una sola lectura en más de SOURCE_STALE_S
        later = self.now + svc.SOURCE_STALE_S + 10
        svc.beat(self.conn, "vinted-sniper", now=later, force=True)
        self.assertEqual(self.state("vinted-sniper", now=later)["state"], "sin_lecturas")

    def test_cooldown_stopped_and_restarts(self):
        svc.record_start(self.conn, "wallapop-sniper", platform="WALLAPOP", now=self.now)
        svc.beat(self.conn, "wallapop-sniper", cooldown_s=600, now=self.now)
        self.assertEqual(self.state()["state"], "en_pausa")
        self.assertEqual(self.state(now=self.now + svc.STOPPED_S + 1)["state"], "detenido")
        for i in range(4):
            svc.record_start(self.conn, "relister-bot", now=self.now + i)
        s = self.state("relister-bot", now=self.now + 10)
        self.assertEqual((s["state"], s["starts_24h"]), ("ok", 4))
        self.assertIn("relister-bot: 4 arranques en 24 h", svc.report(self.conn, now=self.now + 10)["problems"])

    def test_beat_is_throttled(self):
        svc.record_start(self.conn, "outcome-tracker", now=self.now)
        changes = self.conn.total_changes
        for i in range(10):
            svc.beat(self.conn, "outcome-tracker", now=self.now + i)
        self.assertEqual(self.conn.total_changes, changes)
        svc.beat(self.conn, "outcome-tracker", now=self.now + svc.BEAT_EVERY_S + 1)
        self.assertGreater(self.conn.total_changes, changes)

    def test_observation_never_breaks_the_service(self):
        broken = mock.Mock()
        broken.execute.side_effect = sqlite3.OperationalError("database is locked")
        svc.record_round(broken, "wallapop-sniper", items=1, new=1)
        svc.beat(broken, "wallapop-sniper", force=True)
        svc.record_start(broken, "wallapop-sniper")

    def test_deferred_evaluations_recovered_and_expired(self):
        obs = evs.observe(self.conn, "WALLAPOP", "1", "Switch", 100.0, content_sig=evs.content_signature("Switch"))
        ev, _ = evs.begin(self.conn, obs, TARGET, "p1", drop_pct=15, drop_eur=10, now=self.now - 1000)
        ev.defer("ai_error")
        d = evs.decide(self.conn, obs, TARGET, now=self.now)
        self.assertTrue(d.was_deferred)
        ev2 = evs.start(self.conn, d, obs, TARGET, "p1", now=self.now)
        ev2.reject("prescreen", "no es una consola")
        obs2 = evs.observe(self.conn, "WALLAPOP", "2", "Switch", 100.0, content_sig=evs.content_signature("Switch"))
        ev3, _ = evs.begin(self.conn, obs2, TARGET, "p1", drop_pct=15, drop_eur=10, now=self.now)
        ev3.defer("budget")
        rep = ce.health_report(self.conn, now=self.now)
        self.assertEqual(rep["evaluations"]["recovered_24h"], 1)
        self.assertEqual(rep["evaluations"]["deferred"], {"budget": 1})
        text = svc.render(rep)
        for part in ("wallapop-sniper", "Avisos:", "CeX:", "Aplazados: 1"):
            self.assertIn(part, text)


if __name__ == "__main__":
    unittest.main()
