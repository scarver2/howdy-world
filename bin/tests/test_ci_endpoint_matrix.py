#!/usr/bin/env python3
# bin/tests/test_ci_endpoint_matrix.py
import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location("matrix", Path(__file__).parents[1] / "ci_endpoint_matrix.py")
matrix = importlib.util.module_from_spec(spec)
spec.loader.exec_module(matrix)


class MatrixTests(unittest.TestCase):
    def setUp(self):
        self.config = {"services": {"ruby": {}, "rust": {}, "dashboard": {}, "infrastructure_proxy_nginx": {}}}

    def test_paths(self):
        self.assertEqual(matrix.select(self.config, self.config, ["README.md"]), [])
        self.assertEqual(matrix.select(self.config, self.config, ["ruby/app.rb"]), ["ruby"])
        for path in ("_dashboard/www/index.html", "_infrastructure/proxy/nginx/conf.d/dashboard.conf",
                     "_infrastructure/proxy/nginx/conf.d/removed.conf"):
            self.assertEqual(matrix.select(self.config, self.config, [path]), ["ruby", "rust"])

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
