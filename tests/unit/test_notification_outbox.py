"""4A.2: bandeja de salida persistente de avisos (transactional outbox). Toda la red está simulada."""
import _harness  # noqa: F401  (debe ir primero)

import io
import json
import multiprocessing
import os
import shutil
import sqlite3
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from unittest import mock

import requests as std_requests

import core_engine as ce
import evaluation_state as evs
import notification_outbox as ob

TARGET = {"id": "switch_std", "name": "Switch", "max_price": 130, "mode": "resale"}
TARGET_B = {"id": "switch_oled", "name": "OLED", "max_price": 130, "mode": "resale"}


def fresh_db(path):
    conn = sqlite3.connect(path, timeout=30)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    with mock.patch("core_engine.threading.Thread"), redirect_stdout(io.StringIO()):
        ce.init_db(conn)
    return conn


class FakeResp:
    def __init__(self, status, payload=None, headers=None):
        self.status_code = status
        self._payload = payload
        self.headers = headers or {}
        self.text = json.dumps(payload) if payload is not None else ""

    def json(self):
        if self._payload is None:
            raise ValueError("sin JSON")
        return self._payload


class FakeNet:
    """Discord y ntfy simulados: respuestas en cola por destino; registra cada petición."""

    def __init__(self, discord=None, ntfy=None):
        self.queues = {"discord": list(discord or []), "ntfy": list(ntfy or [])}
        self.calls = []

    def post(self, url, **kw):
        ch = "ntfy" if "ntfy.example" in url else "discord"
        self.calls.append((ch, url, kw.get("json")))
        q = self.queues[ch]
        r = q.pop(0) if q else FakeResp(200, {"id": f"{ch}-ok"})
        if isinstance(r, BaseException):
            raise r
        return r

    def count(self, ch):
        return sum(1 for c in self.calls if c[0] == ch)


def _alert_kwargs(conn, item_id="1", target=TARGET, **extra):
    kw = dict(conn=conn, platform="WALLAPOP", item_id=item_id, title="Switch OLED", description="como nueva",
              price=100.0, landed_cost=105.0, fees=5.0, target=target,
              ai_data={"deal_score": 9, "deal_type": "direct_chollo", "identified_model": "Switch OLED",
                       "deal_tier": 2},
              cex_data={"box_id": "X", "box_name": "Switch OLED", "cash": 200, "voucher": 220, "sell": 300},
              optimal_price=180.0, net_profit=60.0, item_url=f"https://es.wallapop.com/item/switch-{item_id}")
    kw.update(extra)
    return kw


def _begin(conn, item_id="1", target=TARGET, owner="p1"):
    obs = evs.observe(conn, "WALLAPOP", item_id, "Switch OLED", 100.0,
                      content_sig=evs.content_signature("Switch OLED", "como nueva"))
    ev, _d = evs.begin(conn, obs, target, owner, drop_pct=15, drop_eur=10)
    return ev


