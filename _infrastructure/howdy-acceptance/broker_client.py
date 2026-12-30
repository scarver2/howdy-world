# _infrastructure/howdy-acceptance/broker_client.py
"""Client for the Atlantis restricted development broker, request contract v1.

This replaces the raw Docker lifecycle of the first harness. It never talks to a
Docker daemon, an SSH config or a Docker context. Every operation is one broker v1
request for one of the broker's two fixed worker slots, w1 and w2, and the broker
decides names, images, networks and cleanup.

The only connection is connection.py: a pinned route and a one-time owner
approval, both read from operator-owned files. Without them `run` refuses, and
an owner-opened G3 window is still needed for any live use.

Fail closed:
- Each slot's commit, app and marker must be the ones the owner approved for that
  slot. That, the route and the approval's dates are checked before anything is
  reserved or sent, and the dates and files again before every request is
  journaled and right before SSH starts. An approval is used up by the first run
  that reserves with it, whatever happens.
- One run at a time against the broker's fixed slots. The reservation lives in
  one fixed scope per user (SCOPE_DIR), not in the caller's state directory, so
  a run with another state directory is refused too. A run holds the scope lock
  while it sends, takes the reservation with an exclusive create before anything
  is sent, and keeps the reservation unless it finishes cleanly. The run ID is
  generated here, not chosen by the caller.
- Every request is written to the run's journal (and fsynced) before it is sent,
  and its outcome after. File contents are never written, only their SHA-256.
- The first refusal, unavailable answer, envelope or result mismatch, failed
  expectation or unknown transport outcome stops the run. Nothing more is sent:
  no retry, no cleanup, no recovery request.
- `recover` is run by an operator, never automatically. It takes the same scope
  lock, so it never reads a run that is still sending and no run can start while
  it reads. It recovers only the run that holds the reservation, from the state
  directory that run recorded. It reads the journal, can make one read-only
  `inventory` request, and reports which registered resources the run provably
  owns, matching each ID to its slot and kind. It proposes cleanup requests but never sends
  them; cleanup needs separate authorization.
"""
import argparse
import base64
import datetime
import fcntl
import hashlib
import json
import os
import pwd
import re
import stat
import sys
import time
import uuid
from pathlib import Path

import connection
import source
from connection import Stop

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
# The broker probe prints the exception's class name and exits 1. Only these mean the app is not up yet;
# any other failure, and any successful answer with the wrong body, stops the run at once.
NOT_READY = frozenset({"URLError", "ConnectionRefusedError", "ConnectionResetError", "RemoteDisconnected",
                       "TimeoutError"})
