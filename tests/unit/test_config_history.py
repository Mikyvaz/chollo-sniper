"""S0.1: cada guardado de la configuración en vivo deja una versión con fecha y hash en CONFIG_HISTORY_DIR."""
import tests.unit._harness  # noqa: F401
import hashlib
import json
import os
import tempfile
import unittest
from unittest import mock

import core_engine as ce

CFG = {"targets": [{"id": "ps5", "name": "PS5", "max_price": 300}], "ai": {"pro_model_enabled": False}}


def versions(hist):
    return sorted(n for n in os.listdir(hist) if n.startswith("config_") and n.endswith(".json"))


class TestConfigHistory(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "config.json")
        self.hist = os.path.join(self.tmp.name, "config_history")

    def tearDown(self):
        self.tmp.cleanup()

    def test_each_save_leaves_a_version_equal_to_the_saved_file(self):
        with mock.patch.object(ce, "CONFIG_HISTORY_DIR", self.hist):
            ce.save_config(CFG, self.path)
        names = versions(self.hist)
        self.assertEqual(len(names), 1)
        with open(self.path, encoding="utf-8") as f:
            saved = f.read()
        with open(os.path.join(self.hist, names[0]), encoding="utf-8") as f:
            self.assertEqual(f.read(), saved)
        # El nombre lleva el hash del contenido: se puede cruzar con el config_hash de las alertas (S4.4)
        self.assertIn(hashlib.sha256(saved.encode("utf-8")).hexdigest()[:12], names[0])

    def test_two_saves_in_the_same_second_keep_two_versions(self):
        with mock.patch.object(ce, "CONFIG_HISTORY_DIR", self.hist):
            ce.save_config(CFG, self.path)
            cfg2 = json.loads(json.dumps(CFG))
            cfg2["targets"][0]["max_price"] = 280
            ce.save_config(cfg2, self.path)
        self.assertEqual(len(versions(self.hist)), 2)

    def test_disabled_by_default_in_development_and_tests(self):
        with mock.patch.object(ce, "CONFIG_HISTORY_DIR", ""):
            ce.save_config(CFG, self.path)
        self.assertFalse(os.path.exists(self.hist))
        with open(self.path, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["targets"][0]["max_price"], 300)

    def test_history_failure_never_blocks_the_save(self):
        blocker = os.path.join(self.tmp.name, "es_un_archivo")
        with open(blocker, "w") as f:
            f.write("x")
        with mock.patch.object(ce, "CONFIG_HISTORY_DIR", os.path.join(blocker, "hist")):
            ce.save_config(CFG, self.path)  # no lanza
        with open(self.path, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["targets"][0]["id"], "ps5")

    def test_old_versions_are_pruned(self):
        with mock.patch.object(ce, "CONFIG_HISTORY_DIR", self.hist), mock.patch.object(ce, "CONFIG_HISTORY_KEEP", 3):
            for price in range(100, 105):
                cfg = json.loads(json.dumps(CFG))
                cfg["targets"][0]["max_price"] = price
                ce.save_config(cfg, self.path)
        names = versions(self.hist)
        self.assertEqual(len(names), 3)
        with open(os.path.join(self.hist, names[-1]), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["targets"][0]["max_price"], 104)

    def test_history_dir_comes_from_the_environment(self):
        # En producción lo fija compose; vacío si no se define
        self.assertEqual(ce.CONFIG_HISTORY_DIR, os.environ.get("CONFIG_HISTORY_DIR", "").strip())


if __name__ == "__main__":
    unittest.main()
