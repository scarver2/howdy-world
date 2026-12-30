#!/usr/bin/env python3
# bin/assert_atlantis_holds.py
"""Admission checks for held endpoint registration. No Docker or network calls."""
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path
import re
import sys

HELD_MARK = "(not on Atlantis yet)"
SHARED = {"dashboard", "infrastructure_proxy_nginx"}


class DashboardLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self.pending = None
        self.after = False

    def finish(self):
        if self.pending is not None:
            self.links.append(self.pending)
        self.pending = None
        self.after = False

    def handle_starttag(self, tag, attrs):
        if self.after or tag == "a":
            self.finish()
        if tag == "a":
            href = dict(attrs).get("href") or ""
            match = re.fullmatch(r"/([a-z0-9][a-z0-9_-]*)/?", href)
            if match:
                self.pending = [match[1], ""]

    def handle_endtag(self, tag):
        if tag == "a" and self.pending is not None:
            self.after = True
        elif self.after:
            self.finish()

    def handle_data(self, data):
        if self.after:
            self.pending[1] += data


def violations(registered, held, deployed, page, previous=None, previous_held=None):
    names = set(held)
    for name, count in Counter(held).items():
        if count != 1:
            yield f"Duplicate Atlantis hold for '{name}'"
    for name in sorted(names - registered):
        yield f"Held endpoint '{name}' is not registered in compose.yml"
    for name in sorted(names & deployed):
        yield f"Held endpoint '{name}' is still in the resolved Atlantis project"
    if previous is not None:
        for name in sorted(registered - previous - SHARED - names):
            yield f"New endpoint '{name}' must start held from Atlantis"
        for name in sorted(previous_held - names):
            yield f"Existing Atlantis hold for '{name}' cannot be removed in endpoint admission"
    parser = DashboardLinks()
    parser.feed(page)
    parser.close()
    parser.finish()
    links = Counter(name for name, _ in parser.links)
    marked = Counter(name for name, text in parser.links if HELD_MARK in text)
    for name in sorted(names):
        if links[name] != 1 or marked[name] != 1:
            yield f"Held endpoint '{name}' needs exactly one dashboard link marked '{HELD_MARK}'"
    for name in sorted(set(marked) - names):
        yield f"Dashboard marks '{name}' held but compose.atlantis.yml does not"


def main(args):
    if len(args) not in (4, 6):
        raise SystemExit("Expected page, current services, held services, deployed services, and optional base registered/deployed sets")
    page, registered, held, deployed, *base = args
    before = set(base[0].split()) if base else None
    before_held = before - set(base[1].split()) if base else None
    errors = list(violations(set(registered.split()), held.split(), set(deployed.split()),
                             Path(page).read_text(), before, before_held))
    for error in errors:
        print(error)
    return bool(errors)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