class OutboxBase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "o.db")
        self.conn = fresh_db(self.path)
        self.conn.execute("INSERT INTO market_seen_items (platform, item_id, title, price) VALUES "
                          "('WALLAPOP', 'seed', 's', 1)")
        self.conn.commit()
        self.net = FakeNet()
        self.reconcile = mock.Mock(return_value=None)
        patches = [
            mock.patch.object(ce, "BOT_TOKEN", "tok"), mock.patch.object(ce, "ALERTS_CHANNEL_ID", "555"),
            mock.patch.object(ce, "WEBHOOK_URL", ""), mock.patch.object(ce, "ALERT_USER_ID", ""),
            mock.patch.object(ce, "NTFY_TOPIC_URL", "https://ntfy.example/topic"),
            mock.patch.object(ce, "NTFY_TOKEN", ""),
            mock.patch.object(ce, "decide_alert_push", side_effect=lambda *a, **k: self.push),
            mock.patch.object(ce, "get_notification_policy", side_effect=lambda: dict(self.policy)),
            mock.patch.object(ce, "generate_multilingual_haggle_msg", return_value="hola"),
            mock.patch.object(ce.HTTP_SESSION, "post", side_effect=lambda url, **k: self.net.post(url, **k)),
            mock.patch.object(ce, "_ntfy_reconcile", side_effect=lambda *a, **k: self.reconcile(*a, **k)),
            mock.patch.object(ce.time, "sleep"),
        ]
        self.push = (True, "")
        self.policy = dict(ce.NOTIFICATION_DEFAULTS)
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.out = io.StringIO()
        self._redir = redirect_stdout(self.out)
        self._redir.__enter__()

    def tearDown(self):
        self._redir.__exit__(None, None, None)
        self.conn.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    def alert(self, item_id="1", target=TARGET, ev="auto", conn=None, **extra):
        conn = conn or self.conn
        if ev == "auto":
            ev = _begin(conn, item_id, target)
        res = {}
        ok = ce.send_discord_alert(**_alert_kwargs(conn, item_id, target, evaluation=ev, radar_id=target["id"],
                                                   owner="p1", result=res, **extra))
        return ok, res, ev

    def jobs(self, conn=None):
        conn = conn or self.conn
        cur = conn.execute("SELECT * FROM notification_outbox ORDER BY job_id")
        return {r["channel"]: r for r in (dict(zip([d[0] for d in cur.description], row)) for row in cur.fetchall())}

    def eval_status(self, item_id="1", radar="switch_std"):
        row = self.conn.execute("SELECT status, stage FROM radar_evaluations WHERE item_id = ? AND radar_id = ?",
                                (item_id, radar)).fetchone()
        return tuple(row) if row else None

    def drain(self, conn=None, now=None):
        conn = conn or self.conn
        return ob.run(conn, "drainer", ce._outbox_transports(), now=now, run_parallel=ce._outbox_parallel,
                      on_result=ce._outbox_on_result)


class HappyPathAndCompatTest(OutboxBase):
    def test_atomic_opportunity_decision_and_jobs_then_delivery(self):
        ok, res, _ev = self.alert()
        self.assertTrue(ok)
        self.assertEqual(res["status"], "delivered")
        jobs = self.jobs()
        self.assertEqual({k: v["status"] for k, v in jobs.items()}, {"discord": "delivered", "ntfy": "delivered"})
        self.assertEqual(self.eval_status(), ("evaluated", "alerted"))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM deals").fetchone()[0], 1)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM notification_claims").fetchone()[0], 1)
        ctx = json.loads(self.conn.execute("SELECT alert_context_json FROM deals").fetchone()[0])
        self.assertEqual(ctx["discord_message_id"], "discord-ok")  # lo usa outcome_tracker para editar
        self.assertEqual((self.net.count("discord"), self.net.count("ntfy")), (1, 1))
        # Discord por bot con nonce estable y enforce_nonce; el payload guardado no lleva secretos
        sent = [c[2] for c in self.net.calls if c[0] == "discord"][0]
        self.assertTrue(sent["enforce_nonce"])
        self.assertLessEqual(len(sent["nonce"]), 25)
        self.assertNotIn("tok", jobs["discord"]["payload_json"].replace("tokens", ""))

    def test_feedback_buttons_and_kit_folder_are_preserved(self):
        self.alert(kit_folder="kits/WAL_1")
        payload = json.loads(self.jobs()["discord"]["payload_json"])
        ids = [b.get("custom_id") for row in payload["bot"]["components"] for b in row["components"]]
        for prefix in ("deal:buy:", "deal:msg:", "deal:cex:", "deal:rate:", "deal:hide:"):
            self.assertTrue(any(str(i).startswith(prefix) for i in ids), prefix)
        self.assertEqual(self.conn.execute("SELECT kit_folder FROM deals").fetchone()[0], "kits/WAL_1")

    def test_silent_alert_has_no_ntfy_job_and_digest_mode_has_no_jobs(self):
        self.push = (False, "margen bajo")
        self.alert(item_id="1")
        self.assertEqual(set(self.jobs()), {"discord"})
        self.policy["silent_mode"] = "digest"
        ok, res, _ = self.alert(item_id="2")
        self.assertFalse(ok)
        self.assertEqual(res["status"], "digest")
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM notification_outbox WHERE item_id = '2'"
                                           ).fetchone()[0], 0)
        self.assertEqual(self.eval_status("2"), ("evaluated", "alerted"))
        # Va al resumen diario: guardada con push = 0
        import outcome_tracker
        outcome_tracker.ensure_outcome_tables(self.conn)
        rows = ce.get_daily_silent_digest_deals(self.conn)
        self.assertIn("WAL_2", [r["deal_id"] for r in rows])

    def test_flash_is_a_different_kind_and_is_deleted_before_the_final_alert(self):
        flash = {"via": "bot", "message_id": "f1", "silent": False}
        with mock.patch.object(ce, "_delete_flash_message") as delete:
            ok, res, _ = self.alert(flash_message=flash)
        self.assertTrue(ok)
        delete.assert_called_once_with(flash)
        # El flash no reclamó el aviso: la alerta final sale; su trabajo es de tipo «alert»
        self.assertEqual({j["kind"] for j in self.jobs().values()}, {"alert"})

    def test_two_radars_same_listing_single_opportunity_and_single_alert(self):
        self.alert(target=TARGET)
        ok, res, _ = self.alert(target=TARGET_B)
        self.assertFalse(ok)
        self.assertEqual(res["status"], "notified_elsewhere")
        self.assertEqual(self.eval_status(radar="switch_oled"), ("evaluated", "notified_elsewhere"))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM deals").fetchone()[0], 1)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM notification_outbox").fetchone()[0], 2)
        self.assertEqual(self.net.count("discord"), 1)

    def test_migration_never_resends_historical_alerts(self):
        self.conn.execute("DROP TABLE notification_outbox")
        self.conn.execute("INSERT INTO deals (deal_id, platform, item_id, title, price, status) VALUES "
                          "('WAL_old', 'WALLAPOP', 'old', 'x', 1, 'alerted')")
        self.conn.commit()
        with mock.patch("core_engine.threading.Thread"):
            ce.init_db(self.conn)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM notification_outbox").fetchone()[0], 0)
        self.assertEqual(ce.drain_notification_outbox(self.conn, force=True), {})
        self.assertEqual(self.net.calls, [])


