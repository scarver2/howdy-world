#!/usr/bin/env python3
# bin/assert_endpoint_smoke.py
"""Compare direct and proxied pages, rendering client-side headings when needed."""
from html.parser import HTMLParser
import shutil
import subprocess
import sys
from pathlib import Path


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.capture = None
        self.titles = []
        self.headings = []
        self.scripts = []

    def handle_starttag(self, tag, attrs):
        if tag == "script":
            self.scripts.append(dict(attrs).get("src", ""))
        if tag in ("title", "h1"):
            self.capture = tag
            (self.titles if tag == "title" else self.headings).append("")

    def handle_endtag(self, tag):
        if tag == self.capture:
            self.capture = None

    def handle_data(self, data):
        if self.capture:
            (self.titles if self.capture == "title" else self.headings)[-1] += data


def parse(html):
    page = Page()
    page.feed(html)
    return page


def validate(proxied, upstream, render):
    if not proxied.titles or proxied.titles != upstream.titles:
        raise SystemExit("Proxy and direct page titles differ or are missing")
    if proxied.headings != upstream.headings or proxied.scripts != upstream.scripts:
        raise SystemExit("Proxy response differs from the intended upstream")
    if any("Howdy, World!" in h for h in proxied.headings):
        return
    rendered = parse(render())
    if not any("Howdy, World!" in h for h in rendered.headings):
        raise SystemExit("Rendered page is missing the Howdy World heading")


def render(url):
    browser = next((path for name in ("google-chrome", "chromium", "chromium-browser")
                    if (path := shutil.which(name))), None)
    if not browser:
        raise SystemExit("Client-rendered endpoint requires Chrome on the CI runner")
    result = subprocess.run([browser, "--headless", "--no-sandbox", "--disable-gpu",
                             "--disable-dev-shm-usage", "--virtual-time-budget=10000",
                             "--dump-dom", url], capture_output=True, text=True, timeout=60, check=True)
    return result.stdout


def main():
    proxy, direct, url = sys.argv[1:]
    validate(parse(Path(proxy).read_text(encoding="utf-8")),
             parse(Path(direct).read_text(encoding="utf-8")), lambda: render(url))


if __name__ == "__main__":
    main()
