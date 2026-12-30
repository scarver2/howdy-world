#!/usr/bin/env python3
# bin/tests/test_ci_endpoint_matrix.py
import importlib.util
from pathlib import Path
import re
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("matrix", Path(__file__).parents[1] / "ci_endpoint_matrix.py")
matrix = importlib.util.module_from_spec(spec)
spec.loader.exec_module(matrix)


class MatrixTests(unittest.TestCase):
    def setUp(self):
        self.config = {"services": {"ruby": {}, "rust": {}, "dashboard": {}, "infrastructure_proxy_nginx": {}}}

    def test_paths(self):
        self.assertEqual(matrix.select(self.config, self.config, ["README.md"]), [])
        self.assertEqual(matrix.select(self.config, self.config, ["ruby/app.rb"]), ["ruby"])
        for path in ("_dashboard/www/assets/howdy.css", "_infrastructure/proxy/nginx/nginx.conf", "_infrastructure/proxy/nginx/conf.d/dashboard.conf",
                     "_infrastructure/proxy/nginx/conf.d/removed.conf"):
            self.assertEqual(matrix.select(self.config, self.config, [path]), ["ruby", "rust"])

    def test_registering_an_endpoint_selects_only_that_endpoint(self):
        old = {"services": {k: v for k, v in self.config["services"].items() if k != "rust"}}
        paths = ["_dashboard/www/index.html", "_infrastructure/proxy/nginx/conf.d/rust.conf",
                 "compose.yml", "compose.atlantis.yml", "README.md", "rust/Dockerfile"]
        self.assertEqual(matrix.select(self.config, old, paths), ["rust"])
        self.assertEqual(matrix.select_own(self.config, old, paths, lambda s: True, had_test=lambda s: False), ["rust"])
        # The dashboard page alone still gets one job, which checks the page.
        self.assertEqual(matrix.select(self.config, self.config, paths[:1]), ["ruby"])

    def test_registration_only_still_runs_new_endpoint_checks(self):
        old = {"services": {k: v for k, v in self.config["services"].items() if k != "rust"}}
        paths = ["compose.yml", "_dashboard/www/index.html", "_infrastructure/proxy/nginx/conf.d/rust.conf"]
        self.assertEqual(matrix.select_own(self.config, old, paths, lambda s: True, had_test=lambda s: False), ["rust"])

    def test_previously_opted_in_endpoint_cannot_remove_its_test_service(self):
        for paths in (["rust/compose.dev.yml"], ["rust/compose.dev.yml", "rust/main.rs"]):
            with self.subTest(paths=paths), self.assertRaisesRegex(SystemExit, "cannot remove.*rust"):
                matrix.select_own(self.config, self.config, paths, lambda s: False,
                                  had_test=lambda s: s == "rust")

    def test_historical_config_uses_base_content_and_fails_closed(self):
        config = "services:\n  test: {}\n"
        with patch.object(matrix, "output", side_effect=["rust/compose.dev.yml\n", config, "app\ntest\n"]) as read:
            self.assertTrue(matrix.had_test_service("base", "rust"))
            self.assertEqual(read.call_args_list[-1].args,
                             ("docker", "compose", "--project-directory", "rust",
                              "-f", "-", "--profile", "test", "config", "--services"))
            self.assertEqual(read.call_args_list[-1].kwargs, {"input": config})
        with patch.object(matrix, "output", return_value="") as read:
            self.assertFalse(matrix.had_test_service("base", "rust"))
            self.assertEqual(read.call_count, 1)
        with patch.object(matrix, "output", side_effect=RuntimeError("unreadable")):
            with self.assertRaisesRegex(RuntimeError, "unreadable"):
                matrix.had_test_service("base", "rust")

    def test_own_checks_need_changed_files_and_a_test_service(self):
        shared = ["_dashboard/www/index.html", "_infrastructure/proxy/nginx/nginx.conf",
                  "bin/functions/compose.sh", ".github/workflows/endpoint-smoke.yml"]
        self.assertEqual(matrix.select_own(self.config, self.config, shared, lambda s: True, had_test=lambda s: True), [])
        own = ["ruby/app.rb", "rust/main.rs"]
        self.assertEqual(matrix.select_own(self.config, self.config, own, lambda s: s == "rust", had_test=lambda s: False), ["rust"])
        old = {"services": {k: v for k, v in self.config["services"].items() if k != "rust"}}
        with self.assertRaisesRegex(SystemExit, "need a test service.*rust"):
            matrix.select_own(self.config, old, own, lambda s: False, had_test=lambda s: False)

    def test_endpoint_workflows_do_not_trigger_on_registration_files(self):
        # Every endpoint PR changes these. The listed workflows predate this rule.
        existing = {"astro.yml", "howdy-acceptance.yml", "jquery-browser.yml", "ruby-passenger.yml",
                    "rust-topcoat.yml"}
        shared = re.compile(r"""^\s*- ['"]?(compose\.yml|compose\.atlantis\.yml|_dashboard/\S*|README\.md|TODO\.md"""
                            r"""|BENCHMARK\.md|_infrastructure/proxy/(nginx/)?(conf\.d/)?\*\*?|bin/\*\*)['"]?\s*$""", re.M)
        workflows = Path(__file__).parents[2] / ".github/workflows"
        found = {p.name for p in workflows.glob("*.yml") if shared.search(p.read_text())}
        self.assertEqual(found - existing, set())

    def test_smoke_contract_and_its_tests_select_every_endpoint(self):
        for path in (".github/workflows/endpoint-smoke.yml", "bin/ci_endpoint_matrix.py",
                     "bin/assert_endpoint_smoke.py", "bin/tests/test_ci_endpoint_matrix.py",
                     "bin/tests/test_endpoint_smoke.py"):
            with self.subTest(path=path):
                self.assertEqual(matrix.select(self.config, self.config, [path]), ["ruby", "rust"])

    def test_shared_compose(self):
        old = {"services": dict(self.config["services"], dashboard={"build": "old"})}
        self.assertEqual(matrix.select(self.config, old, ["compose.yml"]), ["ruby", "rust"])
        old = {"services": dict(self.config["services"], ruby={"build": "old"})}
        self.assertEqual(matrix.select(self.config, old, ["compose.yml"]), ["ruby"])


if __name__ == "__main__":
    unittest.main()
