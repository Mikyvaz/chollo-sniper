"""5B.1: muestra de rechazados para la evaluación (apagada por defecto, sin red) y preparación del paquete."""
import _harness  # noqa: F401  (debe ir primero)
import io
import json
import os
import sqlite3
import tempfile
import unittest
import zipfile
from unittest import mock

from PIL import Image

import core_engine as ce
import evaluation_state as evs
from tools import review_pack as rp

URLS = ["https://cdn.wallapop.com/a.jpg", "https://cdn.wallapop.com/b.jpg"]
ON = {"eval_capture": {"enabled": True, "per_bucket": 2, "max_total": 3}}


def _jsonl(path):
    with open(path, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh]


class TestCapture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        evs._capture_state.clear()

    def ctx(self, item_id, radar="psp_consoles", config=ON, urls=URLS, title="Funda PSP 600123123"):
        return evs.capture_context(config, self.dir, "WALLAPOP", item_id, radar, title, "escribe a a@b.es", 10, urls)

    def path(self):
        return os.path.join(self.dir, "eval_capture.wallapop.jsonl")

    def test_off_by_default(self):
        for cfg in ({}, {"eval_capture": {}}, {"eval_capture": {"enabled": "true"}}, None):
            self.assertIsNone(self.ctx("1", config=cfg))
        self.assertNotIn("eval_capture", ce.load_config())

    def test_quota_dedup_stages_and_anonymization(self):
        self.assertTrue(evs.capture_rejected(self.ctx("1"), "vision"))
        self.assertFalse(evs.capture_rejected(self.ctx("1"), "prescreen"))                    # mismo anuncio
        self.assertFalse(evs.capture_rejected(self.ctx("2"), "stale"))                        # no informa
        self.assertFalse(evs.capture_rejected(self.ctx("2"), "filters", "price_out_of_range"))
        self.assertFalse(evs.capture_rejected(self.ctx("2", urls=[]), "vision"))              # sin fotos
        self.assertTrue(evs.capture_rejected(self.ctx("2"), "vision"))
        self.assertFalse(evs.capture_rejected(self.ctx("3"), "vision"))                       # tope del estrato
        self.assertTrue(evs.capture_rejected(self.ctx("3"), "filters", "accessory"))
        self.assertFalse(evs.capture_rejected(self.ctx("4", radar="ps_vita"), "vision"))      # tope total
        evs._capture_state.clear()                                                            # tras reiniciar
        self.assertFalse(evs.capture_rejected(self.ctx("5", radar="ps_vita"), "vision"))
        rows = _jsonl(self.path())
        self.assertEqual([r["item_id"] for r in rows], ["1", "2", "3"])
        self.assertNotIn("600123123", rows[0]["title"])
        self.assertNotIn("a@b.es", rows[0]["description"])

    def test_only_rejections_are_captured_by_the_evaluation(self):
        decision = evs.Decision.__new__(evs.Decision)
        decision.platform, decision.item_id = "WALLAPOP", "9"
        with mock.patch.object(evs, "finish", return_value=True):
            for verb, expected in (("approve", 0), ("reject", 1)):
                ev = evs.ItemEvaluation(None, decision, "o", {}, 10, "")
                ev.sample = self.ctx("9")
                if verb == "approve":
                    ev.approve()
                else:
                    ev.reject("vision")
                self.assertEqual(len(_jsonl(self.path())) if os.path.exists(self.path()) else 0, expected)

    def test_capture_failure_never_breaks_the_funnel(self):
        sample = self.ctx("1")
        sample["path"] = os.path.join(self.dir, "no", "existe.jsonl")
        self.assertFalse(evs.capture_rejected(sample, "vision"))


