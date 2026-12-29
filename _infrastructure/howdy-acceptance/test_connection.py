# _infrastructure/howdy-acceptance/test_connection.py
"""Offline tests of the pinned route and the owner approval. Nothing here connects anywhere.

The connection is the real one; only its last step, starting SSH, is replaced by an in-memory
broker or by a local stand-in program. `ssh -G` prints SSH's effective settings without connecting.
"""
import base64
import hashlib
import io
import json
import os
import stat
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import broker_client as bc
import connection
from test_offline import Harness, approval_record

HOST_KEY = "ssh-ed25519 " + base64.b64encode(b"\0\0\0\x0bssh-ed25519\0\0\0\x20" + b"k" * 32).decode()


class ConnectionCase(Harness):
    def setUp(self):
        super().setUp()
        self.top = os.path.realpath(self.tmp)
        self.dir = Path(self.top) / "operator"
        self.dir.mkdir(mode=0o755)
        self.key = Path(self.top) / "identity"
        self.key.touch(0o600)
        self.route = {"v": 1, "host": "broker.invalid", "port": 2222, "user": "worker", "host_key": HOST_KEY,
                      "identity_file": str(self.key)}
        self.argvs = []
        self.install()

    def install(self, route=None, **approval):
        """Write the operator's two files, as the owner would."""
        raw = json.dumps(dict(self.route, **(route or {}))).encode()
        self.put("route.json", raw)
        record = approval_record(self.sources, **dict({"route_sha256": hashlib.sha256(raw).hexdigest()}, **approval))
        self.put("approval.json", json.dumps(record).encode())
        return record

    def put(self, name, raw):
        (self.dir / name).write_bytes(raw)
        os.chmod(self.dir / name, 0o644)

    def runner(self, argv, payload):
        self.argvs.append(argv)
        code, resp = self.broker(payload)
        return code, json.dumps(resp).encode() + b"\n"

    def connect(self):
        return connection.Connection(self.dir, uid=os.getuid(), top=self.top, runner=self.runner)

    def go(self, **kw):
        return bc.run(self.connect(), self.ledger(), self.sources, sleep=lambda _: None, out=self.out, **kw)

    def refused(self, code, action=None):
        """The action is refused with this code and nothing is sent or reserved."""
        with self.assertRaises(bc.Stop) as caught:
            (action or self.go)()
        self.assertEqual(caught.exception.code, code, caught.exception.detail)
        self.assertEqual(self.broker.sent, [])
        self.assertFalse((self.scope / "reservation").exists())


