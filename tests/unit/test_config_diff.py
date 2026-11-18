"""S0.1: tools/config_diff.py compara la configuración del repositorio con la de producción y la aplica de forma explícita."""
import tests.unit._harness  # noqa: F401
import contextlib
import io
import json
import os
import tempfile
import unittest

from tools import config_diff as cd

BASE = {
    "ai": {"pro_model_enabled": False, "image_max_dim": 384},
    "targets": [
        {"id": "ps5", "name": "PS5", "max_price": 300, "enabled": True},
        {"id": "deck", "name": "Steam Deck", "max_price": 250, "enabled": True},
    ],
}


def write(path, cfg):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


def run_main(args):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        rc = cd.main(args)
    return rc, out.getvalue()


class TestConfigDiff(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = os.path.join(self.tmp.name, "repo_config.json")
        self.live = os.path.join(self.tmp.name, "data", "config.json")
        self.hist = os.path.join(self.tmp.name, "data", "config_history")
        os.makedirs(os.path.dirname(self.live))
        write(self.repo, BASE)
        write(self.live, BASE)
        self.args = ["--repo", self.repo, "--live", self.live, "--history", self.hist]

    def tearDown(self):
        self.tmp.cleanup()

    def changed_live(self):
        live = json.loads(json.dumps(BASE))
        live["targets"][0]["max_price"] = 240
        live["targets"].pop(1)
        live["targets"].append({"id": "switch2", "name": "Switch 2", "max_price": 240})
        live["ai"]["pro_model_enabled"] = True
        write(self.live, live)
        return live

    def test_identical_configs_exit_zero(self):
        rc, out = run_main(self.args)
        self.assertEqual(rc, 0)
        self.assertIn("sin diferencias", out)

    def test_key_order_and_formatting_do_not_count(self):
        with open(self.live, "w", encoding="utf-8") as f:
            json.dump({"targets": BASE["targets"], "ai": {"image_max_dim": 384, "pro_model_enabled": False}}, f)
        self.assertEqual(run_main(self.args)[0], 0)

    def test_summary_by_radar_and_key(self):
        self.changed_live()
        rc, out = run_main(self.args)
        self.assertEqual(rc, 1)
        self.assertIn("~ radar ps5: max_price repo=300 prod=240", out)
        self.assertIn("- radar deck (solo en el repositorio)", out)
        self.assertIn("+ radar switch2 (solo en producción)", out)
        self.assertIn("~ ai.pro_model_enabled: repo=false prod=true", out)

    def test_lists_show_the_exact_change(self):
        repo = json.loads(json.dumps(BASE))
        live = json.loads(json.dumps(BASE))
        repo["targets"][0]["caps"] = [{"match": ["g920"], "max_price": 48}, {"match": ["g29"], "max_price": 85}]
        live["targets"][0]["caps"] = [{"match": ["g920"], "max_price": 48}, {"match": ["g29"], "max_price": 65}]
        repo["targets"][0]["exclude"] = ["roto", "caja", "despiece"]
        live["targets"][0]["exclude"] = ["roto", "despiece", "averiada"]
        write(self.repo, repo)
        write(self.live, live)
        rc, out = run_main(self.args)
        self.assertEqual(rc, 1)
        self.assertIn("caps[1].max_price repo=85 prod=65", out)
        self.assertIn('exclude añadidas en prod=["averiada"] quitadas en prod=["caja"]', out)
        self.assertNotIn("caps[0]", out)

    def test_full_adds_a_unified_diff(self):
        self.changed_live()
        rc, out = run_main(self.args + ["--full"])
        self.assertEqual(rc, 1)
        self.assertIn("--- repositorio", out)
        self.assertIn("+++ producción", out)

    def test_apply_copies_repo_to_live_and_keeps_the_previous_version(self):
        old_live = self.changed_live()
        rc, out = run_main(self.args + ["--apply", "--force"])
        self.assertEqual(rc, 0, out)
        with open(self.live, encoding="utf-8") as f:
            self.assertEqual(json.load(f), BASE)
        names = sorted(os.listdir(self.hist))
        pre = [n for n in names if n.endswith("_pre-apply.json")]
        self.assertEqual(len(pre), 1)
        with open(os.path.join(self.hist, pre[0]), encoding="utf-8") as f:
            self.assertEqual(json.load(f), old_live)
        self.assertEqual(len([n for n in names if n.endswith("_apply.json")]), 1)

    def test_apply_refuses_an_invalid_repo_config_and_leaves_live_untouched(self):
        old_live = self.changed_live()
        with open(self.repo, "w", encoding="utf-8") as f:
            f.write('{"targets": [')
        rc, _ = run_main(self.args + ["--apply", "--force"])
        self.assertEqual(rc, 2)
        with open(self.live, encoding="utf-8") as f:
            self.assertEqual(json.load(f), old_live)

    def test_apply_refuses_configs_without_radars_or_with_duplicate_ids(self):
        self.changed_live()
        for bad in ({"ai": {}}, {"targets": []}, {"targets": [{"id": "a"}, {"id": "a"}]}):
            write(self.repo, bad)
            rc, out = run_main(self.args + ["--apply", "--force"])
            self.assertEqual(rc, 2, (bad, out))

    def test_apply_requires_a_committed_repo_config_unless_forced(self):
        self.changed_live()
        # Sin git en el contenedor de tests: no se puede comprobar que esté en un commit, así que se exige --force
        rc, out = run_main(self.args + ["--apply"])
        self.assertEqual(rc, 2)
        self.assertIn("--force", out)

    def test_pull_copies_live_to_repo_verbatim(self):
        self.changed_live()
        with open(self.live, encoding="utf-8") as f:
            live_text = f.read()
        rc, _ = run_main(self.args + ["--pull"])
        self.assertEqual(rc, 0)
        with open(self.repo, encoding="utf-8") as f:
            self.assertEqual(f.read(), live_text)

    def test_missing_live_file_is_an_error(self):
        os.remove(self.live)
        rc, out = run_main(self.args)
        self.assertEqual(rc, 2)
        self.assertIn("no existe", out)


if __name__ == "__main__":
    unittest.main()
