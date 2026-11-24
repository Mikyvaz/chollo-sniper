import _harness  # noqa: F401
import json
import tempfile
import unittest
from unittest import mock

import http_client
import vinted_sniper as vs


def response(body, url="https://www.vinted.es/catalog", status=200):
    return mock.Mock(text=body, url=url, status_code=status, headers={})


class CatalogHealthTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.transport = http_client.MarketplaceClient("vinted", directory.name)
        self.monitor = vs.AntiBanHealthMonitor("test")
        self.client = vs.VintedClient(health_monitor=self.monitor)
        self.client.session = self.transport
        self.get = self.enterContext(mock.patch.object(http_client.standard_http.Session, "get"))
        self.tracker = self.enterContext(mock.patch.object(vs, "parser_tracker"))

    def test_unreadable_pages_open_shared_pause_and_resume_at_expiry(self):
        product = '{"items":[{"id":25,"title":"Consola","price":"12"}]}'
        self.get.side_effect = [response('{"filters":{"items":[]}}')] * 3 + [response(product)]
        with mock.patch.object(http_client.time, "time", return_value=1800000000) as clock:
            for query in ("uno", "dos", "tres"):
                self.assertEqual(self.client.fetch_items(query), [])
                self.assertEqual(self.client.catalog_outcome, "unrecognized")
                self.assertEqual(self.client.catalog_http_status, 200)
            self.assertGreater(self.transport.remaining_pause(), 0)
            new_client = vs.VintedClient(health_monitor=vs.AntiBanHealthMonitor("reinicio"))
            new_client.session = http_client.MarketplaceClient("vinted", self.transport.pause_file.parent)
            self.assertEqual(new_client.fetch_items("cuatro"), [])
            self.assertEqual(new_client.catalog_outcome, "paused")
            self.assertIsNone(new_client.catalog_http_status)
            self.assertEqual(self.get.call_count, 3)
            clock.return_value += self.transport.remaining_pause()
            self.assertEqual([i["id"] for i in new_client.fetch_items("cinco")], ["25"])
            self.assertEqual(new_client.catalog_outcome, "items")

    def test_verified_empty_breaks_failure_streak_in_plain_and_embedded_catalog(self):
        payload = '{"items":{"items":[], "pagination":{"currentPage":1}}}'
        rsc = "<script>self.__next_f.push([1," + json.dumps(payload) + "])</script>"
        self.get.side_effect = map(response, ["<html>?</html>", payload, "<html>?</html>", rsc])
        for outcome in ("unrecognized", "empty", "unrecognized", "empty"):
            self.assertEqual(self.client.fetch_items("uno"), [])
            self.assertEqual(self.client.catalog_outcome, outcome)
        self.assertEqual(self.transport.remaining_pause(), 0)

    def test_unexpected_destination_with_items_is_not_a_successful_catalog(self):
        self.get.return_value = response('{"items":[{"id":25,"title":"Otra página","price":12}]}',
                                         "https://www.vinted.es/member/signup")
        self.assertEqual(self.client.fetch_items("uno"), [])
        self.assertEqual(self.client.catalog_outcome, "unexpected_destination")
        self.tracker.record_success.assert_not_called()

    def test_empty_items_with_error_or_unread_products_is_not_confirmed_empty(self):
        for state, expected in (
            ({"items": [], "uiState": "ERROR"}, "catalog_error"),
            ({"items": [], "error": {"code": 17}}, "catalog_error"),
            ({"items": [], "pagination": {"total_entries": 23}}, "unreadable_items"),
            ({"items": [], "pagination": {"total_entries": 0}, "uiState": "SUCCESS"}, "empty"),
        ):
            payload = json.dumps({"filters": {"items": []}, "items": state})
            for body in (payload, "<script>self.__next_f.push([1," + json.dumps(payload) + "])</script>"):
                with self.subTest(state=state, embedded=body.startswith("<")):
                    self.assertEqual(vs._empty_catalog_outcome(body), expected)

    def test_empty_catalog_clears_query_errors_and_keeps_platform_empty_rounds(self):
        tracker = vs.ParserHealthTracker("vinted")
        tracker.record_platform_empty("VINTED")
        tracker.record_empty("VINTED", "uno")
        tracker.record_success("VINTED", "uno", 0)
        self.assertEqual(tracker.platform_empty_rounds["VINTED"], 1)
        self.assertEqual(tracker.consecutive_empty[("VINTED", "uno")], 0)

    def test_transport_error_and_http_error_have_distinct_metrics(self):
        self.get.side_effect = [TimeoutError(), response("", status=500)]
        self.assertEqual(self.client.fetch_items("uno"), [])
        self.assertEqual((self.client.catalog_outcome, self.client.catalog_http_status), ("request_error", None))
        self.assertEqual(self.client.fetch_items("dos"), [])
        self.assertEqual((self.client.catalog_outcome, self.client.catalog_http_status), ("http_error", 500))