class ApprovedRunTests(ConnectionCase):
    def test_two_slot_lifecycle_over_the_pinned_route(self):
        self.assertEqual(self.go(), 0)
        self.assertEqual(self.broker.slots, {})
        self.assertEqual([r["slot"] for r in self.broker.sent if r["verb"] == "stage"], ["w1", "w2"])
        approval = connection.Approval((self.dir / "approval.json").read_bytes())
        run_id = self.journal()[0]["run_id"]
        self.assertTrue(all(r["grant"] == approval.grant(run_id) for r in self.broker.sent))
        self.assertEqual(len(self.argvs), len(self.broker.sent))
        self.assertTrue(all(a[0] == "/usr/bin/ssh" and a[-1] == "broker.invalid" for a in self.argvs))
        bc.validate_journal(self.journal(), run_id)

    def test_an_approval_works_once_after_a_clean_run(self):
        self.assertEqual(self.go(), 0)
        sent = len(self.broker.sent)
        with self.assertRaises(bc.Stop) as caught:
            self.go()
        self.assertEqual(caught.exception.code, "approval_used")
        self.assertEqual(len(self.broker.sent), sent)
        self.assertFalse((self.scope / "reservation").exists(), "a replay leaves no reservation behind")
        self.install()  # a new decision
        self.assertEqual(self.go(), 0)

    def test_an_approval_works_once_after_a_failed_run_too(self):
        self.broker.fail[("stage", "w1")] = lambda b, r: b.refuse(r, "base_image_mismatch")
        self.assertEqual(self.go(), 1)
        (self.scope / "reservation").unlink()  # as the owner would, after inspecting
        sent = len(self.broker.sent)
        with self.assertRaises(bc.Stop) as caught:
            self.go()
        self.assertEqual(caught.exception.code, "approval_used")
        self.assertEqual(len(self.broker.sent), sent)

    def test_new_bytes_do_not_revive_a_used_approval_id(self):
        used = self.install()["approval_id"]
        self.assertEqual(self.go(), 0)
        self.install(approval_id=used, decision="https://example.invalid/other")
        self.broker.sent.clear()
        self.refused("approval_used")

    def test_missing_files_mean_no_transport(self):
        for name in ("route.json", "approval.json"):
            with self.subTest(name):
                self.install()
                (self.dir / name).unlink()
                self.refused("no_transport")

    def test_early_and_expired_approvals_are_refused(self):
        at = time.time()
        for start, end in ((at + 600, at + 3600), (at - 3600, at - 1)):
            self.install(not_before=bc.iso(start), expires_at=bc.iso(end))
            self.refused("approval_expired")

    def test_an_approval_for_another_route_is_refused(self):
        self.install(route_sha256="d" * 64)
        self.refused("route_mismatch")
        self.install()
        self.put("route.json", json.dumps(dict(self.route, host="other.invalid")).encode())
        self.refused("route_mismatch")

    def test_each_slot_needs_its_own_approved_commit_and_bytes(self):
        good = approval_record(self.sources)["workload"]
        swapped = {"w1": good["w2"], "w2": good["w1"]}
        cases = {"slots swapped": swapped}
        for slot in bc.SLOTS:
            for field, value in (("revision", "0" * 40), ("app_sha256", "0" * 64), ("marker_sha256", "0" * 64)):
                cases[f"{slot} {field}"] = dict(good, **{slot: dict(good[slot], **{field: value})})
        for name, workload in cases.items():
            with self.subTest(name):
                self.install(workload=workload)
                self.refused("source_not_approved")

    def stop_after_stage(self, change):
        """Let w1's stage succeed, then change something the operator controls."""
        def staged_then_changed(b, r):
            result = b.v_stage(r)
            change()
            return self.ok(r, result)
        self.broker.fail[("stage", "w1")] = staged_then_changed

    def assert_stopped_after_stage(self, code):
        self.assertEqual([r["verb"] for r in self.broker.sent], ["inventory", "stage"])
        self.assertTrue((self.scope / "reservation").exists())
        journal = self.journal()
        self.assertEqual((journal[-1]["event"], journal[-1]["code"]), ("stopped", code))
        bc.validate_journal(journal, journal[0]["run_id"])  # the unsent request left no trace

    def test_expiry_stops_a_run(self):
        now = [time.time()]
        self.stop_after_stage(lambda: now.__setitem__(0, now[0] + 7200))
        self.assertEqual(self.go(clock=lambda: now[0]), 1)
        self.assert_stopped_after_stage("approval_expired")

    def test_removing_or_changing_the_approval_stops_a_run(self):
        for change in ((self.dir / "approval.json").unlink, self.install):
            with self.subTest(change=change.__name__):
                self.tearDown_state()
                self.install()
                self.stop_after_stage(change)
                self.assertEqual(self.go(), 1)
                self.assert_stopped_after_stage("approval_withdrawn")

    def test_a_change_after_the_intent_is_journaled_still_stops_the_launch(self):
        """The last check comes after everything else is ready, right before SSH would start."""
        now = [time.time()]
        other_route = json.dumps(dict(self.route, port=2223)).encode()
        for name, change in {"approval removed": (self.dir / "approval.json").unlink, "approval replaced": self.install,
                             "route changed": lambda: self.put("route.json", other_route),
                             "approval expired": lambda: now.__setitem__(0, now[0] + 7200)}.items():
            with self.subTest(name):
                self.tearDown_state()
                self.install()
                self.argvs.clear()
                now[0] = time.time()
                calls, build = [], connection.ssh_argv

                def build_then_change(*args):
                    argv = build(*args)
                    calls.append(argv)
                    if len(calls) == 2:  # w1's stage
                        change()
                    return argv
                conn = connection.Connection(self.dir, uid=os.getuid(), top=self.top, runner=self.runner,
                                             clock=lambda: now[0])
                with mock.patch.object(connection, "ssh_argv", build_then_change):
                    self.assertEqual(bc.run(conn, self.ledger(), self.sources, sleep=lambda _: None, out=self.out), 1)
                self.assertEqual([r["verb"] for r in self.broker.sent], ["inventory"])
                self.assertEqual(len(self.argvs), 1, "SSH started only for the inventory")
                # The intent was already durable, so the outcome stays unknown and the reservation stays held.
                journal = self.journal()
                self.assertEqual([(e["event"], e.get("verb")) for e in journal[-3:]],
                                 [("sent", "stage"), ("unknown", "stage"), ("stopped", None)])
                self.assertEqual(journal[-1]["code"], "unknown_outcome")
                self.assertTrue((self.scope / "reservation").exists())
                bc.validate_journal(journal, journal[0]["run_id"])

    def test_broker_approval_refusals_stop_the_run_without_cleanup(self):
        for code, exit_code in (("approval_used", 3), ("route_mismatch", 3), ("approval_expired", 4)):
            with self.subTest(code):
                self.tearDown_state()
                self.install()
                self.broker.fail[("stage", "w2")] = lambda b, r, c=code, x=exit_code: b.refuse(r, c, x)
                self.assertEqual(self.go(), 1)
                self.assertEqual([r["verb"] for r in self.broker.sent], ["inventory", "stage", "stage"])

    def test_recovery_needs_the_run_s_own_approval(self):
        self.broker.fail[("stage", "w1")] = lambda b, r: b.refuse(r, "base_image_mismatch")
        self.assertEqual(self.go(), 1)
        same, sent = self.connect(), len(self.broker.sent)
        self.install()
        lines = len(self.journal())
        verdict = bc.recover(self.ledger(), self.connect())["verdict"]
        self.assertIn("approval_mismatch", verdict)
        self.assertIn("approval_withdrawn", bc.recover(self.ledger(), same)["verdict"])
        self.assertEqual((len(self.broker.sent), len(self.journal())), (sent, lines))

    def test_recovery_reads_inventory_as_the_same_run(self):
        self.broker.fail[("stage", "w1")] = lambda b, r: b.refuse(r, "base_image_mismatch")
        self.assertEqual(self.go(), 1)
        report = bc.recover(self.ledger(), self.connect())
        self.assertEqual(report["verdict"], "nothing is registered")
        self.assertEqual(self.broker.sent[-1]["verb"], "inventory")
        self.assertEqual(self.broker.sent[-1]["grant"], self.broker.sent[0]["grant"])


