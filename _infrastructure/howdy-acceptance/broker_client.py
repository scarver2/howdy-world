# _infrastructure/howdy-acceptance/broker_client.py
"""Offline client for the Atlantis restricted development broker, request contract v1.

This replaces the raw Docker lifecycle of the first harness. It never talks to a
Docker daemon, an SSH config or a Docker context. Every operation is one broker v1
request for one of the broker's two fixed worker slots, w1 and w2, and the broker
decides names, images, networks and cleanup.

This file has no live transport. `run` refuses unless a transport is passed in
from code, and the CLI passes none: a reviewed, pinned transport and an
owner-opened G3 window are prerequisites for any live use.

Fail closed:
- One run at a time. A run reserves its state directory with an exclusive create
  before anything is sent, and keeps the reservation unless it finishes cleanly.
  The run ID is generated here, not chosen by the caller.
- Every request is written to the run's journal (and fsynced) before it is sent,
  and its outcome after. File contents are never written, only their SHA-256.
- The first refusal, unavailable answer, envelope or result mismatch, failed
  expectation or unknown transport outcome stops the run. Nothing more is sent:
  no retry, no cleanup, no recovery request.
- `recover` is run by an operator, never automatically. It reads the journal,
  can make one read-only `inventory` request, and reports which registered
  resources the run provably owns. It proposes cleanup requests but never sends
  them; cleanup needs separate authorization.
"""
import argparse
import base64
import datetime
import hashlib
import json
import os
import re
import stat
import sys
import time
import uuid
from pathlib import Path

import source

PROTOCOL = 1
SLOTS = ("w1", "w2")
MAX_REQUEST_BYTES = 256 * 1024
LIMITS = {"app.py": 64 * 1024, "marker": 4 * 1024}
EXIT_OK, EXIT_REFUSED, EXIT_UNAVAILABLE = 0, 3, 4
IMAGE_ID_RE = re.compile(r"sha256:[0-9a-f]{64}")
FULL_ID_RE = re.compile(r"[0-9a-f]{64}")
APP_PATH = "_infrastructure/howdy-acceptance/fixture/app.py"
MARKER_PATH = "_infrastructure/howdy-acceptance/fixture/marker.{slot}"
HTTP_ATTEMPTS = 8
# Which verbs can create a resource of each kind, for attributing unknown outcomes.
CREATES = {"image": {"stage"}, "network": {"up"}, "volume": {"up"}, "container": {"up", "probe"}}


class Stop(Exception):
    """The run stopped. Nothing more is sent."""

    def __init__(self, code, detail):
        super().__init__(f"{code}: {detail}")
        self.code, self.detail = code, detail


def iso(ts):
    return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256(data):
    return hashlib.sha256(data).hexdigest()


# ---------------------------------------------------------------------------
# Source


def load_sources(repo, commits):
    """Fixture files for each slot, read from that slot's approved commit."""
    if set(commits) != set(SLOTS):
        raise Stop("bad_source", "need one commit for each of w1 and w2")
    if commits["w1"] == commits["w2"]:
        raise Stop("bad_source", "w1 and w2 need different worker commits")
    out = {}
    for slot in SLOTS:
        marker_path = MARKER_PATH.format(slot=slot)
        try:
            files, receipt = source.export(repo, commits[slot], [APP_PATH, marker_path])
        except source.SourceError as err:
            raise Stop("bad_source", f"{slot}: {err}") from None
        staged = {"app.py": files[APP_PATH], "marker": files[marker_path]}
        for name, data in staged.items():
            if len(data) > LIMITS[name] or b"\0" in data:
                raise Stop("bad_source", f"{slot}: {name} is too large or has NUL bytes")
            try:
                data.decode("utf-8")
            except UnicodeDecodeError:
                raise Stop("bad_source", f"{slot}: {name} is not UTF-8") from None
        marker = staged["marker"].decode("utf-8").strip()
        if not marker or any(c.isspace() for c in marker):
            raise Stop("bad_source", f"{slot}: the marker must be one word")
        out[slot] = {"commit": commits[slot], "files": staged, "marker": marker, "receipt": receipt}
    return out


# ---------------------------------------------------------------------------
# Reservation and journal