class TestReviewPack(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.db = os.path.join(self.dir, "s.db")
        conn = sqlite3.connect(self.db)
        ce.init_db(conn)
        conn.execute("INSERT INTO deals (deal_id, platform, item_id, radar_id, title, description, price, "
                     "image_urls_json, identified_model) VALUES ('WAL_secreto', 'WALLAPOP', 'secreto', 'psp_consoles',"
                     " 'PSP 3000 tel 600123123', 'accompagnÃ©e de juegos', 40, ?, 'PSP inventada por la IA')",
                     (json.dumps(URLS),))
        conn.commit()
        conn.close()
        self.sel = os.path.join(self.dir, "sel.json")
        self.out = os.path.join(self.dir, "pack")
        with open(self.sel, "w", encoding="utf-8") as fh:
            json.dump({"cases": [{"deal_id": "WAL_secreto", "stratum": "lote"}]}, fh)
        buf = io.BytesIO()
        exif = Image.Exif()
        exif[0x010F] = "camara-del-vendedor"
        Image.new("RGB", (2000, 1000), (10, 20, 30)).save(buf, format="JPEG", exif=exif)
        self.jpeg = buf.getvalue()
        self.calls = []

    def fetch(self, url):
        self.calls.append(url)
        return (self.jpeg, "") if url.endswith("a.jpg") else (None, "http_404")

    def build(self):
        args = mock.Mock(selection=self.sel, db=self.db, kits=self.dir, pause_dir=self.dir, out=self.out,
                         config=ce.CONFIG_PATH)
        return rp.build_vision(args, fetch=self.fetch, pause_s=0)

    def test_pack_is_anonymous_without_model_answers_and_resumable(self):
        inv = self.build()
        self.assertEqual((inv["casos"], inv["fotos"], inv["peticiones_de_descarga"]), (1, 1, 2))
        case = _jsonl(os.path.join(self.out, "casos_vision.jsonl"))[0]
        blob = json.dumps(case, ensure_ascii=False)
        for secret in ("secreto", "600123123", "https://", "inventada"):
            self.assertNotIn(secret, blob)
        self.assertIn("accompagnée", case["description"])
        self.assertEqual((case["radar_kind"], case["category"], case["human"]), ("console", "lote", None))
        with Image.open(os.path.join(self.out, case["photos"][0])) as im:
            self.assertEqual(max(im.size), rp.MAX_SIDE)
            self.assertEqual(dict(im.getexif()), {})
        self.build()
        self.assertEqual(len(self.calls), 2)  # ni repite lo descargado ni reintenta lo perdido
        dest = rp.main(["zip", "--out", self.out])
        with zipfile.ZipFile(dest) as z:
            names = z.namelist()
        self.assertIn("sniper_revision_5b1/visor.html", names)
        self.assertIn("sniper_revision_5b1/datos.js", names)
        self.assertFalse([n for n in names if "privado" in n or "descargas" in n])

    def test_paused_platform_is_not_requested(self):
        pause = os.path.join(self.dir, "http-pause-wallapop")
        open(pause, "w").close()
        os.utime(pause, (4102444800, 4102444800))
        inv = self.build()
        self.assertEqual((self.calls, inv["casos"]), ([], 0))

    def test_only_listed_image_hosts(self):
        for url in ("http://cdn.wallapop.com/a.jpg", "https://es.wallapop.com/item/1", "https://example.com/a.jpg"):
            self.assertEqual(rp.fetch_image(url), (None, "host_no_permitido"))

    def test_text_cases_keep_human_label_and_assistant_review_apart(self):
        sample = os.path.join(self.dir, "s.jsonl")
        rows = [{"stratum": "ambiguo", "ts": "t1", "radar_id": "psp_consoles", "title_anon": "A", "human_label": None,
                 "classifier": {"action": "ask_ai"}},
                {"stratum": "posible_perdida", "ts": "t2", "radar_id": "x", "title_anon": "B", "human_label": None,
                 "classifier": {"action": "reject"}}]
        pre = os.path.join(self.dir, "p.jsonl")
        with open(sample, "w", encoding="utf-8") as fh:
            fh.write("".join(json.dumps(r) + "\n" for r in rows))
        with open(pre, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(dict(rows[0], assistant_review={"nota": "x"})) + "\n")
        out = rp.main(["text", "--sample", sample, "--preanalysis", pre, "--out", self.out])
        self.assertEqual([r["title_anon"] for r in out], ["B", "A"])
        self.assertTrue(all(r["human_label"] is None for r in out))
        self.assertEqual(out[1]["assistant_review"], {"nota": "x"})


if __name__ == "__main__":
    unittest.main()