class OperatorFileTests(ConnectionCase):
    def test_files_or_folders_others_can_change_are_refused(self):
        for path in (self.dir / "route.json", self.dir / "approval.json", self.dir):
            for extra in (0o020, 0o002):
                with self.subTest(path=path.name, extra=oct(extra)):
                    mode = os.stat(path).st_mode & 0o777
                    os.chmod(path, mode | extra)
                    self.refused("untrusted_operator_file")
                    os.chmod(path, mode)

    def test_files_owned_by_someone_else_are_refused(self):
        with self.assertRaises(bc.Stop) as caught:
            connection.Connection(self.dir, uid=os.getuid() + 1, top=self.top, runner=self.runner)
        self.assertEqual(caught.exception.code, "untrusted_operator_file")

    def test_links_and_other_file_types_are_refused(self):
        real = self.dir / "real.json"
        (self.dir / "approval.json").rename(real)
        (self.dir / "approval.json").symlink_to(real)
        self.refused("untrusted_operator_file")
        (self.dir / "approval.json").unlink()
        os.mkfifo(self.dir / "approval.json", 0o600)
        self.refused("untrusted_operator_file")

    def test_the_real_paths_are_fixed(self):
        source_text = Path(connection.__file__).read_text()
        self.assertIn('OPERATOR_DIR = Path("/etc/howdy-acceptance")\nOPERATOR_UID = 0\n', source_text)
        for option in ("--route", "--approval", "--host", "--identity"):
            with self.subTest(option), mock.patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit):
                bc.main(["run", "--commit-w1", "a", "--commit-w2", "b", "--state-dir", "c", option, "x"])

    def test_malformed_approvals_are_refused(self):
        good = approval_record(self.sources)
        work = good["workload"]
        for name, change in {
                "version": {"v": True}, "id": {"approval_id": "../x"}, "decision": {"decision": "yes"},
                "bundle": {"bundle_sha256": None}, "extra": {"extra": 1},
                "impossible time": {"not_before": "2026-02-31T00:00:00Z"},
                "backwards": {"not_before": good["expires_at"], "expires_at": good["not_before"]},
                "too long": {"expires_at": bc.iso(time.time() + 90000)}, "one slot": {"workload": {"w1": work["w1"]}},
                "slot not an object": {"workload": dict(work, w2=[])},
                "same commit": {"workload": {s: dict(work[s], revision="1" * 40) for s in work}}}.items():
            with self.subTest(name):
                self.install(**change)
                self.refused("bad_approval")
        for raw in (b"", b"[]", b"\xff", b'{"v":1,"v":1}', b"[" * 100000):
            with self.subTest(raw=raw[:8]):
                self.put("approval.json", raw)
                with self.assertRaises(bc.Stop):
                    self.connect()

    def test_malformed_routes_are_refused(self):
        for name, change in {
                "option as host": {"host": "-oProxyCommand=x"}, "host with a user": {"host": "a@b"}, "empty host": {"host": ""},
                "port text": {"port": "22"}, "port 0": {"port": 0}, "option as user": {"user": "-l"},
                "extra": {"proxy": "x"}, "relative key": {"identity_file": "key"}, "percent in key": {"identity_file": "/a%h"},
                "no key pin": {"host_key": ""}, "rsa pin": {"host_key": "ssh-rsa AAAA"},
                "two keys": {"host_key": HOST_KEY + "\n" + HOST_KEY}, "short key": {"host_key": "ssh-ed25519 AAAA"}}.items():
            with self.subTest(name):
                self.install(route=change)
                self.refused("bad_route")

    def test_an_unsafe_identity_file_is_refused(self):
        os.chmod(self.key, 0o644)
        self.refused("bad_route")
        self.key.unlink()
        self.refused("bad_route")


