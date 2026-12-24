#!/usr/bin/env python3
# bin/tests/test_endpoint_smoke.py
import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location("smoke", Path(__file__).parents[1] / "assert_endpoint_smoke.py")
smoke = importlib.util.module_from_spec(spec)
spec.loader.exec_module(smoke)


class PageTests(unittest.TestCase):
    def test_wrong_route(self):
        expected = smoke.parse("<title>Howdy from Ruby</title><h1>Howdy, World!</h1>")
        other = smoke.parse("<title>Howdy from Rust</title><h1>Howdy, World!</h1>")
        with self.assertRaises(SystemExit):
            smoke.validate(other, expected, lambda: "")

    def test_generic_script_is_not_a_rendered_heading(self):
        page = smoke.parse("<title>Howdy from Ruby</title><script src='app.js'></script>")
        with self.assertRaises(SystemExit):
            smoke.validate(page, page, lambda: "<h1>Wrong page</h1>")
        smoke.validate(page, page, lambda: "<h1>Howdy, World!</h1>")


if __name__ == "__main__":
    unittest.main()