class FailurePointsTest(OutboxBase):
    def test_failure_before_commit_leaves_nothing_and_returns_evaluation_to_pending(self):
        with mock.patch.object(ce, "save_alert_context", side_effect=RuntimeError("disco lleno")):
            ok, res, ev = self.alert()
        self.assertFalse(ok)
        self.assertEqual(res["status"], "lost")
        for table in ("deals", "notification_claims", "notification_outbox"):
            self.assertEqual(self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0, table)
        self.assertEqual(self.eval_status()[0], "pending")  # se reevalúa al volver a verlo, sin perderlo
        self.assertEqual(self.net.calls, [])
        # Y el siguiente intento funciona (la reclamación del aviso no quedó tomada)
        ok, res, _ = self.alert()
        self.assertTrue(ok)

    def test_failure_after_commit_before_dispatch_is_delivered_by_the_drain(self):
        with mock.patch.object(ce, "dispatch_notification_jobs", side_effect=SystemExit("caída")):
            with self.assertRaises(SystemExit):
                self.alert()
        self.assertEqual(self.eval_status(), ("evaluated", "alerted"))
        self.assertEqual({j["status"] for j in self.jobs().values()}, {"pending"})
        # Reinicio: conexión y proceso nuevos
        conn2 = sqlite3.connect(self.path, timeout=30)
        try:
            states = {j["channel"]: st for j, _r, st in self.drain(conn2)}
        finally:
            conn2.close()
        self.assertEqual(states, {"discord": "delivered", "ntfy": "delivered"})
        self.assertEqual((self.net.count("discord"), self.net.count("ntfy")), (1, 1))

    def test_crash_after_send_before_record_is_recovered_as_ambiguous_with_nonce(self):
        """El proceso envía a Discord y muere antes de registrar: tras la concesión se recupera; el reenvío por el bot
        lleva el mismo nonce (Discord devuelve el mismo mensaje, sin duplicar)."""
        with mock.patch.object(ce, "dispatch_notification_jobs", return_value={}):
            self.alert()
        t0 = time.time()
        jobs = ob.claim_due(self.conn, "muerto", now=t0, job_ids=[self.jobs()["discord"]["job_id"]])
        ce._outbox_discord_transport(jobs[0])  # se envía... y el proceso cae sin registrar
        later = t0 + ob.LEASE_S + 1  # concesión caducada, dentro de la ventana del nonce
        states = {j["channel"]: (st, j["ambiguous"]) for j, _r, st in self.drain(now=later)}
        self.assertEqual(states["discord"], ("delivered", 1))
        nonces = [c[2]["nonce"] for c in self.net.calls if c[0] == "discord"]
        self.assertEqual(len(nonces), 2)
        self.assertEqual(len(set(nonces)), 1)

    def test_abandoned_ntfy_send_is_reconciled_or_left_uncertain_without_resending(self):
        with mock.patch.object(ce, "dispatch_notification_jobs", return_value={}):
            self.alert(item_id="1")
            self.alert(item_id="2")
        t0 = time.time()
        ntfy_ids = [r[0] for r in self.conn.execute("SELECT job_id FROM notification_outbox WHERE channel = 'ntfy' "
                                                    "ORDER BY item_id")]
        for job in ob.claim_due(self.conn, "muerto", now=t0, job_ids=ntfy_ids):
            ce._outbox_ntfy_transport(job)
        sent_before = self.net.count("ntfy")
        self.reconcile.side_effect = lambda payload, since: "n-77" if payload["click"].endswith("switch-1") else None
        out = {j["item_id"]: (st, j.get("provider_ref")) for j, _r, st in self.drain(now=t0 + ob.LEASE_S + 1)
               if j["channel"] == "ntfy"}
        self.assertEqual(out["1"][0], "delivered")   # la caché del tema confirma la entrega
        self.assertEqual(out["2"][0], "uncertain")   # no comprobable: política explícita, sin reenvío
        self.assertEqual(self.net.count("ntfy"), sent_before)
        row = self.conn.execute("SELECT provider_ref FROM notification_outbox WHERE job_id = ?",
                                (ntfy_ids[0],)).fetchone()
        self.assertEqual(row[0], "n-77")


