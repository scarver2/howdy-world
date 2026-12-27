# _infrastructure/howdy-acceptance/test_offline.py
"""Offline regression tests: no Docker daemon, SSH connection or network is used.

- Source: immutable Git object reads, inert replace refs, hash binding.
- Broker client: the v1 lifecycle against an in-memory broker, every stop
  condition, the reservation, and read-only recovery after an interrupted build.
- Connection (test_connection.py): the pinned route and the owner approval.
- Isolation: the Clojure, dashboard and NGINX slot projects.
"""
import base64
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

import broker_client as bc
import connection
import isolation
import source

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
APP = (HERE / "fixture" / "app.py").read_bytes()
UUID4_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
ISO_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
VERB_FIELDS = {"stage": {"slot", "files", "revision"}, "up": {"slot", "image_id"},
               "probe": {"slot", "target", "kind", "peer_slot"}, "stop": {"slot"}, "start": {"slot"},
               "down": {"slot"}, "purge": {"slot"}, "inventory": set(), "status": {"slot"}}


def git(repo, *args, env=None):
    base = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    base.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, **(env or {}))
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=Fixture",
                           "-c", "user.email=fixture@example.invalid", *args],
                          env=base, check=True, capture_output=True, timeout=30).stdout


def make_repo(root):
    """A synthetic repository with one commit per worker slot."""
    repo = Path(root) / "repo"
    (repo / "_infrastructure/howdy-acceptance/fixture").mkdir(parents=True)
    git(repo, "init", "-q", "-b", "fixture")
    fixture = repo / "_infrastructure/howdy-acceptance/fixture"
    (fixture / "app.py").write_bytes(APP)
    commits = {}
    for slot in bc.SLOTS:
        for s in bc.SLOTS:
            (fixture / f"marker.{s}").write_text(f"{s}-{'changed' if s == slot else 'baseline'}\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", f"worker {slot}")
        commits[slot] = git(repo, "rev-parse", "HEAD").decode().strip()
    return repo, commits


def validate_v1(raw):
    """The broker v1 framing rules a request must meet."""
    req = json.loads(raw)
    verb = req["verb"]
    assert req["v"] == 1 and verb in VERB_FIELDS, req
    allowed = {"v", "request_id", "issued_at", "verb", "grant"} | VERB_FIELDS[verb]
    required = allowed - ({"peer_slot"} if verb == "probe" else set())
    assert required <= set(req) <= allowed, req
    assert UUID4_RE.fullmatch(req["request_id"]) and ISO_RE.fullmatch(req["issued_at"]), req
    assert req.get("slot", "w1") in bc.SLOTS
    assert set(req["grant"]) == {"approval_sha256", "route_sha256", "run_id"}, req
    if verb == "stage":
        assert set(req["files"]) == {"app.py", "marker"} and re.fullmatch(r"[0-9a-f]{40}", req["revision"])
        for value in req["files"].values():
            base64.b64decode(value, validate=True)
    if verb == "probe":
        assert (req["target"] == "peer") == ("peer_slot" in req)
    return req


def approval_record(sources, **changes):
    """A valid approval for these sources, as the owner would write it."""
    at = time.time()
    record = {"v": 1, "approval_id": str(uuid.uuid4()), "decision": "https://example.invalid/decision",
              "bundle_sha256": "b" * 64, "route_sha256": "c" * 64, "not_before": bc.iso(at - 60),
              "expires_at": bc.iso(at + 3600),
              "workload": {s: {"revision": sources[s]["commit"], "app_sha256": bc.sha256(sources[s]["files"]["app.py"]),
                               "marker_sha256": bc.sha256(sources[s]["files"]["marker"])} for s in bc.SLOTS}}
    record.update(changes)
    return record


def approve(transport, sources):
    """Give an in-memory transport an owner approval; the operator's files are tested in test_connection.py."""
    transport.approval = connection.Approval(json.dumps(approval_record(sources)).encode())
    transport.check = lambda now: transport.approval.check(now)
    return transport


RUN_ID = "11111111-1111-4111-8111-111111111111"


def journal_of(steps, run_id=RUN_ID, tail=()):
    """A journal as the client writes it. Each step is (verb, slot, outcome, result); outcome None = no outcome."""
    lines = [{"run_id": run_id, "event": "start", "sources": {}}]
    for seq, (verb, slot, outcome, result) in enumerate(steps, 1):
        base = {"seq": seq, "run_id": run_id, "request_id": f"00000000-0000-4000-8000-{seq:012d}",
                "verb": verb, "slot": slot}
        fields = {"revision": "a" * 40, "files_sha256": {}} if verb == "stage" else {}
        lines.append(dict(base, event="sent", at="2026-12-22T00:00:00Z", fields=fields, request_sha256="0" * 64))
        if outcome == "ok":
            lines.append(dict(base, event="ok", result=result))
        elif outcome == "unknown":
            lines.append(dict(base, event="unknown", error="TimeoutError"))
        elif outcome == "mismatch":
            lines.append(dict(base, event="mismatch", exit=0, problem="x"))
        elif outcome in ("refused", "unavailable"):
            lines.append(dict(base, event=outcome, exit=3 if outcome == "refused" else 4, refusal="x"))
    return lines + [dict(t, run_id=run_id) for t in tail]


EMPTY = ("inventory", None, "ok", {"resources": []})
IMAGE = "sha256:" + "a" * 64


def staged(slot="w1", image=IMAGE):
    return ("stage", slot, "ok", {"image_id": image, "revision": "a" * 40, "files_sha256": {}})


class FakeBroker:
    """An in-memory broker with the v1 result shapes. Slots are isolated."""

    def __init__(self):
        self.sent, self.slots, self.extra = [], {}, []
        self.fail = {}  # (verb, slot) -> callable(req) returning (code, resp) or raising
        self.peer_reachable = False
        self.n = 0

    def _id(self):
        self.n += 1
        return hashlib.sha256(str(self.n).encode()).hexdigest()

    def __call__(self, payload):
        req = validate_v1(payload)
        self.sent.append(req)
        hook = self.fail.get((req["verb"], req.get("slot")))
        if hook:
            return hook(self, req)
        result = getattr(self, "v_" + req["verb"])(req)
        return 0, {"ok": True, "v": 1, "request_id": req["request_id"], "result": result}

    def refuse(self, req, code, exit_code=3):
        return exit_code, {"ok": False, "v": 1, "request_id": req["request_id"],
                           "refusal": {"code": code, "message": code}}

    def v_inventory(self, req):
        rows = []
        for slot, s in sorted(self.slots.items()):
            for kind in ("image", "network", "volume", "container"):
                if s.get(kind):
                    rows.append({"kind": kind, "id": s[kind], "slot": slot, "name": None, "role": kind})
        return {"resources": rows + self.extra}

    def v_stage(self, req):
        files = {k: base64.b64decode(v) for k, v in req["files"].items()}
        image = "sha256:" + self._id()
        self.slots.setdefault(req["slot"], {}).update(image=image, files=files, boots=0)
        return {"image_id": image, "revision": req["revision"],
                "files_sha256": {k: hashlib.sha256(v).hexdigest() for k, v in sorted(files.items())}}

    def v_up(self, req):
        s = self.slots[req["slot"]]
        assert s["image"] == req["image_id"]
        s.setdefault("volume", f"cora-{req['slot']}-data")
        s.update(container=self._id(), network=self._id(), state="running")
        s["boots"] += 1
        return {"containers": {"app": s["container"]}, "network": s["network"], "volume": s["volume"],
                "state": "running"}

    def v_probe(self, req):
        target = req.get("peer_slot", req["slot"])
        out = {"target": req["target"], "kind": req["kind"]}
        if req["target"] == "peer" and not self.peer_reachable:
            return dict(out, exit_code=1, output="gaierror\n" if req["kind"] == "dns" else "TimeoutError\n")
        s = self.slots[target]
        if s.get("state") != "running":
            return dict(out, exit_code=1, output="ConnectionRefusedError\n")
        marker = s["files"]["marker"].decode().strip()
        body = {"http": f"200 howdy {target} {marker} boots={s['boots']}\n",
                "dns": "['172.30.0.2']\n", "tcp": "connected\n"}[req["kind"]]
        return dict(out, exit_code=0, output=body)

    def v_stop(self, req):
        self.slots[req["slot"]]["state"] = "exited"
        return {"state": "exited"}

    def v_start(self, req):
        s = self.slots[req["slot"]]
        s["state"] = "running"
        s["boots"] += 1
        return {"state": "running"}

    def v_status(self, req):
        s = self.slots[req["slot"]]
        return {"containers": {"app": {"id": s["container"], "state": s["state"]}} if s.get("container") else {}}

    def v_down(self, req):
        s = self.slots[req["slot"]]
        removed = [s.pop("container"), s.pop("network")]
        s["state"] = None
        return {"removed": removed, "retained": [s["volume"], s["image"]]}

    def v_purge(self, req):
        s = self.slots.pop(req["slot"])
        return {"removed": [s["volume"], s["image"]]}


