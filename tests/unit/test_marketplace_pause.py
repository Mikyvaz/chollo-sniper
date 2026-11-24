import tempfile
import unittest
from email.utils import formatdate
from unittest import mock

import _harness  # noqa: F401
import http_client
import vinted_sniper


class MarketplacePauseTests(unittest.TestCase):
    def test_vinted_repeated_denial_survives_restart_and_local_wait_is_not_a_denial(self):
        now = 1800000000
        deny = mock.Mock(status_code=403, headers={})
        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.object(http_client.time, "time", return_value=now) as clock, \
                mock.patch.object(http_client.standard_http.Session, "get", return_value=deny) as get:
            def client():
                monitor = vinted_sniper.AntiBanHealthMonitor("test")
                monitor.send_health_embed = mock.Mock()
                scanner = vinted_sniper.VintedClient(health_monitor=monitor)
                scanner.session = http_client.MarketplaceClient("vinted", directory)
                return scanner

            scanner = client()
            self.assertIsNone(scanner.fetch_item_details("https://example.test/items/1"))
            self.assertEqual(scanner.remaining_pause(), 420)
            clock.return_value += 420
            self.assertIsNone(scanner.fetch_item_details("https://example.test/items/1"))
            restarted = client()
            self.assertEqual(restarted.remaining_pause(), 900)
            clock.return_value += 899
            self.assertTrue(restarted.is_in_cooldown())
            synthetic = restarted.session.get("https://example.test/items/2")
            self.assertIsInstance(synthetic, http_client.SharedPauseResponse)
            self.assertTrue(restarted._blocked(synthetic, synthetic.url))
            self.assertEqual(restarted.health_monitor.consecutive_blocks, 0)
            self.assertEqual(restarted.remaining_pause(), 1)
            self.assertEqual(get.call_count, 2)
            clock.return_value += 1
            self.assertFalse(restarted.is_in_cooldown())

    def test_vinted_main_waits_with_heartbeat_during_tracker_pause(self):
        import sqlite3
        from contextlib import closing
        import core_engine

        with tempfile.TemporaryDirectory() as directory, closing(sqlite3.connect(":memory:")) as conn:
            core_engine.init_db(conn)
            http_client.MarketplaceClient("vinted", directory).pause(3600)
            with mock.patch.object(vinted_sniper, "vinted_doc_client",
                                   http_client.MarketplaceClient("vinted", directory)), \
                    mock.patch.object(vinted_sniper, "init_db", return_value=conn), \
                    mock.patch.object(vinted_sniper, "send_startup_ping"), \
                    mock.patch.object(vinted_sniper, "set_platform_bucket"), \
                    mock.patch.object(vinted_sniper.QueryScheduler, "from_config") as scheduler, \
                    mock.patch.object(vinted_sniper, "sleep_with_heartbeat", side_effect=StopIteration) as sleep:
                scheduler.return_value.reload_if_changed.return_value = False
                with self.assertRaises(StopIteration):
                    vinted_sniper.main()
                sleep.assert_called_once_with(vinted_sniper.SCAN_INTERVAL)
                scheduler.return_value.next.assert_not_called()

    def test_secondary_stores_make_one_request_on_denial(self):
        import core_engine
        import multi_sniper

        for store in multi_sniper.STORE_PIPELINE:
            platform = store["platform"]
            with self.subTest(store=platform), tempfile.TemporaryDirectory() as directory:
                client = http_client.MarketplaceClient(platform, directory)
                denial = mock.Mock(status_code=403, headers={"Retry-After": "3600"})
                with mock.patch.dict(http_client.secondary_clients, {platform: client}), \
                        mock.patch.object(core_engine, "_pace_milanuncios"), \
                        mock.patch.object(http_client.standard_http.Session, "get", return_value=denial) as get:
                    target = {"keywords": "gtx 1660", "multi_keywords": ["gtx 1660", "rtx 2060"],
                              "min_price": 10, "max_price": 95}
                    _, batches, error = multi_sniper.fetch_store_for_target(store, target)
                    self.assertIsInstance(error, core_engine.WafBlockedError)
                    self.assertEqual(batches, [])
                    self.assertEqual(client.get("https://example.test/photo").status_code, 429)
                    get.assert_called_once()

    def test_cex_post_respects_retry_after(self):
        with tempfile.TemporaryDirectory() as directory:
            client = http_client.MarketplaceClient("cex", directory)
            with mock.patch.object(http_client.standard_http.Session, "post",
                                   return_value=mock.Mock(status_code=503, headers={"Retry-After": "900"})) as post:
                self.assertEqual(client.post("https://example.test/query").status_code, 503)
                self.assertEqual(client.post("https://example.test/query").status_code, 429)
                post.assert_called_once()

    def test_denial_pauses_other_clients_until_server_deadline(self):
        for status in (401, 403, 405, 429, 503):
            with self.subTest(status=status), tempfile.TemporaryDirectory() as directory:
                now = 1800000000
                deadline = now + 86400
                blocked = mock.Mock(status_code=status, headers={"Retry-After": formatdate(deadline, usegmt=True)})
                ok = mock.Mock(status_code=200)
                with mock.patch.object(http_client.time, "time", return_value=now) as clock, \
                        mock.patch.object(http_client.standard_http.Session, "get", side_effect=[blocked, ok, ok]) as get:
                    client = http_client.MarketplaceClient("vinted", directory)
                    self.assertIs(client.get("https://example.test/catalog"), blocked)
                    tracker = http_client.MarketplaceClient("vinted", directory)
                    self.assertEqual(tracker.get("https://example.test/items/1").headers["Retry-After"], "86400")
                    self.assertIs(http_client.MarketplaceClient("wallapop", directory).get("https://example.test/"), ok)
                    clock.return_value = deadline - 1
                    self.assertEqual(client.get("https://example.test/member/1").status_code, 429)
                    self.assertEqual(get.call_count, 2)
                    clock.return_value = deadline
                    self.assertIs(tracker.get("https://example.test/items/1"), ok)

    def test_vinted_does_not_retry_a_denied_catalog_request(self):
        monitor = mock.Mock()
        monitor.is_in_cooldown.side_effect = [False, True]
        client = vinted_sniper.VintedClient(health_monitor=monitor)
        client.session = mock.Mock()
        client.session.get.return_value = mock.Mock(status_code=403, headers={"Retry-After": "1800"})
        self.assertEqual(client.fetch_items("gtx 1660"), [])
        self.assertEqual(client.fetch_items("rtx 2060"), [])
        client.session.get.assert_called_once()
        self.assertEqual(monitor.handle_http_response.call_args.kwargs["retry_after"], "1800")
