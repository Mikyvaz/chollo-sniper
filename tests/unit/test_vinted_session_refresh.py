"""Renovación de la sesión de Vinted: el JWT de access_token_web caduca a las 24 h.

Con el token caducado, Vinted responde 307 → /session-refresh (HTTP 200, sin anuncios). Sin renovar la
sesión, el escáner quedaba ciego desde las 24 h de cada arranque (cortes del 20/11 y del 24/11).
"""
import _harness  # noqa: F401
import base64
import json
import tempfile
import unittest
from unittest import mock

import http_client
import vinted_sniper as vs

NOW = 1800000000
REFRESH_URL = "https://www.vinted.es/session-refresh?ref_url=%2Fcatalog%3Fsearch_text%3Drog"
PRODUCT = '{"items":[{"id":25,"title":"Consola","price":"12"}]}'


def jwt(exp):
    def part(obj):
        return base64.urlsafe_b64encode(json.dumps(obj).encode()).decode().rstrip("=")
    return f"{part({'alg': 'PS256'})}.{part({'exp': exp, 'iat': exp - 86400, 'scope': 'public'})}.firma"


def response(body="", url="https://www.vinted.es/catalog", status=200):
    return mock.Mock(text=body, url=url, status_code=status, headers={})


class VintedSessionRefreshTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.transport = http_client.VintedDocClient("vinted", directory.name)
        self.get = self.enterContext(mock.patch.object(http_client.standard_http.Session, "get"))
        self.enterContext(mock.patch.object(http_client.time, "time", return_value=NOW))

    def set_token(self, value):
        session = self.transport._session()
        session.cookies.set(http_client.VINTED_TOKEN_COOKIE, value, domain=".vinted.es", path="/")
        return session

    def test_redirect_to_session_refresh_retries_once_with_new_session(self):
        first = self.transport._session()
        self.get.side_effect = [response(url=REFRESH_URL), response(PRODUCT)]
        result = self.transport.get("https://www.vinted.es/catalog?search_text=rog")
        self.assertEqual(result.text, PRODUCT)
        self.assertEqual(self.get.call_count, 2)
        self.assertIsNot(self.transport._session(), first)
        self.assertEqual(self.transport.remaining_pause(), 0)

    def test_persistent_session_refresh_is_not_retried_again_and_counts_as_failure(self):
        self.get.return_value = response(url=REFRESH_URL)
        monitor = vs.AntiBanHealthMonitor("test")
        monitor.send_health_embed = mock.Mock()
        scanner = vs.VintedClient(health_monitor=monitor)
        scanner.session = self.transport
        with mock.patch.object(vs, "parser_tracker"):
            self.assertEqual(scanner.fetch_items("rog ally"), [])
        self.assertEqual(self.get.call_count, 2)
        self.assertEqual(scanner.catalog_outcome, "unexpected_destination")

    def test_expiring_token_opens_new_session_before_request(self):
        old = self.set_token(jwt(NOW + 60))
        self.get.return_value = response(PRODUCT)
        self.transport.get("https://www.vinted.es/catalog")
        self.assertIsNot(self.transport._session(), old)
        self.assertEqual(self.get.call_count, 1)

    def test_valid_or_unreadable_token_keeps_session(self):
        for value in (jwt(NOW + 3600), "no-es-un-jwt", "a.%%%.b"):
            with self.subTest(token=value):
                self.transport.reset_session()
                session = self.set_token(value)
                self.get.return_value = response(PRODUCT)
                self.transport.get("https://www.vinted.es/catalog")
                self.assertIs(self.transport._session(), session)

    def test_same_cookie_name_on_two_domains_does_not_raise(self):
        session = self.set_token(jwt(NOW + 3600))
        session.cookies.set(http_client.VINTED_TOKEN_COOKIE, jwt(NOW - 10), domain="www.vinted.es", path="/")
        self.get.return_value = response(PRODUCT)
        self.transport.get("https://www.vinted.es/catalog")
        self.assertIsNot(self.transport._session(), session)

    def test_shared_pause_is_respected_on_retry(self):
        def refresh_then_pause(*_a, **_k):
            self.transport.pause(3600)
            return response(url=REFRESH_URL)
        self.get.side_effect = refresh_then_pause
        result = self.transport.get("https://www.vinted.es/catalog")
        self.assertIsInstance(result, http_client.SharedPauseResponse)
        self.assertEqual(self.get.call_count, 1)

    def test_three_catalog_failures_also_drop_the_session(self):
        monitor = vs.AntiBanHealthMonitor("test")
        monitor.send_health_embed = mock.Mock()
        scanner = vs.VintedClient(health_monitor=monitor)
        scanner.session = self.transport
        first = self.transport._session()
        self.get.return_value = response("<html>?</html>")
        with mock.patch.object(vs, "parser_tracker"):
            for query in ("uno", "dos", "tres"):
                scanner.fetch_items(query)
        self.assertGreater(self.transport.remaining_pause(), 0)
        self.assertIsNot(self.transport._session(), first)

    def test_persistent_failure_alerts_once_per_streak_and_on_recovery(self):
        monitor = vs.AntiBanHealthMonitor("test")
        monitor.send_health_embed = mock.Mock()
        scanner = vs.VintedClient(health_monitor=monitor)
        scanner.session = self.transport
        clock = http_client.time.time
        self.get.return_value = response("<html>?</html>")
        with mock.patch.object(vs, "parser_tracker"):
            for _ in range(3):  # tres pausas seguidas de un fallo que no se arregla
                for query in ("uno", "dos", "tres"):
                    scanner.fetch_items(query)
                clock.return_value += self.transport.remaining_pause()
            self.assertEqual(monitor.send_health_embed.call_count, 1)
            self.get.return_value = response(PRODUCT)
            self.assertEqual([i["id"] for i in scanner.fetch_items("cuatro")], ["25"])
            self.assertEqual(monitor.send_health_embed.call_count, 2)
            self.assertIn("recuperado", monitor.send_health_embed.call_args[0][0])
            scanner.fetch_items("cinco")
            self.assertEqual(monitor.send_health_embed.call_count, 2)

    def test_production_clients_renew_vinted_session(self):
        self.assertIsInstance(http_client.vinted_doc_client, http_client.VintedDocClient)
        self.assertIs(vs.vinted_doc_client, http_client.vinted_doc_client)


if __name__ == "__main__":
    unittest.main()