class Harness(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="howdy-acc-")
        self.addCleanup(shutil.rmtree, self.tmp)
        self.repo, self.commits = make_repo(self.tmp)
        self.sources = bc.load_sources(self.repo, self.commits)
        self.state = Path(self.tmp) / "state"
        self.scope = Path(self.tmp) / "scope"
        self.broker = approve(FakeBroker(), self.sources)
        self.out = io.StringIO()
        # No test may find a real operator file on the machine it runs on.
        absent = mock.patch.object(connection, "OPERATOR_DIR", Path(self.tmp) / "no-operator-files")
        absent.start()
        self.addCleanup(absent.stop)

    def tearDown_state(self):
        for path in (self.state, self.scope):
            shutil.rmtree(path, ignore_errors=True)
        self.broker = approve(FakeBroker(), self.sources)

    def ledger(self, state=None):
        return bc.Ledger(state or self.state, self.scope)

    def run_client(self, transport=None, state=None):
        return bc.run(transport or self.broker, self.ledger(state), self.sources,
                      sleep=lambda _: None, out=self.out)

    def journal(self):
        run_id = self.ledger().reservation().get("run_id")
        if run_id is None:
            run_id = next(p.stem for p in self.state.glob("*.jsonl"))
        return self.ledger().entries(run_id)

    def ok(self, req, result):
        return 0, {"ok": True, "v": 1, "request_id": req["request_id"], "result": result}

    def on_self_http(self, slot, answers):
        """Answer the first self HTTP probes of a slot with (exit_code, output) pairs, then behave normally."""
        queue = list(answers)

        def hook(b, r):
            if r["target"] == "self" and r["kind"] == "http" and queue:
                code, output = queue.pop(0)
                return self.ok(r, {"target": "self", "kind": "http", "exit_code": code, "output": output})
            return self.ok(r, b.v_probe(r))
        self.broker.fail[("probe", slot)] = hook

    def self_http(self, slot):
        return [r for r in self.broker.sent if r["verb"] == "probe" and r["slot"] == slot
                and r["target"] == "self" and r["kind"] == "http"]


class SourceTests(Harness):
    def test_exports_the_commit_bytes_and_binds_them_to_blob_ids(self):
        path = "_infrastructure/howdy-acceptance/fixture/marker.w1"
        files, receipt = source.export(self.repo, self.commits["w1"], [path])
        self.assertEqual(files[path], b"w1-changed\n")
        blob = git(self.repo, "rev-parse", f"{self.commits['w1']}:{path}").decode().strip()
        self.assertEqual(receipt["blobs"][path], blob)
        self.assertEqual(receipt["sha256"][path], hashlib.sha256(b"w1-changed\n").hexdigest())
        self.assertEqual(receipt["replace_refs_present"], 0)

    def test_replace_refs_are_inert(self):
        path = "_infrastructure/howdy-acceptance/fixture/marker.w1"
        blob = git(self.repo, "rev-parse", f"{self.commits['w1']}:{path}").decode().strip()
        evil = Path(self.tmp) / "evil"
        evil.write_text("w1-replaced\n")
        evil_blob = git(self.repo, "hash-object", "-w", str(evil)).decode().strip()
        git(self.repo, "replace", blob, evil_blob)
        # The replacement is live for ordinary Git reads...
        self.assertEqual(git(self.repo, "show", f"{self.commits['w1']}:{path}"), b"w1-replaced\n")
        # ...and inert here.
        files, receipt = source.export(self.repo, self.commits["w1"], [path])
        self.assertEqual(files[path], b"w1-changed\n")
        self.assertEqual(receipt["replace_refs_present"], 1)

    def test_a_replaced_commit_is_inert(self):
        git(self.repo, "replace", self.commits["w1"], self.commits["w2"])
        sources = bc.load_sources(self.repo, self.commits)
        self.assertEqual(sources["w1"]["marker"], "w1-changed")

    def test_inherited_git_environment_is_ignored(self):
        other = Path(self.tmp) / "other"
        git(self.tmp, "init", "-q", str(other))  # an empty repository: none of the commits exist there
        with mock.patch.dict(os.environ, {"GIT_DIR": str(other / ".git"), "GIT_OBJECT_DIRECTORY": str(other),
                                          "GIT_REPLACE_REF_BASE": "refs/heads/"}):
            files, _ = source.export(self.repo, self.commits["w1"], ["_infrastructure/howdy-acceptance/fixture/app.py"])
        self.assertEqual(files["_infrastructure/howdy-acceptance/fixture/app.py"], APP)

    def test_a_partial_clone_never_fetches_a_missing_object(self):
        git(self.repo, "config", "uploadpack.allowFilter", "true")
        clone = Path(self.tmp) / "partial"
        git(self.tmp, "-c", "protocol.file.allow=always", "clone", "-q", "--no-checkout", "--filter=blob:none",
            self.repo.resolve().as_uri(), str(clone))
        packs = sorted((clone / ".git/objects/pack").iterdir())
        with self.assertRaises(source.SourceError):
            source.export(clone, self.commits["w1"], ["_infrastructure/howdy-acceptance/fixture/app.py"])
        self.assertEqual(sorted((clone / ".git/objects/pack").iterdir()), packs, "nothing was fetched")

    def test_bytes_that_do_not_hash_to_their_id_are_refused(self):
        real = source.git

        def tampered(repo, *args):
            data = real(repo, *args)
            return data + b"#" if args[:2] == ("cat-file", "blob") else data

        with mock.patch.object(source, "git", tampered):
            with self.assertRaisesRegex(source.SourceError, "does not hash"):
                source.export(self.repo, self.commits["w1"], ["_infrastructure/howdy-acceptance/fixture/app.py"])

    def test_refuses_short_ids_tags_unsafe_paths_and_non_regular_files(self):
        fixture = self.repo / "_infrastructure/howdy-acceptance/fixture"
        os.symlink("app.py", fixture / "link")
        (fixture / "run.sh").write_text("#!/bin/sh\n")
        os.chmod(fixture / "run.sh", 0o755)  # nosemgrep: insecure-file-permissions -- an executable the export must refuse
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "odd files")
        head = git(self.repo, "rev-parse", "HEAD").decode().strip()
        git(self.repo, "tag", "-a", "-m", "t", "t1")
        tag = git(self.repo, "rev-parse", "t1").decode().strip()
        for commit, path in ((head[:12], "x"), (tag, "_infrastructure/howdy-acceptance/fixture/app.py"),
                             (head, "../etc/passwd"), (head, "_infrastructure//x"),
                             (head, "_infrastructure/howdy-acceptance/fixture/link"),
                             (head, "_infrastructure/howdy-acceptance/fixture/run.sh"),
                             (head, "_infrastructure/howdy-acceptance/fixture"),
                             (head, "_infrastructure/howdy-acceptance/fixture/missing")):
            with self.subTest(commit=commit[:12], path=path):
                with self.assertRaises(source.SourceError):
                    source.export(self.repo, commit, [path])

    def test_load_sources_refuses_one_commit_for_both_slots(self):
        with self.assertRaisesRegex(bc.Stop, "different worker commits"):
            bc.load_sources(self.repo, {"w1": self.commits["w1"], "w2": self.commits["w1"]})


