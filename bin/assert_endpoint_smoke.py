#!/usr/bin/env python3
# bin/assert_endpoint_smoke.py
"""Compare direct and proxied pages, rendering client-side headings when needed."""
from html.parser import HTMLParser
import json
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, build_opener

ASSET_LINKS = {"modulepreload", "preload", "stylesheet"}
BROWSER_TIMEOUT = 60


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.capture = None
        self.titles = []
        self.headings = []
        self.scripts = []
        self.links = []

    def handle_starttag(self, tag, attrs):
        if tag == "script":
            self.scripts.append(dict(attrs).get("src") or "")
        if tag == "link":
            link = dict(attrs)
            if ASSET_LINKS & set((link.get("rel") or "").lower().split()):
                self.links.append(link.get("href") or "")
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


def validate(proxied, upstream, render, check_assets):
    if not proxied.titles or proxied.titles != upstream.titles:
        raise SystemExit("Proxy and direct page titles differ or are missing")
    if (proxied.headings != upstream.headings or proxied.scripts != upstream.scripts or
            proxied.links != upstream.links):
        raise SystemExit("Proxy response differs from the intended upstream")
    if any("Howdy, World!" in h for h in proxied.headings):
        return
    # Render first, so a failed asset still leaves the browser evidence behind.
    rendered = parse(render())
    check_assets(proxied)
    if not any("Howdy, World!" in h for h in rendered.headings):
        raise SystemExit("Rendered page is missing the Howdy World heading")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def fetch(url):
    """Return (content type, body) for a 200; a redirect or any other status raises."""
    with build_opener(NoRedirect).open(url, timeout=10) as response:
        # urllib raises for 3xx (not followed), 4xx and 5xx, but accepts any 2xx.
        if response.status != 200:
            raise URLError(f"HTTP {response.status}, expected 200")
        return response.headers.get_content_type(), response.read()


def check_assets(page, url, fetch=fetch):
    """Every script and stylesheet on this origin must load from under the route's prefix.

    Assets on another origin (a pinned CDN) are left to the browser render.
    """
    route = urlsplit(url)
    for src in filter(None, page.scripts + page.links):
        asset = urlsplit(urljoin(url, src))
        if (asset.scheme, asset.netloc) != (route.scheme, route.netloc):
            continue
        if not asset.path.startswith(route.path):
            raise SystemExit(f"Asset {src} is outside the route prefix {route.path}")
        try:
            content_type, body = fetch(asset.geturl())
        except (URLError, OSError) as error:
            raise SystemExit(f"Asset {src} did not load: {error}")
        # An HTML body is a fallback page, not the asset.
        if not body or content_type == "text/html":
            raise SystemExit(f"Asset {src} is empty or HTML ({content_type}, {len(body)} bytes)")


def text(output):
    # TimeoutExpired carries bytes, even in text mode.
    return output.decode("utf-8", "replace") if isinstance(output, bytes) else output or ""


def render(url, evidence, browser=None):
    """Dump the rendered DOM, keeping it and the browser's own output as evidence."""
    browser = browser or next((path for name in ("google-chrome", "chromium", "chromium-browser")
                               if (path := shutil.which(name))), None)
    if not browser:
        raise SystemExit("Client-rendered endpoint requires Chrome on the CI runner")
    command = [browser, "--headless", "--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage",
               "--enable-logging=stderr", "--virtual-time-budget=10000", "--dump-dom", url]
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=BROWSER_TIMEOUT)
        outcome, dom, log = f"exit {result.returncode}", result.stdout, result.stderr
    except subprocess.TimeoutExpired as error:
        outcome, dom, log = f"timeout after {BROWSER_TIMEOUT}s", text(error.stdout), text(error.stderr)
    (evidence / "rendered.html").write_text(dom, encoding="utf-8")
    (evidence / "browser.txt").write_text(f"{url}\n{outcome}\n{log}", encoding="utf-8")
    if outcome != "exit 0":
        raise SystemExit(f"Browser render failed: {outcome}")
    return dom


def assert_root_bindings(records, endpoint):
    """Validate runtime-only Docker inspect fields in proxy/dashboard/endpoint order.

    Never capture full inspect output: it may contain environment credentials.
    Exposed but unpublished container ports have null (or empty) bindings.
    """
    services = ("infrastructure_proxy_nginx", "dashboard", endpoint)
    if len(records) != len(services):
        raise SystemExit("Expected three running root-stack containers")
    for service, record in zip(services, records):
        if not isinstance(record, dict) or record.get("running") is not True:
            raise SystemExit(f"{service}: container is not running")
        mode = record.get("network_mode")
        if (not isinstance(mode, str) or not mode or mode in ("host", "none")
                or mode.startswith("container:")):
            raise SystemExit(f"{service}: unsafe or missing network mode")
        ports = record.get("ports")
        if not isinstance(ports, dict):
            raise SystemExit(f"{service}: missing runtime port mappings")
        # Unpublished ports are permitted; nonempty mappings must match the
        # exact sole publication on the proxy.
        published = {port: mappings for port, mappings in ports.items()
                     if mappings is not None and mappings != []}
        expected = ({"80/tcp": [{"HostIp": "127.0.0.1", "HostPort": "80"}]}
                    if service == "infrastructure_proxy_nginx" else {})
        if published != expected:
            raise SystemExit(f"{service}: unexpected runtime host port bindings")


def main():
    if len(sys.argv) == 4 and sys.argv[1] == "--bindings":
        records = [json.loads(line) for line in Path(sys.argv[2]).read_text(encoding="utf-8").splitlines()]
        assert_root_bindings(records, sys.argv[3])
        print("Runtime root-stack bindings: proxy on 127.0.0.1:80; dashboard and endpoint unpublished")
        return
    proxy, direct, url = sys.argv[1:]
    validate(parse(Path(proxy).read_text(encoding="utf-8")),
             parse(Path(direct).read_text(encoding="utf-8")),
             lambda: render(url, Path(proxy).parent),
             lambda page: check_assets(page, url))


if __name__ == "__main__":
    main()
