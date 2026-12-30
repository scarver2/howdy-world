#!/usr/bin/env python3
# bin/assert_atlantis_holds.py
"""Admission checks for held endpoint registration. No Docker or network calls."""
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path
import json
import re
import sys

HELD_MARK = "(not on Atlantis yet)"
SHARED = {"dashboard", "infrastructure_proxy_nginx"}
MANIFEST = "ATLANTIS_HOLD_AUTHORIZATIONS.json"
LIFT_PATHS = {"compose.atlantis.yml", "_dashboard/www/index.html", MANIFEST}


def load_receipts(raw):
    """Validate the receipt manifest; duplicate keys are never last-wins."""
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate Atlantis hold authorization")
            result[key] = value
        return result
    receipts = json.loads(raw, object_pairs_hook=unique)
    if not isinstance(receipts, dict) or any(
            not re.fullmatch(r"[a-z][a-z0-9-]*", name)
            or not isinstance(url, str)
            or not re.fullmatch(r"https://github.com/scarver2/howdy-world/(?:issues|pull)/[1-9][0-9]*"
                                r"#issuecomment-[1-9][0-9]*", url)
            for name, url in receipts.items()):
        raise ValueError("Invalid Atlantis hold authorization manifest")
    return receipts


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


def lift_only(name, overlay, page, previous_overlay, previous_page):
    """Whether the files changed only by dropping one hold line and one held mark.

    The dashboard checks in violations() establish that the mark was this endpoint's.
    """
    hold = f"  {name}: {{profiles: [atlantis-held]}}\n"
    before, found, after = previous_overlay.partition(hold)
    return (bool(found) and overlay == before + after
            and any(page == previous_page[:mark.start()] + previous_page[mark.end():]
                    for mark in re.finditer(r"\s*" + re.escape(HELD_MARK), previous_page)))


def violations(registered, held, deployed, page, previous=None, previous_held=None,
               receipts=None, previous_receipts=None, changed_paths=None,
               overlay="", previous_overlay="", previous_page=""):
    receipts = receipts or {}
    previous_receipts = previous_receipts or {}
    changed_paths = set(changed_paths or ())
    names = set(held)
    for name, count in Counter(held).items():
        if count != 1:
            yield f"Duplicate Atlantis hold for '{name}'"
    for name in sorted(names - registered):
        yield f"Held endpoint '{name}' is not registered in compose.yml"
    for name in sorted(names & deployed):
        yield f"Held endpoint '{name}' is still in the resolved Atlantis project"
    for name in sorted(set(receipts) - names):
        yield f"Atlantis hold authorization for '{name}' requires a currently held endpoint"
    if previous is not None:
        for name in sorted(registered - previous - SHARED - names):
            yield f"New endpoint '{name}' must start held from Atlantis"
        removed = previous_held - names
        if removed:
            # Only a receipt already on the exact base can permit a single,
            # config-only lift. Consume it in the same PR. A receipt added by
            # the candidate, an env flag, title or label cannot authorize it.
            expected_receipts = {name: receipt for name, receipt in previous_receipts.items()
                                 if name not in removed}
            for name in sorted(removed):
                if name not in previous_receipts:
                    yield f"Existing Atlantis hold for '{name}' cannot be removed without base authorization"
                if name not in deployed or name not in registered:
                    yield f"Authorized lift for '{name}' must retain and enable its registered service"
            if (len(removed) != 1 or registered != previous or changed_paths != LIFT_PATHS
                    or receipts != expected_receipts):
                yield "Atlantis hold lift must be a separate config-only PR consuming exactly one base receipt"
            elif not lift_only(*removed, overlay, page, previous_overlay, previous_page):
                yield "Atlantis hold lift must remove only its own hold line and dashboard mark"
        elif receipts != previous_receipts:
            changed_receipts = {name for name in set(receipts) | set(previous_receipts)
                                if receipts.get(name) != previous_receipts.get(name)}
            if changed_paths != {MANIFEST} or len(changed_receipts) != 1:
                yield "Atlantis hold authorization changes must be a separate single-receipt-only PR"
    parser = DashboardLinks()
    parser.feed(page)
    parser.close()
    parser.finish()
    links = Counter(name for name, _ in parser.links)
    marked = Counter(name for name, text in parser.links if HELD_MARK in text)
    for name in sorted(names):
        if links[name] != 1 or marked[name] != 1:
            yield f"Held endpoint '{name}' needs exactly one dashboard link marked '{HELD_MARK}'"
    if previous is not None:
        for name in sorted(previous_held - names):
            if links[name] != 1:
                yield f"Released endpoint '{name}' needs exactly one unmarked dashboard link"
    for name in sorted(set(marked) - names):
        yield f"Dashboard marks '{name}' held but compose.atlantis.yml does not"


def main(args):
    if len(args) not in (6, 12):
        raise SystemExit("Expected page, current services, holds, deployed services, manifest, overlay, and optional base evidence")
    page, registered, held, deployed, manifest, overlay, *base = args
    before = set(base[0].split()) if base else None
    before_held = before - set(base[1].split()) if base else None
    try:
        receipts = load_receipts(Path(manifest).read_text())
        previous_receipts = load_receipts(base[2]) if base else {}
    except (OSError, ValueError):
        print("Invalid or unreadable Atlantis hold authorization manifest")
        return True
    errors = list(violations(set(registered.split()), held.split(), set(deployed.split()),
                             Path(page).read_text(), before, before_held, receipts,
                             previous_receipts, base[3].splitlines() if base else (),
                             Path(overlay).read_text(),
                             *(Path(path).read_text() for path in base[4:])))
    for error in errors:
        print(error)
    return bool(errors)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