class LifecycleTests(Harness):
    def test_full_two_slot_lifecycle(self):
        self.assertEqual(self.run_client(), 0)
        self.assertFalse((self.scope / "reservation").exists(), "a clean run releases its reservation")
        events = [e["event"] for e in self.journal()]
        self.assertEqual(events[0], "start")
        self.assertEqual(events[-1], "complete")
        self.assertEqual(events.count("sent"), events.count("ok"))
        verbs = [r["verb"] for r in self.broker.sent]
        self.assertEqual(verbs[0], "inventory")
        self.assertEqual(verbs[-1], "inventory")
        self.assertEqual(verbs.count("stage"), 2)
        self.assertEqual(sum(1 for r in self.broker.sent if r.get("target") == "peer"), 6)
        self.assertEqual(self.broker.slots, {})
        self.assertIn("PASS w1 back up on its retained volume", self.out.getvalue())
        self.assertIn("PASS w1 serves its own marker, boots=3", self.out.getvalue())

    def test_journal_never_holds_file_contents_or_probe_output(self):
        self.run_client()
        text = "".join(json.dumps(e) for e in self.journal())
        self.assertNotIn(base64.b64encode(APP).decode()[:40], text)
        self.assertNotIn("w1-changed", text)
        self.assertNotIn("howdy w1", text)

    def test_no_transport_refuses_before_reserving(self):
        with self.assertRaisesRegex(bc.Stop, "no live transport"):
            bc.run(None, self.ledger(), self.sources, out=self.out)
        self.assertFalse(self.state.exists())
        self.assertFalse(self.scope.exists())

    def test_cli_run_has_no_transport(self):
        argv = ["run", "--repo", str(self.repo), "--commit-w1", self.commits["w1"],
                "--commit-w2", self.commits["w2"], "--state-dir", str(self.state)]
        with mock.patch("sys.stderr", io.StringIO()) as err:
            self.assertEqual(bc.main(argv), 2)
        self.assertIn("no_transport", err.getvalue())
        self.assertFalse(self.state.exists())


class StopTests(Harness):
    def assert_stopped(self, code, last_verb, last_slot=None):
        self.assertEqual(self.run_client(), 1)
        self.assertTrue((self.scope / "reservation").exists(), "a stopped run keeps its reservation")
        last = self.broker.sent[-1]
        self.assertEqual((last["verb"], last.get("slot")), (last_verb, last_slot), "nothing is sent after the stop")
        stopped = [e for e in self.journal() if e["event"] == "stopped"]
        self.assertEqual([s["code"] for s in stopped], [code])
        for verb in ("down", "purge"):
            self.assertNotIn(verb, [r["verb"] for r in self.broker.sent], "no automatic cleanup")

    def test_refusal(self):
        self.broker.fail[("stage", "w2")] = lambda b, r: b.refuse(r, "base_image_mismatch")
        self.assert_stopped("refused", "stage", "w2")

    def test_unavailable(self):
        self.broker.fail[("up", "w1")] = lambda b, r: b.refuse(r, "reconcile_required", 4)
        self.assert_stopped("unavailable", "up", "w1")

    def test_unknown_transport_outcome(self):
        def lost(b, r):
            raise TimeoutError("ssh timed out")
        self.broker.fail[("stage", "w1")] = lost
        self.assert_stopped("unknown_outcome", "stage", "w1")
        self.assertEqual(self.journal()[-2]["event"], "unknown")

    def test_response_for_another_request(self):
        def other(b, r):
            code, resp = 0, {"ok": True, "v": 1, "request_id": "00000000-0000-4000-8000-000000000000",
                             "result": {"resources": []}}
            return code, resp
        self.broker.fail[("inventory", None)] = other
        self.assert_stopped("response_mismatch", "inventory")

    def test_exit_code_disagrees_with_ok(self):
        self.broker.fail[("stop", "w1")] = lambda b, r: (3, {"ok": True, "v": 1, "request_id": r["request_id"],
                                                             "result": {"state": "exited"}})
        self.assert_stopped("response_mismatch", "stop", "w1")

    def test_stage_built_other_bytes(self):
        def wrong(b, r):
            code, resp = 0, {"ok": True, "v": 1, "request_id": r["request_id"], "result": b.v_stage(r)}
            resp["result"]["files_sha256"]["app.py"] = "0" * 64
            return code, resp
        self.broker.fail[("stage", "w1")] = wrong
        self.assert_stopped("response_mismatch", "stage", "w1")

    def test_stage_built_another_revision(self):
        def wrong(b, r):
            result = b.v_stage(r)
            result["revision"] = "f" * 40
            return 0, {"ok": True, "v": 1, "request_id": r["request_id"], "result": result}
        self.broker.fail[("stage", "w1")] = wrong
        self.assert_stopped("response_mismatch", "stage", "w1")

    def test_a_failed_send_is_never_repeated(self):
        real, calls = self.broker, []

        def flaky(payload):
            calls.append(json.loads(payload)["verb"])
            if calls.count("stage") == 1 and calls[-1] == "stage":
                raise BrokenPipeError
            return real(payload)

        self.assertEqual(self.run_client(approve(flaky, self.sources)), 1)
        self.assertEqual(calls, ["inventory", "stage"], "the run stops at the failed send")

    def test_a_refusal_that_is_not_an_object_is_a_mismatch(self):
        for refusal in (["bad"], "bad", None, {"message": "no code"}):
            with self.subTest(refusal=refusal):
                self.tearDown_state()
                self.broker.fail[("stage", "w2")] = lambda b, r, f=refusal: (
                    3, {"ok": False, "v": 1, "request_id": r["request_id"], "refusal": f})
                self.assert_stopped("response_mismatch", "stage", "w2")
                self.assertEqual(self.journal()[-2]["event"], "mismatch")

    def test_malformed_up_and_status_results_are_mismatches(self):
        def up_with(**change):
            def hook(b, r):
                result = b.v_up(r)
                for k, v in change.items():
                    if v is None:
                        result.pop(k)
                    else:
                        result[k] = v
                return self.ok(r, result)
            return hook
        cases = {
            "up containers not an object": (("up", "w1"), up_with(containers=["bad"])),
            "up without a state": (("up", "w1"), up_with(state=None)),
            "status container not an object": (("status", "w2"),
                                               lambda b, r: self.ok(r, {"containers": {"app": 1}})),
            "status container without a state": (("status", "w2"),
                                                 lambda b, r: self.ok(r, {"containers": {"app": {"id": "x"}}})),
        }
        for label, ((verb, slot), hook) in cases.items():
            with self.subTest(label):
                self.tearDown_state()
                self.broker.fail[(verb, slot)] = hook
                self.assert_stopped("response_mismatch", verb, slot)

    def test_an_empty_status_is_still_valid(self):
        self.assertIsNone(bc.check_result("status", {}, {"containers": {}}, {}))

    def test_isolation_failure(self):
        self.broker.peer_reachable = True
        self.assert_stopped("expectation_failed", "probe", "w1")

    def test_a_wrong_marker_stops_at_once_even_if_the_next_answer_is_right(self):
        self.on_self_http("w1", [(0, "200 howdy w1 w2-changed boots=1\n")])
        self.assert_stopped("wrong_identity", "probe", "w1")
        self.assertEqual(len(self.self_http("w1")), 1, "a wrong answer is never polled past")
        self.assertNotIn("w2-changed", "".join(json.dumps(e) for e in self.journal()))
        self.assertNotIn("w1-changed", "".join(json.dumps(e) for e in self.journal()),
                         "the expected marker is kept as a hash too")
        self.assertNotIn("w1-changed", self.out.getvalue())

    def test_a_peer_identity_stops_at_once(self):
        self.on_self_http("w1", [(0, "200 howdy w2 w2-baseline boots=1\n")])
        self.assert_stopped("wrong_identity", "probe", "w1")

    def test_a_wrong_boot_count_stops_at_once(self):
        self.on_self_http("w1", [(0, "200 howdy w1 w1-changed boots=7\n")])
        self.assert_stopped("wrong_identity", "probe", "w1")

    def test_not_ready_answers_are_polled_until_the_right_one(self):
        self.on_self_http("w1", [(1, "URLError\n"), (1, "ConnectionRefusedError\n")])
        self.assertEqual(self.run_client(), 0)
        self.assertGreaterEqual(len(self.self_http("w1")), 3)

    def test_an_unrecognized_http_failure_stops_at_once(self):
        for answer in ((1, "HTTPError\n"), (1, "URLError extra\n"), (2, "URLError\n"), (137, "")):
            with self.subTest(answer=answer):
                self.tearDown_state()
                self.on_self_http("w1", [answer])
                self.assert_stopped("expectation_failed", "probe", "w1")
                self.assertEqual(len(self.self_http("w1")), 1)

    def test_never_ready_stops_after_the_last_poll(self):
        self.on_self_http("w1", [(1, "TimeoutError\n")] * bc.HTTP_ATTEMPTS)
        self.assert_stopped("expectation_failed", "probe", "w1")
        self.assertEqual(len(self.self_http("w1")), bc.HTTP_ATTEMPTS)
        self.assertNotIn("w1-changed", "".join(json.dumps(e) for e in self.journal()))

    def test_non_empty_starting_inventory(self):
        self.broker.extra.append({"kind": "image", "id": "sha256:" + "e" * 64, "slot": "w1",
                                  "name": None, "role": "image"})
        self.assert_stopped("expectation_failed", "inventory")
        self.assertEqual(len(self.broker.sent), 1)