class SshTests(ConnectionCase):
    def settings(self, argv=None, **env):
        argv = argv or connection.ssh_argv(self.connect().route, "/nonexistent/known_hosts")
        out = subprocess.run([argv[0], "-G", *argv[1:]], env=dict({"PATH": "/usr/bin:/bin"}, **env), check=True,
                             stdin=subprocess.DEVNULL, capture_output=True, timeout=10, text=True).stdout
        found = {}
        for line in out.splitlines():
            key, _, value = line.partition(" ")
            found.setdefault(key, []).append(value)
        return found

    @unittest.skipUnless(os.path.exists(connection.SSH), "no OpenSSH client here")
    def test_effective_settings_pin_the_server_and_key_and_take_no_detour(self):
        got = self.settings(SSH_AUTH_SOCK="/nonexistent/agent")
        want = {"hostname": "broker.invalid", "port": "2222", "user": "worker", "batchmode": "yes",
                "stricthostkeychecking": "true", "userknownhostsfile": "/nonexistent/known_hosts",
                "globalknownhostsfile": "/dev/null", "hostkeyalias": "howdy-broker", "hostkeyalgorithms": "ssh-ed25519",
                "updatehostkeys": "false", "verifyhostkeydns": "false", "canonicalizehostname": "false",
                "identitiesonly": "yes", "identityfile": str(self.key), "identityagent": "none",
                "preferredauthentications": "publickey", "controlmaster": "false", "controlpersist": "no",
                "clearallforwardings": "yes", "forwardagent": "no", "forwardx11": "no", "tunnel": "false",
                "permitlocalcommand": "no", "requesttty": "false", "connectionattempts": "1"}
        for key, value in want.items():
            with self.subTest(key):
                self.assertEqual(got.get(key), [value])
        for key in ("proxyjump", "localforward", "remoteforward", "dynamicforward", "sendenv", "localcommand"):
            self.assertNotIn(key, got)
        for key in ("proxycommand", "controlpath"):  # some versions print "none", others leave it out
            self.assertIn(got.get(key, ["none"]), (["none"],))

    def test_the_pin_is_one_private_file_whatever_the_temporary_directory_says(self):
        hostile = Path(self.top) / "a %h ~ $" / "b"
        hostile.mkdir(parents=True)
        seen = []

        def look(argv, payload):
            path = next(a.partition("=")[2] for a in argv if a.startswith("UserKnownHostsFile="))
            seen.append(path)
            self.assertNotIn(self.top, path)
            self.assertEqual(path, os.path.realpath(path))
            self.assertEqual(Path(path).read_text(), f"howdy-broker {HOST_KEY}\n")
            for name, kind, mode in ((path, stat.S_ISREG, 0o600), (os.path.dirname(path), stat.S_ISDIR, 0o700)):
                info = os.lstat(name)
                self.assertTrue(kind(info.st_mode))
                self.assertEqual((stat.S_IMODE(info.st_mode), info.st_uid), (mode, os.getuid()))
            if os.path.exists(connection.SSH):
                self.assertEqual(self.settings(argv)["userknownhostsfile"], [path])
            return 0, b"{}"

        conn = connection.Connection(self.dir, uid=os.getuid(), top=self.top, runner=look)
        # tempfile remembers its first answer, so clear that too: this is a fresh process with a hostile setting.
        with mock.patch.dict(os.environ, {k: str(hostile) for k in ("TMPDIR", "TEMP", "TMP")}), \
                mock.patch.object(tempfile, "tempdir", None):
            umask = os.umask(0)
            try:
                conn(b"request")
            finally:
                os.umask(umask)
        self.assertEqual(len(seen), 1)
        self.assertFalse(os.path.exists(os.path.dirname(seen[0])), "the pin is removed afterwards")

    def test_a_pin_path_ssh_would_not_take_literally_is_refused(self):
        for path in ("/a b/pin", "/a\tb", "/a\n", "/a/%h", "/a%%b", "~/pin", "/a/~b", "/${HOME}/pin", "/$HOME", '/"a"',
                     "/'a'", "/a\\b", "/a#b", "/a=b", "/é", "relative", "none", "", None):
            with self.subTest(path=path):
                with self.assertRaises(bc.Stop) as caught:
                    connection.ssh_argv(self.route, path)
                self.assertEqual(caught.exception.code, "bad_pin_path")

    def stand_in(self, body):
        """A local program in place of SSH, so the real process call is tested."""
        program = Path(self.top) / "ssh"
        program.write_text("#!/bin/sh\n" + body)
        program.chmod(0o700)
        patch = mock.patch.object(connection, "SSH", str(program))
        patch.start()
        self.addCleanup(patch.stop)
        return connection.Connection(self.dir, uid=os.getuid(), top=self.top)

    def test_the_process_gets_the_request_the_pin_and_a_clean_environment(self):
        seen = Path(self.top) / "seen"
        seen.mkdir()
        conn = self.stand_in(f"""cat > {seen}/stdin; env > {seen}/env
for a in "$@"; do case "$a" in UserKnownHostsFile=*) cp "${{a#*=}}" {seen}/known_hosts;; esac; done
echo '{{"ok": true}}'; exit 3
""")
        with mock.patch.dict(os.environ, {"SSH_AUTH_SOCK": "/agent", "SSH_ASKPASS": "/ask", "SECRET": "x"}):
            self.assertEqual(conn(b"request"), (3, {"ok": True}))
        self.assertEqual((seen / "stdin").read_bytes(), b"request")
        self.assertEqual((seen / "known_hosts").read_text(), f"howdy-broker {HOST_KEY}\n")
        names = {line.split("=")[0] for line in (seen / "env").read_text().splitlines()}
        self.assertLessEqual(names, {"PATH", "LC_ALL", "PWD", "SHLVL", "_", "OLDPWD", "__CF_USER_TEXT_ENCODING"})

    def test_anything_but_one_json_object_is_an_unknown_outcome(self):
        for name, body in {"nothing": "exit 255", "two lines": "echo '{}'; echo '{}'", "not JSON": "echo hello",
                           "a list": "echo '[]'", "duplicate keys": "echo '{\"a\":1,\"a\":2}'"}.items():
            with self.subTest(name):
                self.tearDown_state()
                self.install()
                conn = self.stand_in("cat > /dev/null\n" + body + "\n")
                self.assertEqual(bc.run(conn, self.ledger(), self.sources, out=self.out), 1)
                self.assertEqual([e["event"] for e in self.journal()], ["start", "sent", "unknown", "stopped"])

    def test_a_hung_connection_is_an_unknown_outcome(self):
        conn = self.stand_in("exec sleep 30\n")
        with mock.patch.object(connection, "SSH_TIMEOUT", 0.3):
            self.assertEqual(bc.run(conn, self.ledger(), self.sources, out=self.out), 1)
        self.assertEqual(self.journal()[-1]["code"], "unknown_outcome")


if __name__ == "__main__":
    unittest.main()
