import tests.unit._harness  # noqa: F401
import sqlite3
import unittest
from unittest.mock import patch


class FakeHttpResponse:
    def __init__(self, status_code=200, text="", json_data=None):
        self.status_code = status_code
        self.text = text
        self._json = json_data or {}
        self.headers = {}

    def json(self):
        return self._json


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        self.headers = {}

    def get(self, url, **kw):
        self.calls.append(url)
        if not self.responses:
            return FakeHttpResponse(500, "")
        nxt = self.responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


class TestVintedDetails(unittest.TestCase):
    def setUp(self):
        import core_engine
        import fraud_signals
        self.conn = sqlite3.connect(":memory:")
        core_engine.init_db(self.conn)
        fraud_signals._SELLER_PROFILE_CACHE.clear()

    def tearDown(self):
        self.conn.close()

    def test_catalog_reads_later_items_array_and_brackets_in_title(self):
        import json
        import vinted_sniper as vs

        title = 'Consola ] edición "OLED"'
        catalog = {"filters": {"items": []}, "catalog": {"items": [
            {"id": "filter"}, {"productItem": {"id": 12, "title": "agotado", "price": "?"}},
            {"productItem": {"id": 123, "title": title, "price": {"amount": "40"}}}
        ]}}
        payload = json.dumps(catalog, separators=(",", ":"), ensure_ascii=False)
        for page in (payload, "<script>self.__next_f.push([1," + json.dumps(payload) + "])</script>"):
            with self.subTest(page=page[:25]), patch.object(vs, "parser_tracker"):
                client = vs.VintedClient()
                client.session = FakeSession([FakeHttpResponse(text=page)])
                items = client._fetch_items_catalog_fallback("consola", 0, 50)
                self.assertEqual([(i["id"], i["title"]) for i in items], [("123", title)])

    def test_item_photos_exclude_seller_avatar_and_other_listings(self):
        import json
        import vinted_sniper as vs

        cdn = "https://images1.vinted.net/t/{}/f800/1.webp?s=abc"
        first, second, avatar, other = (cdn.format(n) for n in ("01_a", "02_b", "04_avatar", "05_otro"))
        data = json.dumps({"other": {"item_id": "999", "photos": [{"url": other}]},
                           "gallery": {"item_id": "123", "photos": [{"url": second, "is_main": False},
                                                                    {"url": first, "is_main": True}]},
                           "seller": {"item_id": "123", "photo": {"url": avatar}}}, separators=(",", ":"))
        cut = data.index('"photos":[{"url":"' + second) + 30  # la lista queda partida entre dos trozos
        page = f'<link rel="preload" href="{first}"/><link rel="preload" href="{avatar}"/>' + "".join(
            "<script>self.__next_f.push([1," + json.dumps(part) + "])</script>" for part in (data[:cut], data[cut:]))
        url = "https://www.vinted.es/items/123-consola?ref=x"
        self.assertEqual(vs.parse_vinted_item_photos(page, url), [first, second])

        client = vs.VintedClient.__new__(vs.VintedClient)
        client.health_monitor = vs.AntiBanHealthMonitor("TEST_VINTED_PHOTOS")
        client.session = FakeSession([FakeHttpResponse(200, page)])
        self.assertEqual(client.fetch_item_details(url)[1], [first, second])

    def test_item_photos_fall_back_to_gallery_images_and_never_to_every_image(self):
        import vinted_sniper as vs

        cdn = "https://images1.vinted.net/t/{}/f800/1.webp?s=a&amp;b=1"
        gallery = f'<img src="{cdn.format("01_a")}" alt="x" data-testid="item-photo-1--img"/>'
        avatar = f'<link rel="preload" href="{cdn.format("04_avatar")}"/><img src="{cdn.format("04_avatar")}"/>'
        url = "https://www.vinted.es/items/123"
        self.assertEqual(vs.parse_vinted_item_photos(avatar + gallery, url),
                         ["https://images1.vinted.net/t/01_a/f800/1.webp?s=a&b=1"])
        self.assertEqual(vs.parse_vinted_item_photos(avatar, url), [])  # quien llama usa las del catálogo
        self.assertEqual(vs.parse_vinted_item_photos("", ""), [])

    def test_item_description_keeps_accents_and_international_characters(self):
        import json
        import vinted_sniper as vs

        url = "https://www.vinted.es/items/123-consola"
        samples = [
            "Très bon état, boîte d'origine. Envío rápido: añado el cargador (Nº 2) por 5 €",
            "Funzionante, però è usata; São Paulo MAÇÃ, Grüße, źródło, Ελληνικά, Привет, ゲーム 🎮",
            'Comillas "dobles", barra \\ y\nsalto de línea; literal \\u00e9 escrito por el vendedor',
        ]
        for text in samples:
            # ensure_ascii=False: UTF-8 ya correcto en la página. True: los mismos caracteres como \uXXXX.
            for ascii_data, ascii_chunk in ((False, False), (True, False), (False, True), (True, True)):
                data = json.dumps({"other": {"description": "Otro anuncio parecido, más largo que diez", "item_id": "999"},
                                   "own": {"description": text, "is_expanded": False, "item_id": "123"}},
                                  separators=(",", ":"), ensure_ascii=ascii_data)
                page = "<script>self.__next_f.push([1," + json.dumps(data, ensure_ascii=ascii_chunk) + "])</script>"
                with self.subTest(text=text[:20], data=ascii_data, chunk=ascii_chunk):
                    self.assertEqual(vs.parse_vinted_item_description(page, url), text)

        client = vs.VintedClient.__new__(vs.VintedClient)
        client.health_monitor = vs.AntiBanHealthMonitor("TEST_VINTED_DESC")
        client.session = FakeSession([FakeHttpResponse(200, '<meta name="description" content="Très bon"/>' + page)])
        self.assertEqual(client.fetch_item_details(url)[0], samples[-1])
        # Sin datos embebidos (o solo una referencia) queda la descripción de la cabecera
        self.assertEqual(vs.parse_vinted_item_description('<meta name="description" content="x"/>', url), "")
        ref = "<script>self.__next_f.push([1," + json.dumps('{"description":"$2b","item_id":"123"}') + "])</script>"
        client.session = FakeSession([FakeHttpResponse(200, '<meta name="description" content="Très bon état"/>' + ref)])
        self.assertEqual(client.fetch_item_details(url)[0], "Très bon état")

    def test_fetch_item_details_returns_none_on_403_429_timeout_and_cooldown(self):
        import vinted_sniper

        client = vinted_sniper.VintedClient.__new__(vinted_sniper.VintedClient)
        client.proxies = None
        client.health_monitor = vinted_sniper.AntiBanHealthMonitor("TEST_VINTED")
        client.consecutive_empty = 0
        client.session_epoch = 0

        # 1) 403 -> None
        client.session = FakeSession([FakeHttpResponse(403, "Forbidden")])
        self.assertIsNone(client.fetch_item_details("https://www.vinted.es/items/1001"))

        # Clear cooldown triggered by 403 to test 500 and timeout
        client.health_monitor.cooldown_until = 0
        client.session = FakeSession([FakeHttpResponse(500, "Server Error")])
        self.assertIsNone(client.fetch_item_details("https://www.vinted.es/items/1002"))

        client.session = FakeSession([TimeoutError("timed out")])
        self.assertIsNone(client.fetch_item_details("https://www.vinted.es/items/1003"))

        # Cooldown active -> None without calling session.get
        client.health_monitor.cooldown_until = 9999999999.0
        sess_cd = FakeSession([FakeHttpResponse(200, "<html></html>")])
        client.session = sess_cd
        self.assertIsNone(client.fetch_item_details("https://www.vinted.es/items/1004"))
        self.assertEqual(len(sess_cd.calls), 0)

    def test_retry_then_evaluate_and_skip_after_retries_exhausted(self):
        import vinted_sniper
        from core_engine import check_item_seen_or_dropped

        client = vinted_sniper.VintedClient.__new__(vinted_sniper.VintedClient)
        client.proxies = None
        client.health_monitor = vinted_sniper.AntiBanHealthMonitor("TEST_VINTED_LOOP")
        client.consecutive_empty = 0
        client.session_epoch = 0

        html_ok = (
            '<html><head><meta name="description" content="Consola Nintendo Switch OLED completa con caja y dock"/></head>'
            '<body><span data-testid="profile-username">vendedor_top</span>'
            '"user":{"id":555111},"feedback_count":25,"feedback_reputation":0.98'
            '<div itemProp="upload_date"><span>hace 5 minutos</span></div>'
            '</body></html>'
        )

        # Item A: 403 on pass 1, 200 on pass 2
        details_fail = {"vin_a": 2}
        item_a = {"id": "vin_a", "title": "Nintendo Switch OLED", "price": 140.0, "url": "https://www.vinted.es/items/1"}

        client.session = FakeSession([FakeHttpResponse(403, "Forbidden")])
        res1 = client.fetch_item_details(item_a["url"])
        self.assertIsNone(res1)
        ok1 = vinted_sniper.handle_vinted_details_result(
            self.conn, item_a["id"], item_a["title"], item_a["price"], res1, details_fail,
            platform_paused=client.is_in_cooldown()
        )
        self.assertFalse(ok1)
        self.assertEqual(details_fail.get("vin_a"), 2)
        seen1, _ = check_item_seen_or_dropped(self.conn, "VINTED", "vin_a", 140.0)
        self.assertFalse(seen1, "A platform denial must not exhaust the item's two previous failures")

        # Pass 2: 200 OK -> proceeds
        client.health_monitor.cooldown_until = 0
        client.session = FakeSession([FakeHttpResponse(200, html_ok)])
        res2 = client.fetch_item_details(item_a["url"])
        self.assertIsNotNone(res2)
        ok2 = vinted_sniper.handle_vinted_details_result(
            self.conn, item_a["id"], item_a["title"], item_a["price"], res2, details_fail
        )
        self.assertTrue(ok2)
        self.assertNotIn("vin_a", details_fail)

        # Item B: fails 3 times (initial + 2 retries) -> marked seen and emits item_skipped
        item_b = {"id": "vin_b", "title": "Nintendo Switch Lite", "price": 75.0, "url": "https://www.vinted.es/items/2"}
        metrics = []
        with patch.object(vinted_sniper, "log_metric", side_effect=lambda *a, **kw: metrics.append((a, kw))):
            for attempt in (1, 2):
                ok = vinted_sniper.handle_vinted_details_result(
                    self.conn, item_b["id"], item_b["title"], item_b["price"], None, details_fail
                )
                self.assertFalse(ok)
                seen, _ = check_item_seen_or_dropped(self.conn, "VINTED", "vin_b", 75.0)
                self.assertFalse(seen, f"Item must NOT be marked seen on attempt {attempt}")
                self.assertEqual(len(metrics), 0)

            # 3rd failure (after 2 retries) -> marked seen + metric emitted
            ok3 = vinted_sniper.handle_vinted_details_result(
                self.conn, item_b["id"], item_b["title"], item_b["price"], None, details_fail
            )
            self.assertFalse(ok3)
            seen3, _ = check_item_seen_or_dropped(self.conn, "VINTED", "vin_b", 75.0)
            self.assertTrue(seen3, "Item MUST be marked seen after exhausting retries")
            self.assertEqual(len(metrics), 1)
            args, kwargs = metrics[0]
            self.assertEqual(args[0], "item_skipped")
            self.assertEqual(kwargs.get("reason"), "details_unavailable")
            self.assertEqual(kwargs.get("item_id"), "vin_b")

    def test_cooldown_stops_fetching_more_details_in_batch(self):
        import vinted_sniper
        from core_engine import check_item_seen_or_dropped

        client = vinted_sniper.VintedClient.__new__(vinted_sniper.VintedClient)
        client.proxies = None
        client.health_monitor = vinted_sniper.AntiBanHealthMonitor("TEST_VINTED_CD")
        client.consecutive_empty = 0
        client.session_epoch = 0

        # 1st item triggers 403 -> cooldown; 2nd and 3rd items must NOT be requested
        sess = FakeSession([
            FakeHttpResponse(403, "Forbidden"),
            FakeHttpResponse(200, "<html>should not be fetched</html>"),
            FakeHttpResponse(200, "<html>should not be fetched</html>"),
        ])
        client.session = sess
        items = [
            {"id": "i1", "title": "Nintendo Switch OLED 1", "price": 130.0, "url": "https://www.vinted.es/items/10"},
            {"id": "i2", "title": "Nintendo Switch OLED 2", "price": 135.0, "url": "https://www.vinted.es/items/11"},
            {"id": "i3", "title": "Nintendo Switch OLED 3", "price": 140.0, "url": "https://www.vinted.es/items/12"},
        ]
        details_fail = {}
        evaluated = []
        for it in items:
            if client.is_in_cooldown():
                break
            res = client.fetch_item_details(it["url"])
            if not vinted_sniper.handle_vinted_details_result(
                self.conn, it["id"], it["title"], it["price"], res, details_fail,
                platform_paused=client.is_in_cooldown()
            ):
                if client.is_in_cooldown():
                    break
                continue
            evaluated.append(it["id"])

        self.assertEqual(len(sess.calls), 1, "Must stop requesting item fichas as soon as cooldown starts")
        self.assertEqual(evaluated, [])
        self.assertEqual(details_fail, {})
        for iid in ("i1", "i2", "i3"):
            seen, _ = check_item_seen_or_dropped(self.conn, "VINTED", iid, 130.0)
            self.assertFalse(seen)

    def test_vinted_seller_enrichment_skips_api_when_ficha_has_10_plus_reviews(self):
        import fraud_signals

        sess = FakeSession([FakeHttpResponse(200, "{}")])
        item = {
            "platform": "VINTED",
            "seller": {
                "id": "vinted_user_10plus",
                "name": "vendedor_fiable",
                "sales": 15,
                "rating": 4.9,
                "age_days": None,
            },
        }
        prof = fraud_signals.enrich_seller_profile(item, http_session=sess, platform="VINTED")
        self.assertEqual(len(sess.calls), 0, "Should not call /api/v2/users/{id} when reviews >= 10 and rating present")
        self.assertEqual(prof["seller_reviews_count"], 15)
        self.assertAlmostEqual(prof["seller_rating"], 4.9)

        # Also test with feedback_count / feedback_reputation keys when sales/rating are None
        fraud_signals._SELLER_PROFILE_CACHE.clear()
        item2 = {
            "platform": "VINTED",
            "seller": {
                "id": "vinted_user_fb_keys",
                "name": "vendedor_fb",
                "sales": None,
                "rating": None,
                "feedback_count": 12,
                "feedback_reputation": 0.96,
                "age_days": None,
            },
        }
        prof2 = fraud_signals.enrich_seller_profile(item2, http_session=sess, platform="VINTED")
        self.assertEqual(len(sess.calls), 0, "Should not call /api/v2/users/{id} when feedback_count >= 10 and feedback_reputation present")
        self.assertEqual(prof2["seller_reviews_count"], 12)
        self.assertAlmostEqual(prof2["seller_rating"], 4.8)


if __name__ == "__main__":
    unittest.main()