class ReservationTests(Harness):
    def test_a_second_run_is_refused_while_reserved(self):
        self.broker.fail[("stage", "w1")] = lambda b, r: b.refuse(r, "base_image_mismatch")
        self.run_client()
        sent = len(self.broker.sent)
        with self.assertRaisesRegex(bc.Stop, "holds the reservation"):
            self.run_client()
        self.assertEqual(len(self.broker.sent), sent)

    def test_an_unreadable_reservation_blocks_runs_and_is_reported(self):
        os.mkdir(self.scope, 0o700)
        for text in (b"", b"{", b"[1]", b"\xff"):
            with self.subTest(text=text):
                (self.scope / "reservation").write_bytes(text)
                with self.assertRaisesRegex(bc.Stop, "unreadable reservation file holds the reservation"):
                    self.run_client()
                report = bc.recover(self.ledger(), self.broker)
                self.assertIn("unreadable", report["verdict"])
                self.assertEqual(self.broker.sent, [])
                self.assertEqual((self.scope / "reservation").read_bytes(), text)

    def test_concurrent_reservations_have_one_winner(self):
        os.mkdir(self.state, 0o700)
        barrier, results = threading.Barrier(8), []

        def attempt(i):
            ledger = self.ledger()
            barrier.wait()
            try:
                ledger.reserve(f"run-{i}", {}, str(uuid.uuid4()))
                results.append("won")
                ledger.close()
            except bc.Stop:
                results.append("refused")

        threads = [threading.Thread(target=attempt, args=(i,)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sorted(results), ["refused"] * 7 + ["won"])

    def test_another_state_directory_is_refused_while_reserved(self):
        self.broker.fail[("stage", "w1")] = lambda b, r: b.refuse(r, "base_image_mismatch")
        self.run_client()
        sent = len(self.broker.sent)
        with self.assertRaisesRegex(bc.Stop, "holds the reservation"):
            self.run_client(state=Path(self.tmp) / "other-state")
        self.assertEqual(len(self.broker.sent), sent)
        self.assertFalse(any((Path(self.tmp) / "other-state").glob("*.jsonl")), "the refused run journals nothing")

    def test_another_state_directory_is_refused_while_a_run_is_active(self):
        other, refused = approve(FakeBroker(), self.sources), []

        def mid_run(b, r):
            try:
                self.run_client(transport=other, state=Path(self.tmp) / "other-state")
            except bc.Stop as stop:
                refused.append(stop.code)
            return self.ok(r, b.v_stage(r))
        self.broker.fail[("stage", "w1")] = mid_run
        self.assertEqual(self.run_client(), 0)
        self.assertEqual(refused, ["busy"])
        self.assertEqual(other.sent, [])

    def test_a_reservation_left_in_a_state_directory_does_not_scope_runs(self):
        # Only the fixed scope reserves; a file named "reservation" in a state directory means nothing.
        os.mkdir(self.state, 0o700)
        (self.state / "reservation").write_text("{}")
        self.assertEqual(self.run_client(), 0)

    def test_the_default_scope_is_fixed_per_user(self):
        self.assertEqual(bc.Ledger(self.state).scope, bc.SCOPE_DIR)
        self.assertTrue(str(bc.SCOPE_DIR).endswith(".local/state/howdy-acceptance/atlantis-broker-v1"))
        for cmd in ("run", "recover"):
            with self.subTest(cmd), mock.patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit):
                bc.main([cmd, "--state-dir", str(self.state), "--scope", str(self.scope)]
                        + (["--commit-w1", self.commits["w1"], "--commit-w2", self.commits["w2"]] if cmd == "run" else []))

    def test_unsafe_scope_directory(self):
        os.mkdir(self.scope)
        os.chmod(self.scope, 0o755)  # nosemgrep: insecure-file-permissions -- the unsafe scope the client must refuse
        with self.assertRaisesRegex(bc.Stop, "mode 0700"):
            self.run_client()
        self.assertEqual(self.broker.sent, [])

    def test_unsafe_state_directory(self):
        os.mkdir(self.state)
        os.chmod(self.state, 0o755)  # nosemgrep: insecure-file-permissions -- the unsafe directory the client must refuse
        with self.assertRaisesRegex(bc.Stop, "mode 0700"):
            self.run_client()
        self.assertEqual(self.broker.sent, [])