class ChannelIndependenceTest(OutboxBase):
    def test_discord_ok_ntfy_fails_then_only_ntfy_is_retried(self):
        self.net.queues["ntfy"] = [FakeResp(503), FakeResp(503)]  # 2 intentos en el acto (2 s de espera)
        ok, _res, _ = self.alert()
        self.assertTrue(ok)
        jobs = self.jobs()
        self.assertEqual((jobs["discord"]["status"], jobs["ntfy"]["status"]), ("delivered", "deferred"))
        states = {j["channel"]: st for j, _r, st in self.drain(now=jobs["ntfy"]["next_attempt_at"] + 1)}
        self.assertEqual(states, {"ntfy": "delivered"})
        self.assertEqual(self.net.count("discord"), 1)

    def test_ntfy_ok_discord_fails_then_only_discord_is_retried(self):
        self.net.queues["discord"] = [FakeResp(502), FakeResp(502)]
        ok, res, _ = self.alert()
        self.assertFalse(ok)
        self.assertEqual(res["status"], "queued")
        jobs = self.jobs()
        self.assertEqual((jobs["discord"]["status"], jobs["ntfy"]["status"]), ("deferred", "delivered"))
        self.assertEqual(self.eval_status(), ("evaluated", "alerted"))  # la oportunidad no se pierde
        states = {j["channel"]: st for j, _r, st in self.drain(now=jobs["discord"]["next_attempt_at"] + 1)}
        self.assertEqual(states, {"discord": "delivered"})
        self.assertEqual(self.net.count("ntfy"), 1)

    def test_discord_4xx_is_definitive_failure_but_opportunity_is_kept(self):
        self.net.queues["discord"] = [FakeResp(403, {"message": "Missing Access"})]
        ok, _res, _ = self.alert()
        self.assertFalse(ok)
        self.assertEqual(self.jobs()["discord"]["status"], "failed")
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM deals").fetchone()[0], 1)


