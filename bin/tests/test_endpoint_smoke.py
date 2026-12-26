#!/usr/bin/env python3
# bin/tests/test_endpoint_smoke.py
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest import mock
from urllib.error import URLError

spec = importlib.util.spec_from_file_location("smoke", Path(__file__).parents[1] / "assert_endpoint_smoke.py")
smoke = importlib.util.module_from_spec(spec)
spec.loader.exec_module(smoke)

URL = "http://127.0.0.1/ruby/"


def no_assets(page):
    pass


def unused(*args):
    raise AssertionError("not expected to be called")


class PageTests(unittest.TestCase):
    def refuses(self, message, *args):
        with self.assertRaisesRegex(SystemExit, message):
            smoke.validate(*args)

    def test_server_rendered_heading_needs_no_browser(self):
        page = smoke.parse("<title>Howdy from Ruby</title><h1>Howdy, World!</h1>")
        smoke.validate(page, page, unused, unused)

    def test_wrong_route(self):
        expected = smoke.parse("<title>Howdy from Ruby</title><h1>Howdy, World!</h1>")
        other = smoke.parse("<title>Howdy from Rust</title><h1>Howdy, World!</h1>")
        self.refuses("titles differ", other, expected, unused, unused)

    def test_different_assets_are_a_different_page(self):
        expected = smoke.parse("<title>Howdy</title><link rel='modulepreload' href='/ruby/a.js'>")
        other = smoke.parse("<title>Howdy</title><link rel='modulepreload' href='/rust/a.js'>")
        self.refuses("differs from the intended upstream", other, expected, unused, unused)

    def test_generic_script_is_not_a_rendered_heading(self):
        page = smoke.parse("<title>Howdy from Ruby</title><script src='app.js'></script>")
        for dom in ("<h1>Wrong page</h1>", "<div id='app'></div>", ""):
            self.refuses("missing the Howdy World heading", page, page, lambda: dom, no_assets)
        smoke.validate(page, page, lambda: "<h1>Howdy, World!</h1>", no_assets)

    def test_a_rendered_heading_does_not_excuse_a_failed_asset(self):
        page = smoke.parse("<title>Howdy from Ruby</title><script src='/app.js'></script>")
        self.refuses("outside the route prefix", page, page, lambda: "<h1>Howdy, World!</h1>",
                     lambda p: smoke.check_assets(p, URL, unused))


class AssetTests(unittest.TestCase):
    def check(self, html, response=("text/javascript", b"x")):
        fetched = []

        def fetch(url):
            fetched.append(url)
            if isinstance(response, Exception):
                raise response
            return response

        smoke.check_assets(smoke.parse(html), URL, fetch)
        return fetched

    def test_assets_under_the_prefix_are_fetched(self):
        self.assertEqual(self.check(
            "<script src='/ruby/app.js'></script><script src='b.js'></script><script>inline()</script>"
            "<link rel='modulepreload' href='/ruby/c.js'><link rel='icon' href='/icon.png'>"),
            [URL + "app.js", URL + "b.js", URL + "c.js"])

    def test_another_origin_is_left_to_the_browser(self):
        self.assertEqual(self.check("<script src='https://cdn.example/vue.js'></script>"), [])

    def test_wrong_prefix_is_refused(self):
        for src in ("/app.js", "/rust/app.js", "../app.js"):
            with self.assertRaisesRegex(SystemExit, "outside the route prefix"):
                self.check(f"<script src='{src}'></script>")

    def test_missing_empty_or_html_asset_is_refused(self):
        for response in (URLError("404"), ConnectionResetError(), ("text/javascript", b""),
                         ("text/html", b"<h1>Howdy, World!</h1>")):
            with self.assertRaises(SystemExit):
                self.check("<script src='app.js'></script>", response)


    def test_only_http_200_is_accepted(self):
        def opener(status):
            response = mock.MagicMock(status=status)
            response.__enter__.return_value = response
            response.headers.get_content_type.return_value = "text/javascript"
            response.read.return_value = b"x"
            return mock.Mock(open=mock.Mock(return_value=response))

        page = smoke.parse("<script src='app.js'></script>")
        with mock.patch.object(smoke, "build_opener", return_value=opener(200)):
            smoke.check_assets(page, URL)
        for status in (201, 203, 204, 206):
            with mock.patch.object(smoke, "build_opener", return_value=opener(status)):
                with self.assertRaisesRegex(SystemExit, f"did not load: .*HTTP {status}"):
                    smoke.check_assets(page, URL)


class RenderTests(unittest.TestCase):
    """Runs a stand-in browser, so the evidence is checked without Chrome."""

    def render(self, script, timeout=60):
        with tempfile.TemporaryDirectory() as directory:
            evidence = Path(directory)
            browser = evidence / "browser"
            browser.write_text("#!/bin/sh\n" + script)
            browser.chmod(0o755)
            try:
                with mock.patch.object(smoke, "BROWSER_TIMEOUT", timeout):
                    result = smoke.render(URL, evidence, str(browser))
            except SystemExit as error:
                result = error
            return result, (evidence / "rendered.html").read_text(), (evidence / "browser.txt").read_text()

    def test_success_keeps_the_dom_and_browser_log(self):
        result, dom, log = self.render("echo '<h1>Wrong</h1>'; echo 'module failed' >&2")
        self.assertEqual(result, dom)
        self.assertIn("<h1>Wrong</h1>", dom)
        self.assertIn("exit 0", log)
        self.assertIn("module failed", log)

    def test_failure_keeps_the_dom_and_browser_log(self):
        result, dom, log = self.render("echo partial; echo crashed >&2; exit 3")
        self.assertIsInstance(result, SystemExit)
        self.assertIn("partial", dom)
        self.assertIn("exit 3", log)
        self.assertIn("crashed", log)

    def test_timeout_keeps_the_dom_and_browser_log(self):
        result, dom, log = self.render("echo partial; echo stuck >&2; exec sleep 30", timeout=1)
        self.assertIsInstance(result, SystemExit)
        self.assertIn("partial", dom)
        self.assertIn("timeout", log)
        self.assertIn("stuck", log)


if __name__ == "__main__":
    unittest.main()