# The one reviewed reservation scope for broker v1's fixed slots, per local user. Not configurable from the CLI.
SCOPE_DIR = Path(pwd.getpwuid(os.getuid()).pw_dir) / ".local" / "state" / "howdy-acceptance" / "atlantis-broker-v1"
# Which verbs can create a resource of each kind, for attributing unknown outcomes.
CREATES = {"image": {"stage"}, "network": {"up"}, "volume": {"up"}, "container": {"up", "probe"}}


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
    """The reservation scope (lock + reservation) and one run's journal directory."""

    def __init__(self, state_dir, scope_dir=None):
        self.dir = Path(state_dir)
        self.scope = Path(scope_dir) if scope_dir is not None else SCOPE_DIR
        self.journal = None
        self.lock = None

    @staticmethod
    def _check_dir(path):
        info = os.lstat(path)
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise Stop("unsafe_state_dir", f"{path} must be a directory owned by this user, mode 0700")

    @staticmethod
    def _sync_dir(path):
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def acquire(self):
        """Take the scope lock without waiting. Held until close() or release(), or the process ends."""
        os.makedirs(self.scope.parent, 0o700, exist_ok=True)
        try:
            os.mkdir(self.scope, 0o700)
        except FileExistsError:
            pass
        self._check_dir(self.scope)
        fd = os.open(self.scope / "lock", os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            os.close(fd)
            raise Stop("unsafe_state_dir", f"{self.scope / 'lock'} must be a regular file owned by this user")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            raise Stop("busy", "another run or recovery is active in the broker scope") from None
        self.lock = fd

    def _use_approval(self, approval_id):
        """Mark the approval used, for good. Durable before the first request."""
        used = self.scope / "used-approvals"
        try:
            os.mkdir(used, 0o700)
            self._sync_dir(self.scope)
        except FileExistsError:
            pass
        self._check_dir(used)
        try:
            os.mkdir(used / approval_id, 0o700)
        except FileExistsError:
            raise Stop("approval_used", "this approval was already used by an earlier run") from None
        self._sync_dir(used)

    def reserve(self, run_id, meta, approval_id):
        self.acquire()
        try:
            try:
                os.mkdir(self.dir, 0o700)
            except FileExistsError:
                pass
            self._check_dir(self.dir)
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
            try:
                fd = os.open(self.scope / "reservation", flags, 0o600)
            except FileExistsError:
                status, held = self.reservation_status()
                who = f"run {held.get('run_id', '?')}" if status == "held" else "an unreadable reservation file"
                raise Stop("reserved", f"{who} holds the reservation; "
                                       "inspect it with recover, never by deleting it") from None
            with os.fdopen(fd, "w") as fh:
                fh.write(json.dumps(dict(meta, run_id=run_id, state_dir=str(self.dir.resolve())),
                                    sort_keys=True) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            self._sync_dir(self.scope)
            try:
                self._use_approval(approval_id)
            except Stop:
                os.unlink(self.scope / "reservation")  # ours, just made; nothing was sent under it
                self._sync_dir(self.scope)
                raise
            jfd = os.open(self.dir / f"{run_id}.jsonl", flags | os.O_APPEND, 0o600)
            self.journal = os.fdopen(jfd, "a")
            self._sync_dir(self.dir)
        except BaseException:
            self.close()
            raise

    def reservation(self):
        return self.reservation_status()[1]

    def reservation_status(self):
        """("absent", {}), ("unreadable", {}) or ("held", reservation). A file that exists but
        cannot be read as an object is unreadable, not absent: it still blocks every run."""
        path = self.scope / "reservation"
        try:
            text = path.read_text()
        except FileNotFoundError:
            return "absent", {}
        except (OSError, UnicodeDecodeError):
            return "unreadable", {}
        try:
            held = json.loads(text)
        except ValueError:
            return "unreadable", {}
        return ("held", held) if isinstance(held, dict) else ("unreadable", {})

    def entries(self, run_id):
        path = self.dir / f"{run_id}.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]

    def record(self, entry):
        self.journal.write(json.dumps(entry, sort_keys=True) + "\n")
        self.journal.flush()
        os.fsync(self.journal.fileno())

    def open_journal(self, run_id):
        self._check_dir(self.dir)
        fd = os.open(self.dir / f"{run_id}.jsonl", os.O_WRONLY | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0))
        self.journal = os.fdopen(fd, "a")

    def close(self):
        """Close the journal and drop the scope lock. A kept reservation stays."""
        try:
            if self.journal is not None and not self.journal.closed:
                self.journal.close()
        finally:
            if self.lock is not None:
                os.close(self.lock)  # closing the descriptor releases the flock
                self.lock = None

    def release(self):
        try:
            os.unlink(self.scope / "reservation")
            self._sync_dir(self.scope)
        finally:
            self.close()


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
    if not resp["ok"] and not (isinstance(resp.get("refusal"), dict) and isinstance(resp["refusal"].get("code"), str)):
        return "a refusal has no code"
    return None


def valid_row(row):
    """An inventory row: one of the broker's four kinds, in a fixed slot, with string fields."""
    return (isinstance(row, dict) and set(row) == {"kind", "id", "slot", "name", "role"}
            and isinstance(row["kind"], str) and row["kind"] in CREATES
            and isinstance(row["slot"], str) and row["slot"] in SLOTS
            and isinstance(row["id"], str) and bool(row["id"])
            and all(row[k] is None or isinstance(row[k], str) for k in ("name", "role")))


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
        containers = result.get("containers")
        app = containers.get("app") if isinstance(containers, dict) else None
        if not FULL_ID_RE.fullmatch(str(app)) or not FULL_ID_RE.fullmatch(str(result.get("network"))) \
                or not isinstance(result.get("volume"), str) or not result["volume"]:
            return "up returned malformed resource IDs"
        if not isinstance(result.get("state"), str):
            return "up returned no state"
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
        if not isinstance(rows, list) or not all(valid_row(r) for r in rows):
            return "inventory returned malformed resources"
    elif verb == "status":
        containers = result.get("containers")
        if not isinstance(containers, dict) or not all(
                isinstance(c, dict) and isinstance(c.get("id"), str) and isinstance(c.get("state"), str)
                for c in containers.values()):
            return "status returned malformed containers"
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
        self.transport.check(self.clock())  # before the request is journaled: a refusal here means nothing was sent
        req = {"v": PROTOCOL, "request_id": rid, "issued_at": iso(self.clock()), "verb": verb,
               "grant": self.transport.approval.grant(self.run_id), **fields}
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
        # Only a recognized not-ready answer is polled again; a wrong answer is never polled past.
        want = self.body(slot, boots)
        for attempt in range(HTTP_ATTEMPTS):
            res = self.client.call("probe", slot=slot, target="self", kind="http")
            output = res["output"].strip()
            if res["exit_code"] == 0:
                if output == want:
                    self.require(True, f"{slot} serves its own marker, boots={boots}")
                    return
                raise Stop("wrong_identity", f"{slot} answered, but not with its own marker for boots={boots} "
                                             f"(expected sha256 {sha256(want.encode())}, "
                                             f"answer sha256 {sha256(output.encode())})")
            if res["exit_code"] != 1 or output not in NOT_READY:
                raise Stop("expectation_failed", f"{slot} HTTP probe failed (exit {res['exit_code']}), "
                                                 "not with a startup not-ready answer")
            if attempt + 1 < HTTP_ATTEMPTS:
                self.sleep(2)
        raise Stop("expectation_failed", f"{slot} never served its own marker for boots={boots} "
                                         f"(expected sha256 {sha256(want.encode())})")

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
        raise Stop("no_transport", "no live transport; a reviewed pinned route, an owner approval "
                                   "and an owner-opened G3 window are required")
    transport.check(clock())
    transport.approval.check_sources(sources)
    run_id = str(uuid.uuid4())
    ledger.reserve(run_id, {"created_at": iso(clock()), "commits": {s: sources[s]["commit"] for s in SLOTS},
                            "approval_sha256": transport.approval.sha256}, transport.approval.id)
    try:
        ledger.record({"run_id": run_id, "event": "start", "sources": {s: sources[s]["receipt"] for s in SLOTS}})
        client = Client(transport, ledger, run_id, clock)
        Run(client, sources, sleep, out).run()
    except Stop as stop:
        try:
            ledger.record({"run_id": run_id, "event": "stopped", "code": stop.code, "detail": stop.detail})
        finally:
            ledger.close()
        print(f"STOP {stop.code}: {stop.detail}", file=out, flush=True)
        print(f"Run {run_id} keeps its reservation. Inspect with: recover --state-dir {ledger.dir}",
              file=out, flush=True)
        return 1
    except BaseException:
        ledger.close()  # the reservation stays: an unexpected error is not a clean finish
        raise
    try:
        ledger.record({"run_id": run_id, "event": "complete"})
    except BaseException:
        ledger.close()  # the reservation stays: completion was not recorded
        raise
    ledger.release()
    print(f"COMPLETE run {run_id}", file=out, flush=True)
    return 0


# ---------------------------------------------------------------------------
# Operator recovery: read-only


# Outcomes after which the broker may have acted without telling us what it made.
UNKNOWN_OUTCOMES = {"unknown", "mismatch"}
# Outcomes where the broker answered that it did not act (refused), or that the owner must reconcile
# (unavailable). Neither makes an unseen resource attributable.
ANSWERED_NO = {"refused", "unavailable"}


VERBS = ("stage", "up", "probe", "stop", "start", "down", "purge", "inventory", "status")
UUID4_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
BASE_KEYS = {"seq", "run_id", "request_id", "verb", "slot", "event"}
EVENT_KEYS = {
    "sent": BASE_KEYS | {"at", "fields", "request_sha256"},
    "ok": BASE_KEYS | {"result"},
    "unknown": BASE_KEYS | {"error"},
    "mismatch": BASE_KEYS | {"exit", "problem"},
    "refused": BASE_KEYS | {"exit", "refusal"},
    "unavailable": BASE_KEYS | {"exit", "refusal"},
    "start": {"run_id", "event", "sources"},
    "pass": {"run_id", "event", "label"},
    "stopped": {"run_id", "event", "code", "detail"},
    "complete": {"run_id", "event"},
    "recover": {"run_id", "event", "at"},
}
OUTCOMES = {"ok"} | UNKNOWN_OUTCOMES | ANSWERED_NO


def _bad(line, why):
    raise Stop("bad_journal", f"the journal is malformed at line {line}: {why}")


def _summary_problem(verb, result, sent):
    """None when a journaled ok result has the shape `summary` writes for this verb."""
    if not isinstance(result, dict):
        return "the result is not an object"
    if verb == "inventory":
        rows = result.get("resources")
        if not isinstance(rows, list) or not all(valid_row(r) for r in rows):
            return "the inventory result is malformed"
    elif verb == "stage":
        if not IMAGE_ID_RE.fullmatch(str(result.get("image_id"))):
            return "the stage result has no full image ID"
        if result.get("revision") != sent["fields"].get("revision"):
            return "the stage result is for another revision than was sent"
        if not isinstance(result.get("files_sha256"), dict) \
                or result["files_sha256"] != sent["fields"].get("files_sha256"):
            return "the stage result is for other file bytes than were sent"
    elif verb in ("up", "stop", "start", "down", "purge", "status"):
        problem = check_result(verb, sent["fields"], result, {})
        if problem:
            return f"the {verb} result is malformed ({problem})"
    elif verb == "probe":
        if not isinstance(result.get("exit_code"), int) or not isinstance(result.get("output_sha256"), str):
            return "the probe result is malformed"
    return None


def validate_journal(entries, run_id):
    """Check the whole journal, line by line, and return the run's requests in order.

    The journal must be exactly what `run` and `recover` write: one `start` line for
    `run_id` first; request events numbered 1, 2, 3 ... with one `sent` then at most one
    outcome per number, carrying the same request ID, verb and slot; one request at a time;
    no request of the run after a non-ok outcome; `pass`, `stopped` and `complete` only
    where the run writes them; and after a `recover` line only read-only inventory requests.
    Only the run's final request may be left without an outcome (the process died after
    sending it). Anything else raises Stop("bad_journal").

    Each returned request is {seq, verb, slot, request_id, outcome, result}; outcome is
    None for that final unanswered send.
    """
    if not isinstance(entries, list) or not entries:
        _bad(1, "the journal is empty")
    phase, requests, pending, ended, next_seq = "run", [], None, False, 1
    for n, e in enumerate(entries, 1):
        if not isinstance(e, dict):
            _bad(n, "the line is not an object")
        event = e.get("event")
        if not isinstance(event, str) or event not in EVENT_KEYS:
            _bad(n, "unknown event")
        if set(e) != EVENT_KEYS[event]:
            _bad(n, f"a {event} line has the wrong fields")
        if e["run_id"] != run_id:
            _bad(n, "the line belongs to another run")
        if (n == 1) != (event == "start"):
            _bad(n, "the journal must begin with exactly one start line")
        if event == "start":
            continue
        if event == "sent":
            seq, verb, slot = e["seq"], e["verb"], e["slot"]
            if pending is not None:
                _bad(n, "a request was sent while another had no outcome")
            if type(seq) is not int or seq != next_seq:
                _bad(n, f"expected request number {next_seq}")
            if not isinstance(e["request_id"], str) or not UUID4_RE.fullmatch(e["request_id"]):
                _bad(n, "the request ID is not a UUID4")
            if not isinstance(verb, str) or verb not in VERBS or (slot is None) != (verb == "inventory") \
                    or (slot is not None and (not isinstance(slot, str) or slot not in SLOTS)):
                _bad(n, "the verb or slot is invalid")
            if not isinstance(e["fields"], dict):
                _bad(n, "the sent fields are not an object")
            if phase == "run" and ended:
                _bad(n, "a request after the run's final outcome")
            if phase == "recovery" and verb != "inventory":
                _bad(n, "recovery sends only inventory")
            if phase in ("stopped", "complete"):
                _bad(n, "a request after the run ended")
            pending = {"seq": seq, "verb": verb, "slot": slot, "request_id": e["request_id"],
                       "outcome": None, "result": None, "sent": e}
            next_seq += 1
        elif event in OUTCOMES:
            if pending is None or type(e["seq"]) is not int or e["seq"] != pending["seq"]:
                _bad(n, "an outcome with no matching unanswered send")
            if (e["request_id"], e["verb"], e["slot"]) != (pending["request_id"], pending["verb"], pending["slot"]):
                _bad(n, "the outcome's request ID, verb or slot differs from its send")
            if event == "ok":
                problem = _summary_problem(pending["verb"], e["result"], pending["sent"])
                if problem:
                    _bad(n, problem)
                pending["result"] = e["result"]
            pending["outcome"] = event
            if phase == "run":
                requests.append(pending)
                ended = ended or event != "ok"
            pending = None
        elif event == "pass":
            if phase != "run" or pending is not None or ended or not isinstance(e["label"], str):
                _bad(n, "a pass line out of place")
        elif event in ("stopped", "complete"):
            if phase != "run" or pending is not None or (event == "complete" and ended):
                _bad(n, f"a {event} line out of place")
            phase = event
        elif event == "recover":
            if phase == "complete":
                _bad(n, "recovery after a complete run")
            if pending is not None:
                if phase != "run":
                    _bad(n, "an earlier recovery's request had no outcome")
                requests.append(pending)  # the run's final send, left without an outcome
                ended, pending = True, None
            phase = "recovery"
    if pending is not None:
        if phase != "run":
            _bad(len(entries), "a recovery's request had no outcome")
        requests.append(pending)  # the run's final send, left without an outcome
    for r in requests:
        r.pop("sent")
    return requests


def attribute(entries, resources, run_id=None):
    """Classify each registered resource against the run's journal.

    The whole journal is validated first (validate_journal); a malformed one raises
    Stop("bad_journal") and nothing is classified.

    owned:      its (slot, kind, ID) came back to this run in a journaled ok response.
    attributed: not seen, but the run's single final request has an unknown
                outcome (the transport failed, the answer was malformed, or no
                outcome was recorded), for the same slot, and that verb could have
                created the kind; it is the only unseen resource of its kind in
                that slot; the run began from an empty inventory; and no request
                of the run was refused or unavailable.
    ambiguous:  anything else: a malformed row, an ID this run saw for another
                slot or kind, an unseen resource after a refused or unavailable request,
                or any resource when the run never recorded an empty start.
    """
    if run_id is None:
        run_id = entries[0].get("run_id") if isinstance(entries, list) and entries and isinstance(entries[0], dict) else None
    requests = validate_journal(entries, run_id)
    seen, unresolved, answered_no = {}, [], []
    for r in requests:
        if r["outcome"] == "ok":
            for kind, rid in _found_ids(r["verb"], r["result"]):
                seen.setdefault(rid, set()).add((r["slot"], kind))
        elif r["outcome"] in ANSWERED_NO:
            answered_no.append(r)
        else:
            unresolved.append(r)
    first = requests[0] if requests else None
    clean_start = bool(first and first["verb"] == "inventory" and first["outcome"] == "ok"
                       and first["result"]["resources"] == [])
    report = []
    for row in resources:
        if not valid_row(row):
            report.append({"row": repr(row)[:200], "ownership": "ambiguous", "reason": "malformed row"})
            continue
        if row["id"] in seen:
            if seen[row["id"]] == {(row["slot"], row["kind"])}:
                report.append(dict(row, ownership="owned"))
            else:
                report.append(dict(row, ownership="ambiguous", reason="this run saw the ID for another slot or kind"))
            continue
        unseen_same = [r for r in resources if valid_row(r) and r["slot"] == row["slot"]
                       and r["kind"] == row["kind"] and r["id"] not in seen]
        makers = [u for u in unresolved if u["slot"] == row["slot"] and u["verb"] in CREATES[row["kind"]]]
        if clean_start and not answered_no and len(unresolved) == 1 and len(unseen_same) == 1 \
                and len(makers) == 1:
            report.append(dict(row, ownership="attributed", request_seq=makers[0]["seq"]))
        else:
            report.append(dict(row, ownership="ambiguous"))
    def brief(rows):
        return [{"seq": r["seq"], "verb": r["verb"], "slot": r["slot"]} for r in rows]
    return {"clean_start": clean_start, "unresolved": brief(unresolved), "answered_no": brief(answered_no),
            "resources": report}


def _found_ids(verb, result):
    if verb == "stage":
        return {("image", result.get("image_id"))}
    if verb == "up":
        return {("container", (result.get("containers") or {}).get("app")),
                ("network", result.get("network")), ("volume", result.get("volume"))}
    return set()


def recover(ledger, transport=None, clock=time.time):
    """A read-only report for the operator. Proposes cleanup; never sends it.

    Serialized with runs: it holds the scope lock for its whole read, refuses while a run
    (or another recovery) holds it, and recovers only the reserved run's own journal.
    """
    try:
        ledger.acquire()
    except Stop as stop:
        return {"reservation": None, "verdict": f"{stop.code}: {stop.detail}; nothing was read or sent"}
    try:
        return _recover(ledger, transport, clock)
    finally:
        ledger.close()


def _recover(ledger, transport, clock):
    status, held = ledger.reservation_status()
    if status == "unreadable":
        return {"reservation": None, "verdict": "the reservation file exists but is unreadable, so every run "
                                                "is still refused; nothing was read or sent; the owner inspects it"}
    if not held:
        return {"reservation": None, "verdict": "nothing is reserved"}
    run_id = held.get("run_id")
    if not isinstance(run_id, str) or held.get("state_dir") != str(ledger.dir.resolve()):
        return {"reservation": held, "verdict": "the reservation belongs to a run journaled in another state "
                                                "directory; nothing was read or sent"}
    try:
        entries = ledger.entries(run_id)
    except FileNotFoundError:
        return {"reservation": held, "verdict": "the reservation has no journal; requests may have been sent; "
                                                "nothing was sent now; the owner inspects on Atlantis"}
    except OSError as exc:
        return {"reservation": held, "verdict": f"the journal exists but cannot be read ({exc.__class__.__name__}); "
                                                "requests may have been sent; nothing was sent now; "
                                                "the owner inspects on Atlantis"}
    except ValueError:
        return {"reservation": held, "verdict": "the journal is malformed; the owner inspects on Atlantis"}
    # The whole journal is validated before it is opened for append or anything is sent.
    try:
        journal_only = attribute(entries, [], run_id)
    except Stop as stop:
        return {"reservation": held, "verdict": f"{stop.code}: {stop.detail}; nothing was sent; "
                                                "the owner inspects on Atlantis"}
    report = {"reservation": held, "events": len(entries),
              "stopped": [e for e in entries if e["event"] == "stopped"]}
    if entries[-1]["event"] == "complete":
        # Nothing is appended or sent for a completed run, so this report can be repeated;
        # releasing its reservation is the owner's step.
        report.update(journal_only)
        requests = validate_journal(entries, run_id)
        last = requests[-1] if requests else None
        if last and last["verb"] == "inventory" and last["outcome"] == "ok" and last["result"]["resources"] == []:
            report["verdict"] = ("the run completed with an empty final inventory, but its reservation was "
                                 "not released; nothing was appended or sent; the owner releases it")
        else:
            report["verdict"] = ("the journal records complete but does not end with an empty inventory; "
                                 "nothing was appended or sent; the owner inspects on Atlantis")
        return report
    if transport is None:
        report["verdict"] = "journal only; no inventory was requested"
        report.update(journal_only)
        return report
    try:
        if transport.approval.sha256 != held.get("approval_sha256"):
            raise Stop("approval_mismatch", "the reserved run used another approval")
        transport.check(clock())
    except Stop as stop:
        report["verdict"] = f"{stop.code}: {stop.detail}; no inventory was requested; the owner inspects on Atlantis"
        report.update(journal_only)
        return report
    ledger.open_journal(run_id)
    ledger.record({"run_id": run_id, "event": "recover", "at": iso(clock())})
    try:
        resources = Client(transport, ledger, run_id, clock).call("inventory")["resources"]
    except Stop as stop:
        report["verdict"] = f"inventory not available ({stop.code}: {stop.detail}); the owner inspects on Atlantis"
        return report
    report.update(attribute(entries, resources, run_id))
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
    ap = argparse.ArgumentParser(description="Howdy World acceptance through the restricted broker.")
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
        return run(connection.Connection(), Ledger(args.state_dir), sources)
    except Stop as stop:
        print(f"STOP {stop.code}: {stop.detail}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