class RecoveryTests(Harness):
    def interrupt_stage(self, slot="w1"):
        """The broker builds and registers the image, then the transport dies before the answer."""
        def built_then_lost(b, r):
            b.v_stage(r)
            raise ConnectionResetError("lost before the image ID came back")
        self.broker.fail[("stage", slot)] = built_then_lost
        self.assertEqual(self.run_client(), 1)
        del self.broker.fail[("stage", slot)]
        self.sent_before = len(self.broker.sent)

    def recover(self, transport="broker"):
        return bc.recover(self.ledger(), self.broker if transport == "broker" else transport)

    def inventories(self):
        return sum(1 for r in self.broker.sent if r["verb"] == "inventory")

    def test_interrupted_build_image_is_attributed_and_nothing_is_sent_but_inventory(self):
        self.interrupt_stage()
        report = self.recover()
        self.assertEqual([r["verb"] for r in self.broker.sent[self.sent_before:]], ["inventory"])
        self.assertTrue(report["clean_start"])
        (row,) = report["resources"]
        self.assertEqual((row["kind"], row["slot"], row["ownership"]), ("image", "w1", "attributed"))
        self.assertEqual(report["proposed"], [{"verb": "down", "slot": "w1"}, {"verb": "purge", "slot": "w1"}])
        self.assertIn("not sent", report["note"])
        self.assertTrue((self.scope / "reservation").exists(), "recover does not release the reservation")

    def test_two_unseen_images_are_ambiguous(self):
        self.interrupt_stage()
        self.broker.extra.append({"kind": "image", "id": "sha256:" + "d" * 64, "slot": "w1",
                                  "name": None, "role": "image"})
        report = self.recover()
        self.assertEqual({r["ownership"] for r in report["resources"]}, {"ambiguous"})
        self.assertEqual(report["proposed"], [])

    def test_a_resource_in_an_untouched_slot_is_ambiguous(self):
        self.interrupt_stage()
        self.broker.extra.append({"kind": "image", "id": "sha256:" + "c" * 64, "slot": "w2",
                                  "name": None, "role": "image"})
        report = self.recover()
        by_slot = {r["slot"]: r["ownership"] for r in report["resources"]}
        self.assertEqual(by_slot, {"w1": "attributed", "w2": "ambiguous"})
        self.assertEqual(report["proposed"], [])

    def test_no_clean_start_means_nothing_is_attributed(self):
        def lost(b, r):
            b.slots["w1"] = {"image": "sha256:" + "b" * 64}
            raise TimeoutError
        self.broker.fail[("inventory", None)] = lost
        self.assertEqual(self.run_client(), 1)
        del self.broker.fail[("inventory", None)]
        report = self.recover()
        self.assertFalse(report["clean_start"])
        self.assertEqual({r["ownership"] for r in report["resources"]}, {"ambiguous"})

    def test_attribution_needs_an_empty_starting_inventory(self):
        other = {"kind": "volume", "id": "v", "slot": "w2", "name": None, "role": "volume"}
        row = {"kind": "image", "id": IMAGE, "slot": "w1", "name": None, "role": "image"}
        not_empty = journal_of([("inventory", None, "ok", {"resources": [other]}), ("stage", "w1", "unknown", None)])
        self.assertEqual(bc.attribute(not_empty, [row])["resources"][0]["ownership"], "ambiguous")
        empty = journal_of([EMPTY, ("stage", "w1", "unknown", None)])
        self.assertEqual(bc.attribute(empty, [row])["resources"][0]["ownership"], "attributed")

    def test_owned_resources_after_a_later_stop(self):
        self.broker.peer_reachable = True
        self.run_client()
        self.broker.peer_reachable = False
        report = self.recover()
        self.assertEqual({r["ownership"] for r in report["resources"]}, {"owned"})
        self.assertEqual(len(report["proposed"]), 4)

    def test_recover_refuses_while_a_run_is_active(self):
        reports = []

        def mid_run(b, r):
            before = self.inventories()
            reports.append(self.recover())
            self.assertEqual(self.inventories(), before, "recover sent nothing during the run")
            return self.ok(r, b.v_stage(r))
        self.broker.fail[("stage", "w1")] = mid_run
        self.assertEqual(self.run_client(), 0)
        (report,) = reports
        self.assertIn("busy", report["verdict"])
        self.assertNotIn("proposed", report)

    def test_a_run_cannot_start_while_recovery_reads(self):
        self.interrupt_stage()
        started = []
        real = self.broker

        def inventory_then_try_a_run(payload):
            try:
                bc.run(approve(FakeBroker(), self.sources), self.ledger(Path(self.tmp) / "other"), self.sources, out=io.StringIO())
            except bc.Stop as stop:
                started.append(stop.code)
            return real(payload)
        inventory_then_try_a_run.approval, inventory_then_try_a_run.check = self.broker.approval, self.broker.check
        bc.recover(self.ledger(), inventory_then_try_a_run)
        self.assertEqual(started, ["busy"])

    def test_recover_from_another_state_directory_reads_nothing(self):
        self.interrupt_stage()
        other = Path(self.tmp) / "other-state"
        os.mkdir(other, 0o700)
        report = bc.recover(self.ledger(other), self.broker)
        self.assertIn("another state directory", report["verdict"])
        self.assertEqual(len(self.broker.sent), self.sent_before)

    def test_a_refused_stage_then_an_unrelated_resource_is_ambiguous(self):
        self.broker.fail[("stage", "w1")] = lambda b, r: b.refuse(r, "base_image_mismatch")
        self.assertEqual(self.run_client(), 1)
        del self.broker.fail[("stage", "w1")]
        self.broker.extra.append({"kind": "image", "id": "sha256:" + "9" * 64, "slot": "w1",
                                  "name": None, "role": "image"})
        report = self.recover()
        self.assertEqual(report["unresolved"], [])
        self.assertEqual([a["verb"] for a in report["answered_no"]], ["stage"])
        self.assertEqual({r["ownership"] for r in report["resources"]}, {"ambiguous"})
        self.assertEqual(report["proposed"], [])

    def test_an_unavailable_up_then_a_resource_is_ambiguous(self):
        def partly(b, r):
            b.slots["w1"]["container"] = "8" * 64
            return b.refuse(r, "reconcile_required", 4)
        self.broker.fail[("up", "w1")] = partly
        self.assertEqual(self.run_client(), 1)
        report = self.recover()
        by_kind = {r["kind"]: r["ownership"] for r in report["resources"]}
        self.assertEqual(by_kind, {"image": "owned", "container": "ambiguous"})
        self.assertEqual(report["proposed"], [])

    def test_an_id_seen_for_another_slot_or_kind_is_ambiguous(self):
        entries = journal_of([EMPTY, staged("w1")])

        def row(slot, kind):
            return {"kind": kind, "id": IMAGE, "slot": slot, "name": None, "role": kind}
        self.assertEqual(bc.attribute(entries, [row("w1", "image")])["resources"][0]["ownership"], "owned")
        for slot, kind in (("w2", "image"), ("w1", "volume")):
            with self.subTest(slot=slot, kind=kind):
                (got,) = bc.attribute(entries, [row(slot, kind)])["resources"]
                self.assertEqual(got["ownership"], "ambiguous")

    def test_a_wrong_slot_id_in_inventory_is_not_cleaned_up(self):
        self.broker.peer_reachable = True
        self.run_client()
        self.broker.peer_reachable = False
        w1_image = self.broker.slots["w1"]["image"]
        self.broker.slots["w2"]["image"] = w1_image  # the broker reports w1's image under w2
        report = self.recover()
        by = {(r["slot"], r["kind"]): r["ownership"] for r in report["resources"]}
        self.assertEqual(by[("w2", "image")], "ambiguous")
        self.assertEqual(report["proposed"], [])

    def test_malformed_inventory_rows_fail_closed(self):
        bad_rows = [
            {"kind": "secret", "id": "x", "slot": "w1", "name": None, "role": "x"},
            {"kind": ["image"], "id": "x", "slot": "w1", "name": None, "role": "x"},
            {"kind": "image", "id": 5, "slot": "w1", "name": None, "role": "x"},
            {"kind": "image", "id": "", "slot": "w1", "name": None, "role": "x"},
            {"kind": "image", "id": "x", "slot": "w3", "name": None, "role": "x"},
            {"kind": "image", "id": "x", "slot": "w1", "name": 3, "role": "x"},
            {"kind": "image", "id": "x", "slot": "w1", "name": None},
            "image",
        ]
        self.interrupt_stage()
        for bad in bad_rows:
            with self.subTest(bad=bad):
                self.broker.extra[:] = [bad]
                before = len(self.broker.sent)
                report = self.recover()
                self.assertIn("inventory not available", report["verdict"])
                self.assertNotIn("proposed", report)
                self.assertEqual(len(self.broker.sent), before + 1)
                (got,) = [r for r in bc.attribute(self.journal(), [bad])["resources"]]
                self.assertEqual(got["ownership"], "ambiguous")

    def test_malformed_inventory_response_types_fail_closed(self):
        self.interrupt_stage()
        for result in ({"resources": "none"}, {"resources": None}, {}, {"resources": [None]}):
            with self.subTest(result=result):
                self.broker.fail[("inventory", None)] = lambda b, r, result=result: self.ok(r, result)
                report = self.recover()
                self.assertIn("inventory not available", report["verdict"])
                self.assertNotIn("proposed", report)
        self.broker.fail[("inventory", None)] = lambda b, r: (0, {"ok": True, "v": 1,
                                                                  "request_id": r["request_id"], "result": []})
        self.assertIn("inventory not available", self.recover()["verdict"])

    def test_a_malformed_journal_fails_closed(self):
        self.interrupt_stage()
        run_id = self.ledger().reservation()["run_id"]
        path = self.state / f"{run_id}.jsonl"
        good = path.read_text()
        for extra in ('{"seq": 9, "event": "ok"}', "5", '"text"', "null", "[1, 2]"):
            with self.subTest(extra=extra):
                path.write_text(good + extra + "\n")
                before = len(self.broker.sent)
                report = self.recover()
                self.assertIn("journal is malformed", report["verdict"])
                self.assertEqual(len(self.broker.sent), before, "nothing is sent for a malformed journal")
                self.assertEqual(path.read_text(), good + extra + "\n", "nothing is appended either")

    def test_a_truncated_recovery_journal_fails_closed(self):
        self.interrupt_stage()
        self.recover()
        run_id = self.ledger().reservation()["run_id"]
        path = self.state / f"{run_id}.jsonl"
        lines = path.read_text().splitlines(keepends=True)
        self.assertEqual([json.loads(x)["event"] for x in lines[-3:]], ["recover", "sent", "ok"])
        cut = "".join(lines[:-1])  # the process died after recovery sent its inventory
        path.write_text(cut)
        before = len(self.broker.sent)
        report = self.recover()
        self.assertIn("journal is malformed", report["verdict"])
        self.assertIn("recovery's request had no outcome", report["verdict"])
        self.assertEqual(len(self.broker.sent), before, "nothing is sent for a truncated recovery")
        self.assertEqual(path.read_text(), cut, "nothing is appended either")

    def test_malformed_field_types_fail_closed_through_recover(self):
        self.interrupt_stage()
        run_id = self.ledger().reservation()["run_id"]
        path = self.state / f"{run_id}.jsonl"
        good = [json.loads(x) for x in path.read_text().splitlines()]
        sent2 = next(i for i, e in enumerate(good) if e["event"] == "sent" and e["seq"] == 2)
        out1 = next(i for i, e in enumerate(good) if e["event"] == "ok" and e["seq"] == 1)
        for label, (i, change) in {
            "a list verb": (sent2, {"verb": ["stage"]}),
            "a dict verb": (sent2, {"verb": {"stage": 1}}),
            "a list slot": (sent2, {"slot": ["w1"]}),
            "a dict slot": (sent2, {"slot": {"w1": 1}}),
            "a boolean outcome number": (out1, {"seq": True}),
            "a float outcome number": (out1, {"seq": 1.0}),
        }.items():
            with self.subTest(label):
                entries = [dict(e, **change) if n == i else e for n, e in enumerate(good)]
                text = "".join(json.dumps(e, sort_keys=True) + "\n" for e in entries)
                path.write_text(text)
                before = len(self.broker.sent)
                report = self.recover()
                self.assertIn("journal is malformed", report["verdict"])
                self.assertEqual(len(self.broker.sent), before)
                self.assertEqual(path.read_text(), text)

    def test_a_completed_run_whose_release_was_lost_is_reported_without_sending(self):
        with mock.patch.object(bc.Ledger, "release", lambda ledger: ledger.close()):
            self.assertEqual(self.run_client(), 0)
        run_id = self.ledger().reservation()["run_id"]
        path = self.state / f"{run_id}.jsonl"
        before, sent = path.read_text(), len(self.broker.sent)
        for _ in range(2):  # repeatable: nothing is appended
            report = bc.recover(self.ledger(), self.broker)
            self.assertIn("completed", report["verdict"])
            self.assertNotIn("proposed", report)
            self.assertEqual(len(self.broker.sent), sent)
            self.assertEqual(path.read_text(), before)
        with self.assertRaisesRegex(bc.Stop, "holds the reservation"):
            self.run_client()

    def test_a_complete_line_without_an_empty_final_inventory_is_not_called_complete(self):
        with mock.patch.object(bc.Ledger, "release", lambda ledger: ledger.close()):
            self.assertEqual(self.run_client(), 0)
        run_id = self.ledger().reservation()["run_id"]
        path = self.state / f"{run_id}.jsonl"
        tail = [{"event": "complete"}]
        row = {"kind": "image", "id": IMAGE, "slot": "w1", "name": None, "role": "image"}
        for label, steps in {
            "no requests": [],
            "a non-empty final inventory": [("inventory", None, "ok", {"resources": [row]})],
            "a stage after the empty inventory": [EMPTY, staged()],
        }.items():
            with self.subTest(label):
                text = "".join(json.dumps(e, sort_keys=True) + "\n" for e in journal_of(steps, run_id, tail))
                path.write_text(text)
                sent = len(self.broker.sent)
                report = bc.recover(self.ledger(), self.broker)
                self.assertIn("does not end with an empty inventory", report["verdict"])
                self.assertEqual(len(self.broker.sent), sent)
                self.assertEqual(path.read_text(), text)

    def test_a_failed_journal_write_releases_the_scope_lock(self):
        real = bc.Ledger.record
        for event in ("start", "stopped", "complete"):
            with self.subTest(event=event):
                self.tearDown_state()
                if event == "stopped":
                    self.broker.fail[("stage", "w1")] = lambda b, r: b.refuse(r, "base_image_mismatch")

                def failing(ledger, entry, event=event):
                    if entry.get("event") == event:
                        raise OSError("disk full")
                    return real(ledger, entry)
                ledger = self.ledger()
                with mock.patch.object(bc.Ledger, "record", failing):
                    with self.assertRaises(OSError):
                        bc.run(self.broker, ledger, self.sources, sleep=lambda _: None, out=self.out)
                # The caller keeps `ledger` open, yet the lock is free: recovery is not refused as busy.
                self.assertNotIn("busy", bc.recover(self.ledger())["verdict"])
                self.assertTrue((self.scope / "reservation").exists(), "the reservation stays")

    def test_a_failing_journal_close_still_releases_the_scope_lock(self):
        ledger = self.ledger()
        ledger.reserve(RUN_ID, {}, str(uuid.uuid4()))
        real = ledger.journal
        broken = mock.Mock(closed=False)
        broken.close.side_effect = OSError("flush failed")
        ledger.journal = broken
        with self.assertRaises(OSError):
            ledger.close()
        real.close()
        self.assertNotIn("busy", bc.recover(self.ledger())["verdict"])
        self.assertTrue((self.scope / "reservation").exists(), "the reservation stays")

    def test_a_failing_release_still_releases_the_scope_lock(self):
        real_unlink, real_sync = os.unlink, bc.Ledger._sync_dir
        for where in ("unlink", "sync"):
            with self.subTest(where=where):
                self.tearDown_state()
                unlinked = []

                def unlink(path, *a, **k):
                    if where == "unlink":
                        raise OSError("read-only")
                    real_unlink(path, *a, **k)
                    unlinked.append(path)

                def sync(path):
                    if unlinked:
                        raise OSError("fsync failed")
                    return real_sync(path)
                ledger = self.ledger()
                with mock.patch.object(bc.os, "unlink", unlink), mock.patch.object(bc.Ledger, "_sync_dir", staticmethod(sync)):
                    with self.assertRaises(OSError):
                        bc.run(self.broker, ledger, self.sources, sleep=lambda _: None, out=self.out)
                self.assertNotIn("busy", bc.recover(self.ledger())["verdict"])

    def test_an_unreadable_journal_is_not_reported_as_absent(self):
        self.interrupt_stage()
        run_id = self.ledger().reservation()["run_id"]
        path = self.state / f"{run_id}.jsonl"
        os.chmod(path, 0)
        if os.access(path, os.R_OK):
            os.chmod(path, 0o600)
            self.skipTest("running with privileges that ignore file modes")
        sent = len(self.broker.sent)
        report = bc.recover(self.ledger(), self.broker)
        self.assertIn("cannot be read", report["verdict"])
        self.assertNotIn("no request was sent", report["verdict"])
        self.assertEqual(len(self.broker.sent), sent)
        os.chmod(path, 0o600)
        path.unlink()
        verdict = bc.recover(self.ledger(), self.broker)["verdict"]
        self.assertIn("has no journal", verdict)
        self.assertIn("requests may have been sent", verdict)
        self.assertNotIn("no request was sent", verdict)
        self.assertEqual(len(self.broker.sent), sent, "nothing is sent for a missing journal either")

    def test_any_refused_or_unavailable_request_blocks_attribution(self):
        row = {"kind": "image", "id": "sha256:" + "b" * 64, "slot": "w1", "name": None, "role": "image"}
        self.assertEqual(bc.attribute(journal_of([EMPTY, ("stage", "w1", "unknown", None)]), [row])
                         ["resources"][0]["ownership"], "attributed")
        for event in ("refused", "unavailable"):
            with self.subTest(event=event):
                # Hand-checked attribution logic, bypassing the journal's one-final-outcome rule.
                requests = [{"seq": 1, "verb": "inventory", "slot": None, "outcome": "ok",
                             "result": {"resources": []}, "request_id": "r1"},
                            {"seq": 2, "verb": "stage", "slot": "w2", "outcome": event, "result": None,
                             "request_id": "r2"},
                            {"seq": 3, "verb": "stage", "slot": "w1", "outcome": "unknown", "result": None,
                             "request_id": "r3"}]
                with mock.patch.object(bc, "validate_journal", return_value=requests):
                    self.assertEqual(bc.attribute([], [row])["resources"][0]["ownership"], "ambiguous")

    def test_a_journal_that_is_not_the_reserved_run_reads_nothing(self):
        self.interrupt_stage()
        run_id = self.ledger().reservation()["run_id"]
        path = self.state / f"{run_id}.jsonl"
        lines = path.read_text().splitlines()
        first = json.loads(lines[0])
        for changed in (dict(first, run_id="another-run"), dict(first, event="pass")):
            with self.subTest(changed=changed):
                path.write_text("\n".join([json.dumps(changed)] + lines[1:]) + "\n")
                report = self.recover()
                self.assertIn("journal is malformed", report["verdict"])
                self.assertEqual(len(self.broker.sent), self.sent_before)

    def assert_bad(self, entries, why):
        with self.assertRaisesRegex(bc.Stop, why):
            bc.validate_journal(entries, RUN_ID)

    def test_the_client_journal_validates(self):
        self.interrupt_stage()
        run_id = self.ledger().reservation()["run_id"]
        requests = bc.validate_journal(self.journal(), run_id)
        self.assertEqual([(r["verb"], r["outcome"]) for r in requests], [("inventory", "ok"), ("stage", "unknown")])
        self.recover()
        self.recover()  # recovery lines are valid journal lines for the next recovery
        self.assertEqual(len(bc.validate_journal(self.journal(), run_id)), 2)

    def test_scalar_and_non_object_lines_are_rejected(self):
        for line in (5, "text", None, [1], True):
            with self.subTest(line=line):
                self.assert_bad(journal_of([EMPTY]) + [line], "not an object")
                self.assert_bad([line] + journal_of([EMPTY])[1:], "not an object")

    def test_duplicate_or_conflicting_sequence_events_are_rejected(self):
        base = journal_of([EMPTY, staged()])
        sent2, ok2 = base[3], base[4]
        cases = {
            "duplicate send": base[:4] + [sent2] + base[4:],
            "duplicate outcome": base + [ok2],
            "a reused number": base + [dict(sent2, request_id="00000000-0000-4000-8000-000000000099")],
            "a skipped number": base[:3] + [dict(sent2, seq=3), dict(ok2, seq=3)],
            "a non-integer number": base[:3] + [dict(sent2, seq="2"), dict(ok2, seq="2")],
            "a boolean number": [base[0], dict(base[1], seq=True), dict(base[2], seq=True)],
            "a boolean send number": [base[0], dict(base[1], seq=True), base[2]],
            "a boolean final unanswered send": [base[0], dict(base[1], seq=True)],
            "an outcome before its send": base[:3] + [ok2, sent2],
            "two starts": base + [base[0]],
            "a start that is not first": base[1:],
        }
        unknown2 = {k: v for k, v in ok2.items() if k != "result"}
        cases["a second, conflicting outcome"] = base + [dict(unknown2, event="unknown", error="x")]
        for label, entries in cases.items():
            with self.subTest(label):
                self.assert_bad(entries, "malformed")

    def test_mismatched_outcome_bindings_are_rejected(self):
        base = journal_of([EMPTY, staged()])
        ok2 = base[4]
        for label, changed in {
            "request ID": dict(ok2, request_id="00000000-0000-4000-8000-000000000077"),
            "verb": dict(ok2, verb="up"),
            "slot": dict(ok2, slot="w2"),
            "run": dict(ok2, run_id="22222222-2222-4222-8222-222222222222"),
            "sequence number": dict(ok2, seq=3),
        }.items():
            with self.subTest(label):
                self.assert_bad(base[:4] + [changed], "differs from its send|another run|no matching")
        for seq in (True, 1.0):
            with self.subTest(outcome_seq=seq):
                self.assert_bad(base[:2] + [dict(base[2], seq=seq)], "no matching")
        for label, change in {"list verb": {"verb": ["stage"]}, "dict verb": {"verb": {}},
                              "list slot": {"slot": ["w1"]}, "dict slot": {"slot": {}}}.items():
            with self.subTest(label):
                self.assert_bad(base[:3] + [dict(base[3], **change)], "verb or slot is invalid")
        bad_revision = dict(ok2, result=dict(ok2["result"], revision="b" * 40))
        self.assert_bad(base[:4] + [bad_revision], "another revision")
        for files in ({"app.py": "0" * 64}, None):
            with self.subTest(files_sha256=files):
                changed = dict(ok2, result=dict(ok2["result"], files_sha256=files))
                self.assert_bad(base[:4] + [changed], "other file bytes")
        stopped = journal_of([EMPTY, staged(), ("stop", "w1", "ok", {"state": "exited"})])
        self.assertEqual(len(bc.validate_journal(stopped, RUN_ID)), 3)
        for verb, result in (("stop", {}), ("start", {"state": 1}), ("down", {"removed": [1], "retained": []}),
                             ("purge", {}), ("status", {"containers": {"app": 1}}),
                             ("up", {"containers": {"app": "x"}})):
            with self.subTest(verb=verb):
                self.assert_bad(journal_of([EMPTY, (verb, "w1", "ok", result)]), "result is malformed")

    def test_a_fabricated_owned_resource_or_clean_start_is_rejected(self):
        fabricated = {
            "an ok with no send": journal_of([EMPTY]) + [{"seq": 2, "run_id": RUN_ID, "event": "ok", "verb": "stage",
                                                         "slot": "w1", "request_id": "00000000-0000-4000-8000-000000000002",
                                                         "result": {"image_id": IMAGE, "revision": "a" * 40}}],
            "an ok after a refusal": journal_of([EMPTY, ("stage", "w1", "refused", None), staged("w2")]),
            "a clean start after the fact": journal_of([("stage", "w1", "unknown", None), EMPTY]),
            "a malformed ok result": journal_of([EMPTY, ("stage", "w1", "ok", {"image_id": "nope", "revision": "a" * 40})]),
            "a non-object result": journal_of([EMPTY, ("up", "w1", "ok", [])]),
            "inventory with a bad row": journal_of([("inventory", None, "ok", {"resources": [{"kind": "x"}]})]),
            "an extra field": [dict(e, extra=1) if e.get("event") == "ok" else e for e in journal_of([EMPTY])],
            "a stage sent with no slot": journal_of([EMPTY, ("stage", None, "unknown", None)]),
            "an unknown verb": journal_of([EMPTY, ("exec", "w1", "unknown", None)]),
            "an unknown event": journal_of([EMPTY]) + [{"run_id": RUN_ID, "event": "cleanup"}],
            "a non-UUID request ID": [dict(e, request_id="x") if "request_id" in e else e for e in journal_of([EMPTY])],
        }
        for label, entries in fabricated.items():
            with self.subTest(label):
                self.assert_bad(entries, "malformed")

    def test_only_the_final_send_may_be_unanswered(self):
        self.assertEqual(bc.validate_journal(journal_of([EMPTY, ("stage", "w1", None, None)]), RUN_ID)[-1]["outcome"],
                         None)
        self.assertEqual(len(bc.validate_journal(journal_of([EMPTY, ("stage", "w1", None, None)],
                                                            tail=[{"event": "recover", "at": "t"}]), RUN_ID)), 2)
        for label, entries in {
            "two unanswered sends": journal_of([EMPTY, ("stage", "w1", None, None), ("stage", "w2", None, None)]),
            "an unanswered send then a pass": journal_of([EMPTY, ("stage", "w1", None, None)],
                                                         tail=[{"event": "pass", "label": "x"}]),
            "an unanswered send then stopped": journal_of([EMPTY, ("stage", "w1", None, None)],
                                                          tail=[{"event": "stopped", "code": "x", "detail": "x"}]),
            "a run request after recovery": journal_of([EMPTY], tail=[{"event": "recover", "at": "t"}])
                                            + journal_of([EMPTY, staged()])[3:],
            "a request after stopped": journal_of([EMPTY], tail=[{"event": "stopped", "code": "x", "detail": "x"}])
                                       + journal_of([EMPTY, staged()])[3:],
            "a recovery's unanswered inventory": journal_of([EMPTY], tail=[{"event": "recover", "at": "t"}])
                                                  + [journal_of([EMPTY, EMPTY])[3], {"run_id": RUN_ID, "event": "recover", "at": "t"}],
            "a recovery's unanswered inventory at the end": journal_of([EMPTY], tail=[{"event": "recover", "at": "t"}])
                                                            + [journal_of([EMPTY, EMPTY])[3]],
            "complete after a refusal": journal_of([EMPTY, ("stage", "w1", "refused", None)],
                                                   tail=[{"event": "complete"}]),
            "a pass after a refusal": journal_of([EMPTY, ("stage", "w1", "refused", None)],
                                                 tail=[{"event": "pass", "label": "x"}]),
        }.items():
            with self.subTest(label):
                self.assert_bad(entries, "malformed")

    def test_without_a_transport_recover_reads_the_journal_only(self):
        self.interrupt_stage()
        report = self.recover(transport=None)
        self.assertEqual(len(self.broker.sent), self.sent_before)
        self.assertEqual(report["unresolved"], [{"seq": 2, "verb": "stage", "slot": "w1"}])

    def test_a_blocked_broker_stops_recovery(self):
        self.interrupt_stage()
        self.broker.fail[("inventory", None)] = lambda b, r: b.refuse(r, "reconcile_required", 4)
        report = self.recover()
        self.assertIn("owner inspects", report["verdict"])
        self.assertNotIn("proposed", report)