class Ledger:
    """A state directory with at most one reservation and one journal per run."""

    def __init__(self, state_dir):
        self.dir = Path(state_dir)
        self.journal = None

    def _check_dir(self):
        info = os.lstat(self.dir)
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise Stop("unsafe_state_dir", f"{self.dir} must be a directory owned by this user, mode 0700")

    def _sync_dir(self):
        fd = os.open(self.dir, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def reserve(self, run_id, meta):
        try:
            os.mkdir(self.dir, 0o700)
        except FileExistsError:
            pass
        self._check_dir()
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(self.dir / "reservation", flags, 0o600)
        except FileExistsError:
            held = self.reservation()
            raise Stop("reserved", f"run {held.get('run_id', '?')} holds the reservation; "
                                   "inspect it with recover, never by deleting it") from None
        with os.fdopen(fd, "w") as fh:
            fh.write(json.dumps(dict(meta, run_id=run_id), sort_keys=True) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        jfd = os.open(self.dir / f"{run_id}.jsonl", flags | os.O_APPEND, 0o600)
        self.journal = os.fdopen(jfd, "a")
        self._sync_dir()

    def reservation(self):
        try:
            return json.loads((self.dir / "reservation").read_text())
        except (OSError, ValueError):
            return {}

    def entries(self, run_id):
        path = self.dir / f"{run_id}.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]

    def record(self, entry):
        self.journal.write(json.dumps(entry, sort_keys=True) + "\n")
        self.journal.flush()
        os.fsync(self.journal.fileno())

    def open_journal(self, run_id):
        self._check_dir()
        fd = os.open(self.dir / f"{run_id}.jsonl", os.O_WRONLY | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0))
        self.journal = os.fdopen(fd, "a")

    def close(self):
        if self.journal is not None and not self.journal.closed:
            self.journal.close()

    def release(self):
        self.close()
        os.unlink(self.dir / "reservation")
        self._sync_dir()


# ---------------------------------------------------------------------------
# Requests and responses


def check_envelope(code, resp, request_id):
    if not isinstance(resp, dict) or resp.get("v") != PROTOCOL:
        return "response is not a v1 object"
    if resp.get("request_id") != request_id:
        return "response is for a different request"
    if not isinstance(resp.get("ok"), bool) or code not in (EXIT_OK, EXIT_REFUSED, EXIT_UNAVAILABLE):
        return f"unexpected exit code {code!r} or ok flag"
    if resp["ok"] != (code == EXIT_OK):
        return f"exit code {code} disagrees with ok={resp['ok']}"
    if resp["ok"] and not isinstance(resp.get("result"), dict):
        return "an ok response has no result"
    if not resp["ok"] and not isinstance((resp.get("refusal") or {}).get("code"), str):
        return "a refusal has no code"
    return None


def _ids(value):
    return isinstance(value, list) and all(isinstance(v, str) for v in value)


def check_result(verb, req, result, files):
    """None when the result has the v1 shape for this request, else the problem."""
    if verb == "stage":
        if not IMAGE_ID_RE.fullmatch(str(result.get("image_id"))):
            return "stage returned no full image ID"
        if result.get("revision") != req["revision"]:
            return "stage built a different revision"
        if result.get("files_sha256") != {k: sha256(v) for k, v in files.items()}:
            return "stage built different file bytes"
    elif verb == "up":
        app = (result.get("containers") or {}).get("app")
        if not FULL_ID_RE.fullmatch(str(app)) or not FULL_ID_RE.fullmatch(str(result.get("network"))) \
                or not isinstance(result.get("volume"), str) or not result["volume"]:
            return "up returned malformed resource IDs"
    elif verb == "probe":
        if not isinstance(result.get("exit_code"), int) or not isinstance(result.get("output"), str):
            return "probe returned no exit code or output"
        if result.get("target") != req["target"] or result.get("kind") != req["kind"]:
            return "probe answered a different question"
    elif verb in ("stop", "start"):
        if not isinstance(result.get("state"), str):
            return f"{verb} returned no state"
    elif verb == "down":
        if not _ids(result.get("removed")) or not _ids(result.get("retained")):
            return "down returned malformed ID lists"
    elif verb == "purge":
        if not _ids(result.get("removed")):
            return "purge returned a malformed ID list"
    elif verb == "inventory":
        rows = result.get("resources")
        if not isinstance(rows, list) or not all(
                isinstance(r, dict) and set(r) == {"kind", "id", "slot", "name", "role"}
                and r["slot"] in SLOTS and isinstance(r["id"], str) for r in rows):
            return "inventory returned malformed resources"
    elif verb == "status":
        if not isinstance(result.get("containers"), dict):
            return "status returned no containers"
    return None


def summary(verb, result):
    """What the journal keeps of a result: IDs and states, never probe output."""
    if verb == "probe":
        return {"exit_code": result["exit_code"], "output_sha256": sha256(result["output"].encode())}
    return result


class Client:
    """Sends v1 requests through one transport and journals every one."""

    def __init__(self, transport, ledger, run_id, clock=time.time):
        self.transport, self.ledger, self.run_id, self.clock = transport, ledger, run_id, clock
        self.seq = max((e.get("seq", 0) for e in ledger.entries(run_id)), default=0) if ledger.journal else 0

    def call(self, verb, files=None, **fields):
        rid = str(uuid.uuid4())
        req = {"v": PROTOCOL, "request_id": rid, "issued_at": iso(self.clock()), "verb": verb, **fields}
        if files is not None:
            req["files"] = {k: base64.b64encode(v).decode() for k, v in files.items()}
        payload = json.dumps(req, sort_keys=True, separators=(",", ":")).encode()
        if len(payload) > MAX_REQUEST_BYTES:
            raise Stop("request_too_large", f"{verb} request is over {MAX_REQUEST_BYTES} bytes")
        self.seq += 1
        base = {"seq": self.seq, "run_id": self.run_id, "request_id": rid, "verb": verb,
                "slot": fields.get("slot")}
        shown = {k: v for k, v in fields.items() if k != "slot"}
        if files is not None:
            shown["files_sha256"] = {k: sha256(v) for k, v in files.items()}
        self.ledger.record(dict(base, event="sent", at=iso(self.clock()), fields=shown,
                                request_sha256=sha256(payload)))
        try:
            code, resp = self.transport(payload)
        except Exception as exc:  # noqa: BLE001 - any transport failure is an unknown outcome
            self.ledger.record(dict(base, event="unknown", error=exc.__class__.__name__))
            raise Stop("unknown_outcome", f"{verb} {fields.get('slot') or ''}: the transport failed "
                                          f"({exc.__class__.__name__}); the broker may have acted") from None
        problem = check_envelope(code, resp, rid)
        if problem is None and resp["ok"]:
            problem = check_result(verb, req, resp["result"], files or {})
        if problem:
            self.ledger.record(dict(base, event="mismatch", exit=code, problem=problem))
            raise Stop("response_mismatch", f"{verb}: {problem}")
        if not resp["ok"]:
            refusal = resp["refusal"]["code"]
            event = "refused" if code == EXIT_REFUSED else "unavailable"
            self.ledger.record(dict(base, event=event, exit=code, refusal=refusal))
            raise Stop(event, f"{verb} {fields.get('slot') or ''}: {refusal}")
        self.ledger.record(dict(base, event="ok", result=summary(verb, resp["result"])))
        return resp["result"]


# ---------------------------------------------------------------------------
# The acceptance lifecycle


class Run:
    def __init__(self, client, sources, sleep=time.sleep, out=sys.stdout):
        self.client, self.sources, self.sleep, self.out = client, sources, sleep, out
        self.owned = {slot: {} for slot in SLOTS}

    def require(self, condition, label):
        if not condition:
            raise Stop("expectation_failed", label)
        self.client.ledger.record({"run_id": self.client.run_id, "event": "pass", "label": label})
        print("PASS", label, file=self.out, flush=True)

    def body(self, slot, boots):
        return f"200 howdy {slot} {self.sources[slot]['marker']} boots={boots}"

    def serves(self, slot, boots):
        # Polling while the app boots is not a retry: each answer is a complete, journaled response.
        want = self.body(slot, boots)
        for attempt in range(HTTP_ATTEMPTS):
            res = self.client.call("probe", slot=slot, target="self", kind="http")
            if res["exit_code"] == 0 and res["output"].strip() == want:
                self.require(True, f"{slot} serves its own marker, boots={boots}")
                return
            if attempt + 1 < HTTP_ATTEMPTS:
                self.sleep(2)
        raise Stop("expectation_failed", f"{slot} never served {want!r}")

    def state(self, slot):
        app = (self.client.call("status", slot=slot)["containers"].get("app") or {})
        return app.get("id"), app.get("state")

    def run(self):
        call, require = self.client.call, self.require
        require(call("inventory")["resources"] == [], "no registered resources before the run")
        for slot in SLOTS:
            src = self.sources[slot]
            res = call("stage", files=src["files"], slot=slot, revision=src["commit"])
            self.owned[slot]["image"] = res["image_id"]
            require(True, f"{slot} image built from {src['commit'][:12]}'s verified bytes")
        require(self.owned["w1"]["image"] != self.owned["w2"]["image"], "distinct images per slot")
        for slot in SLOTS:
            res = call("up", slot=slot, image_id=self.owned[slot]["image"])
            self.owned[slot].update(container=res["containers"]["app"], network=res["network"],
                                    volume=res["volume"])
            require(res["state"] == "running", f"{slot} running")
        require(self.owned["w1"]["network"] != self.owned["w2"]["network"] and
                self.owned["w1"]["volume"] != self.owned["w2"]["volume"], "separate network and volume per slot")
        for slot in SLOTS:
            self.serves(slot, 1)
            for kind in ("dns", "tcp"):
                require(call("probe", slot=slot, target="self", kind=kind)["exit_code"] == 0,
                        f"{slot} reaches itself by {kind}")
        for slot, peer in (("w1", "w2"), ("w2", "w1")):
            for kind in ("dns", "tcp", "http"):
                res = call("probe", slot=slot, target="peer", peer_slot=peer, kind=kind)
                require(res["exit_code"] != 0 and "howdy" not in res["output"], f"{slot} cannot reach {peer} by {kind}")
        require(call("stop", slot="w1")["state"] == "exited", "w1 stopped")
        require(self.state("w2") == (self.owned["w2"]["container"], "running"), "w2 unchanged while w1 is stopped")
        self.serves("w2", 1)
        require(call("start", slot="w1")["state"] == "running", "w1 started again")
        self.serves("w1", 2)
        down = call("down", slot="w1")
        require(self.owned["w1"]["container"] in down["removed"] and
                {self.owned["w1"]["volume"], self.owned["w1"]["image"]} <= set(down["retained"]),
                "down w1 removed its container and kept its volume and image")
        require(self.state("w2") == (self.owned["w2"]["container"], "running"), "w2 unchanged after w1 down")
        self.serves("w2", 1)
        res = call("up", slot="w1", image_id=self.owned["w1"]["image"])
        self.owned["w1"].update(container=res["containers"]["app"], network=res["network"])
        require(res["state"] == "running" and res["volume"] == self.owned["w1"]["volume"],
                "w1 back up on its retained volume")
        self.serves("w1", 3)
        for slot in SLOTS:
            require(self.owned[slot]["container"] in call("down", slot=slot)["removed"], f"down {slot}")
        for slot in SLOTS:
            removed = set(call("purge", slot=slot)["removed"])
            require({self.owned[slot]["volume"], self.owned[slot]["image"]} <= removed,
                    f"{slot} volume and image purged")
        require(call("inventory")["resources"] == [], "nothing registered after the run")


def run(transport, ledger, sources, clock=time.time, sleep=time.sleep, out=sys.stdout):
    """Reserve, run the lifecycle, and release only on a clean finish. Returns 0 or 1."""
    if transport is None:
        raise Stop("no_transport", "this adapter has no live transport; a reviewed pinned transport "
                                   "and an owner-opened G3 window are required")
    run_id = str(uuid.uuid4())
    ledger.reserve(run_id, {"created_at": iso(clock()), "commits": {s: sources[s]["commit"] for s in SLOTS}})
    ledger.record({"run_id": run_id, "event": "start", "sources": {s: sources[s]["receipt"] for s in SLOTS}})
    client = Client(transport, ledger, run_id, clock)
    try:
        Run(client, sources, sleep, out).run()
    except Stop as stop:
        ledger.record({"run_id": run_id, "event": "stopped", "code": stop.code, "detail": stop.detail})
        ledger.close()
        print(f"STOP {stop.code}: {stop.detail}", file=out, flush=True)
        print(f"Run {run_id} keeps its reservation. Inspect with: recover --state-dir {ledger.dir}",
              file=out, flush=True)
        return 1
    except BaseException:
        ledger.close()  # the reservation stays: an unexpected error is not a clean finish
        raise
    ledger.record({"run_id": run_id, "event": "complete"})
    ledger.release()
    print(f"COMPLETE run {run_id}", file=out, flush=True)
    return 0


# ---------------------------------------------------------------------------
# Operator recovery: read-only


def attribute(entries, resources):
    """Classify each registered resource against the run's journal.

    owned:      its ID came back to this run in a journaled ok response.
    attributed: not seen, but exactly one unresolved request of this run (sent,
                with no ok answer: unknown, unavailable, refused or mismatched), for the
                same slot, could have created it, it is the only unseen resource
                of its kind in that slot, and the run began from an empty inventory.
    ambiguous:  anything else, including any resource when the run never
                recorded an empty starting inventory.
    """
    outcome = {}
    for e in entries:
        if "seq" in e:
            outcome.setdefault(e["seq"], {}).update({e["event"]: e})
    seen, unresolved = set(), []
    for seq, events in sorted(outcome.items()):
        sent = events.get("sent")
        ok = events.get("ok")
        if ok is not None:
            seen.update(_found_ids(ok["verb"], ok.get("result") or {}))
        elif sent is not None:
            unresolved.append(sent)
    first = next((events["ok"] for _, events in sorted(outcome.items()) if "ok" in events), None)
    clean_start = bool(first and first["verb"] == "inventory" and first["result"].get("resources") == [])
    report = []
    for row in resources:
        if row["id"] in seen:
            report.append(dict(row, ownership="owned"))
            continue
        unseen_same = [r for r in resources if r["slot"] == row["slot"] and r["kind"] == row["kind"]
                       and r["id"] not in seen]
        makers = [u for u in unresolved if u["slot"] == row["slot"] and u["verb"] in CREATES[row["kind"]]]
        if clean_start and len(unseen_same) == 1 and len(makers) == 1:
            report.append(dict(row, ownership="attributed", request_seq=makers[0]["seq"]))
        else:
            report.append(dict(row, ownership="ambiguous"))
    return {"clean_start": clean_start, "unresolved": [{"seq": u["seq"], "verb": u["verb"], "slot": u["slot"]}
                                                      for u in unresolved], "resources": report}


def _found_ids(verb, result):
    if verb == "stage":
        return {result.get("image_id")}
    if verb == "up":
        return {(result.get("containers") or {}).get("app"), result.get("network"), result.get("volume")}
    return set()


def recover(ledger, transport=None, clock=time.time):
    """A read-only report for the operator. Proposes cleanup; never sends it."""
    held = ledger.reservation()
    if not held:
        return {"reservation": None, "verdict": "nothing is reserved"}
    run_id = held["run_id"]
    try:
        entries = ledger.entries(run_id)
    except OSError:
        return {"reservation": held, "verdict": "the reservation has no journal; no request was sent"}
    report = {"reservation": held, "events": len(entries), "stopped": [e for e in entries if e.get("event") == "stopped"]}
    if transport is None:
        report["verdict"] = "journal only; no inventory was requested"
        report.update(attribute(entries, []))
        return report
    ledger.open_journal(run_id)
    try:
        resources = Client(transport, ledger, run_id, clock).call("inventory")["resources"]
    except Stop as stop:
        report["verdict"] = f"inventory not available ({stop.code}: {stop.detail}); the owner inspects on Atlantis"
        return report
    finally:
        ledger.close()
    report.update(attribute(entries, resources))
    rows = report["resources"]
    if any(r["ownership"] == "ambiguous" for r in rows):
        report["verdict"] = "ambiguous ownership: no cleanup is proposed; the owner inspects on Atlantis"
        report["proposed"] = []
    else:
        slots = sorted({r["slot"] for r in rows})
        report["verdict"] = "every registered resource belongs to this run" if rows else "nothing is registered"
        report["proposed"] = [{"verb": v, "slot": s} for v in ("down", "purge") for s in slots]
    report["note"] = "proposed requests are not sent; they need separate recovery authorization"
    return report


# ---------------------------------------------------------------------------
# CLI


def main(argv=None):
    ap = argparse.ArgumentParser(description="Howdy World acceptance through the restricted broker (offline).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("verify-source", "run"):
        p = sub.add_parser(name)
        p.add_argument("--repo", default=".")
        p.add_argument("--commit-w1", required=True)
        p.add_argument("--commit-w2", required=True)
        if name == "run":
            p.add_argument("--state-dir", required=True)
    p = sub.add_parser("recover")
    p.add_argument("--state-dir", required=True)
    args = ap.parse_args(argv)
    try:
        if args.cmd == "recover":
            print(json.dumps(recover(Ledger(args.state_dir)), indent=2, sort_keys=True))
            return 0
        sources = load_sources(args.repo, {"w1": args.commit_w1, "w2": args.commit_w2})
        if args.cmd == "verify-source":
            print(json.dumps({s: sources[s]["receipt"] for s in SLOTS}, indent=2, sort_keys=True))
            return 0
        return run(None, Ledger(args.state_dir), sources)
    except Stop as stop:
        print(f"STOP {stop.code}: {stop.detail}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