class AmbiguityAndBackoffTest(OutboxBase):
    def test_timeout_via_webhook_resends_once_then_uncertain(self):
        with mock.patch.object(ce, "BOT_TOKEN", ""), \
                mock.patch.object(ce, "WEBHOOK_URL", "https://discord.com/api/webhooks/1/abc"):
            self.net.queues["discord"] = [TimeoutError("t"), TimeoutError("t"), TimeoutError("t")]
            self.alert()
            job = self.jobs()["discord"]
            self.assertEqual((job["status"], job["ambiguous"]), ("deferred", 1))
            out = self.drain(now=job["next_attempt_at"] + 1)
        self.assertEqual([st for j, _r, st in out if j["channel"] == "discord"], ["uncertain"])
        self.assertEqual(self.net.count("discord"), 2)  # un único reenvío por la política
        self.assertEqual(self.drain(now=time.time() + 3600), [])  # nada más

    def test_ntfy_timeout_without_reconciliation_is_uncertain_and_not_resent(self):
        self.net.queues["ntfy"] = [std_requests.exceptions.ReadTimeout("leído")]
        self.alert()
        self.assertEqual(self.jobs()["ntfy"]["status"], "uncertain")
        self.assertEqual(self.net.count("ntfy"), 1)

    def test_connect_timeout_is_not_ambiguous(self):
        self.net.queues["ntfy"] = [std_requests.exceptions.ConnectTimeout("sin conexión")] * 2
        self.alert()
        job = self.jobs()["ntfy"]
        self.assertEqual((job["status"], job["ambiguous"]), ("deferred", 0))

    def test_429_respects_retry_after(self):
        self.net.queues["discord"] = [FakeResp(429, {"retry_after": 40.0})]
        self.net.queues["ntfy"] = [FakeResp(429, headers={"Retry-After": "120"})]
        t0 = time.time()
        self.alert()
        jobs = self.jobs()
        self.assertEqual((jobs["discord"]["status"], jobs["ntfy"]["status"]), ("deferred", "deferred"))
        self.assertGreaterEqual(jobs["discord"]["next_attempt_at"], t0 + 40)
        self.assertGreaterEqual(jobs["ntfy"]["next_attempt_at"], t0 + 120)
        self.assertEqual(self.drain(now=t0 + 30), [])  # no antes de lo pedido
        states = {j["channel"]: st for j, _r, st in self.drain(now=t0 + 121)}
        self.assertEqual(states, {"discord": "delivered", "ntfy": "delivered"})

    def test_retry_after_restart(self):
        self.net.queues["discord"] = [FakeResp(500)] * 2
        self.alert()
        due = self.jobs()["discord"]["next_attempt_at"]
        conn2 = sqlite3.connect(self.path, timeout=30)
        try:
            out = self.drain(conn=conn2, now=due + 1)
        finally:
            conn2.close()
        self.assertEqual([st for j, _r, st in out], ["delivered"])

    def test_expiry_marks_failed_and_keeps_the_opportunity(self):
        self.net.queues["discord"] = [FakeResp(500)] * 3
        self.net.queues["ntfy"] = [FakeResp(500)] * 3
        self.alert()
        late = time.time() + ob.ALERT_TTL_S + 10
        self.net.queues["discord"] = [FakeResp(500)]
        self.net.queues["ntfy"] = [FakeResp(500)]
        states = {j["channel"]: st for j, _r, st in self.drain(now=late)}
        self.assertEqual(states, {"discord": "failed", "ntfy": "failed"})
        self.assertTrue(all("caducado" in j["last_error"] for j in self.jobs().values()))
        self.assertEqual(self.conn.execute("SELECT status FROM deals").fetchone()[0], "alerted")
        # La purga del mantenimiento también caduca lo que nadie llegó a intentar
        self.conn.execute("UPDATE notification_outbox SET status = 'pending', last_error = NULL")
        out = ob.run_maintenance(self.conn, now=late)
        self.assertEqual(out["outbox_expired"], 2)
        h = ob.health(self.conn, now=late)
        self.assertEqual((h["failed"], h["expired"]), (2, 2))

    def test_max_attempts(self):
        self.net.queues["discord"] = [FakeResp(500)] * 20
        self.alert()
        t = time.time()
        for _ in range(ob.MAX_ATTEMPTS):
            t += 1000  # > backoff máximo (900 s), < caducidad (6 h)
            self.drain(now=t)
        self.assertEqual(self.jobs()["discord"]["status"], "failed")
        self.assertIn("intentos agotados", self.jobs()["discord"]["last_error"])