class IsolationTests(unittest.TestCase):
    def configs(self):
        return {slot: isolation.project(slot, str(ROOT)) for slot in isolation.SLOTS}

    def test_slot_projects_are_isolated(self):
        configs = self.configs()
        for slot, config in configs.items():
            self.assertEqual(isolation.problems(config, slot), [], slot)
        self.assertNotEqual(configs["w1"]["name"], configs["w2"]["name"])

    def test_problems_catch_pins_and_exposure(self):
        config = self.configs()["w1"]
        cases = {
            "container_name": lambda c: c["services"]["clojure"].update(container_name="clojure"),
            "fixed port": lambda c: c["services"][isolation.PROXY].update(ports=["127.0.0.1:80:80"]),
            "every interface": lambda c: c["services"][isolation.PROXY].update(ports=["0.0.0.0::80"]),
            "endpoint port": lambda c: c["services"]["clojure"].update(ports=["127.0.0.1::3000"]),
            "bind": lambda c: c["services"]["dashboard"].update(volumes=["/:/host"]),
            "name": lambda c: c.update(name="howdy-world"),
            "external net": lambda c: c.update(networks={"default": {"external": True}}),
        }
        for label, change in cases.items():
            with self.subTest(label):
                bad = json.loads(json.dumps(config))
                change(bad)
                self.assertTrue(isolation.problems(bad, "w1"))

    def test_refuses_relative_or_incomplete_worktrees(self):
        with self.assertRaises(ValueError):
            isolation.project("w1", "relative/path")
        with tempfile.TemporaryDirectory() as empty, self.assertRaises(ValueError):
            isolation.project("w1", empty)
        with self.assertRaises(ValueError):
            isolation.project("w3", str(ROOT))

    def test_scope_images_run_as_non_root(self):
        # NGINX is exempt: its master needs root for port 80 and drops workers (bin/contracts/non_root.sh).
        for context in ("clojure", "_dashboard"):
            with self.subTest(context):
                out = subprocess.run(["bash", "-c", 'source bin/contracts/non_root.sh && non_root_problem "$1"',
                                      "-", f"{context}/Dockerfile"], cwd=ROOT, capture_output=True, text=True,
                                     check=True)
                self.assertEqual(out.stdout, "")

    @unittest.skipUnless(shutil.which("docker") and subprocess.run(
        ["docker", "compose", "version"], capture_output=True, check=False).returncode == 0,
        "docker compose is not installed")
    def test_compose_normalized_configs(self):
        # Compose config is client-side; point Docker at a socket that does not exist so nothing is contacted.
        env = {k: v for k, v in os.environ.items() if not k.startswith(("DOCKER_", "COMPOSE_"))}
        env["DOCKER_HOST"] = "unix:///nonexistent/howdy-acceptance.sock"

        def normalized(*files, cwd=ROOT):
            argv = ["docker", "compose"] + [a for f in files for a in ("-f", f)] + ["config", "--format", "json"]
            return json.loads(subprocess.run(argv, cwd=cwd, env=env, capture_output=True, check=True).stdout)

        root = normalized("compose.yml")
        self.assertTrue(isolation.pinned(root), "the root project pins names or ports for the scope services")
        with tempfile.TemporaryDirectory() as tmp:
            for slot, config in self.configs().items():
                path = Path(tmp) / f"{slot}.json"
                path.write_text(json.dumps(config))
                result = normalized(str(path), cwd=tmp)
                self.assertEqual(isolation.problems(result, slot), [], slot)
                self.assertEqual(isolation.pinned(result), [], slot)


if __name__ == "__main__":
    unittest.main()