def _notifier(path, barrier, results, idx):
    """Proceso independiente que aprueba el mismo anuncio con otro radar y lo intenta avisar."""
    conn = sqlite3.connect(path, timeout=30)
    conn.execute("PRAGMA busy_timeout=30000")
    target = {"id": f"radar_{idx}", "name": f"R{idx}", "max_price": 130, "mode": "resale"}
    obs = evs.observe(conn, "WALLAPOP", "1", "Switch OLED", 100.0,
                      content_sig=evs.content_signature("Switch OLED", "como nueva"))
    ev, _d = evs.begin(conn, obs, target, f"proc{idx}", drop_pct=15, drop_eur=10)
    res = {}
    with mock.patch.object(ce, "decide_alert_push", return_value=(True, "")), \
            mock.patch.object(ce, "dispatch_notification_jobs", return_value={}), \
            mock.patch.object(ce, "NTFY_TOPIC_URL", "https://ntfy.example/topic"), \
            redirect_stdout(io.StringIO()):
        barrier.wait()
        ce.send_discord_alert(**_alert_kwargs(conn, "1", target, evaluation=ev, radar_id=target["id"],
                                              owner=f"proc{idx}", result=res))
    results.put((idx, res.get("status")))
    conn.close()


def _drainer(path, barrier, log_path, idx):
    """Proceso independiente que vacía la bandeja con un transporte que anota cada envío."""
    conn = sqlite3.connect(path, timeout=30)
    conn.execute("PRAGMA busy_timeout=30000")

    def transport(job):
        with open(log_path, "a") as f:
            f.write(job["job_id"] + "\n")
        time.sleep(0.01)
        return ob.Result("delivered", provider_ref=f"p{idx}")

    barrier.wait()
    for _ in range(5):
        ob.run(conn, f"drainer{idx}", {"discord": transport, "ntfy": transport}, limit=50)
    conn.close()


class MultiProcessTest(OutboxBase):
    def test_processes_notifying_the_same_opportunity_create_one_set_of_jobs(self):
        ctx = multiprocessing.get_context("fork")
        n = 6
        barrier, results = ctx.Barrier(n), ctx.Queue()
        procs = [ctx.Process(target=_notifier, args=(self.path, barrier, results, i)) for i in range(n)]
        for p in procs:
            p.start()
        for p in procs:
            p.join(60)
        statuses = sorted(results.get(timeout=5)[1] for _ in range(n))
        self.assertEqual(statuses.count("queued"), 1, statuses)
        self.assertEqual(statuses.count("notified_elsewhere"), n - 1, statuses)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM deals").fetchone()[0], 1)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM notification_outbox").fetchone()[0], 2)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM radar_evaluations WHERE status = 'evaluated'"
                                           ).fetchone()[0], n)

    def test_concurrent_drainers_send_each_job_once(self):
        now = time.time()
        jobs = [dict(job_id=ob.job_id("alert", "WALLAPOP", i, ch, now), channel=ch, platform="WALLAPOP",
                     item_id=str(i), payload={"i": i}) for i in range(20) for ch in ("discord", "ntfy")]
        with ob.atomic(self.conn) as tx:
            ob.enqueue(tx, jobs, now=now)
        log_path = os.path.join(self.dir, "sent.log")
        ctx = multiprocessing.get_context("fork")
        n = 5
        barrier = ctx.Barrier(n)
        procs = [ctx.Process(target=_drainer, args=(self.path, barrier, log_path, i)) for i in range(n)]
        for p in procs:
            p.start()
        for p in procs:
            p.join(60)
        with open(log_path) as f:
            sent = [line.strip() for line in f if line.strip()]
        self.assertEqual(len(sent), 40)
        self.assertEqual(len(set(sent)), 40)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM notification_outbox WHERE status = 'delivered'"
                                           ).fetchone()[0], 40)


if __name__ == "__main__":
    unittest.main()
