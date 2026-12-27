#!/usr/bin/env python3
# bin/tests/test_standalone_acceptance.py
import copy
import errno
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import standalone_acceptance as acceptance


PROJECT = "howdy61-1-foo"
SERVICE = "example"
NETWORK = PROJECT + "_default"
EXPECTED = {"3000/tcp": [{"HostIp": "127.0.0.1", "HostPort": "3030"}]}
ENV = {"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted",
       "RUNNER_OS": "Linux", "RUNNER_ARCH": "X64", "GITHUB_RUN_ID": "1",
       "GITHUB_RUN_ATTEMPT": "1"}


def config():
    return {"services": {SERVICE: {"ports": [{"host_ip": "127.0.0.1", "target": 3000,
                                              "published": "3030", "protocol": "tcp"}]}},
            "networks": {"default": {"name": NETWORK}}}


def record():
    return {"running": True, "project": PROJECT, "service": SERVICE,
            "network_mode": NETWORK, "networks": {NETWORK: {"IPAddress": "172.18.0.2"}},
            "ports": copy.deepcopy(EXPECTED)}


class InventoryTests(unittest.TestCase):
    def test_inventory_separates_all_known_exclusions(self):
        paths = [*acceptance.EXCLUSIONS, "ruby-falcon/compose.yml",
                 "ruby-falcon/compose.dev.yml", "_dashboard/compose.yml", "README.md"]
        result = acceptance.inventory(paths)
        self.assertEqual(result["excluded"], acceptance.EXCLUSIONS)
        self.assertEqual(result["included"], ["_dashboard/compose.yml", "ruby-falcon/compose.dev.yml",
                                               "ruby-falcon/compose.yml"])

    def test_unclassified_compose_fails_not_silently_skipped(self):
        with self.assertRaisesRegex(ValueError, "Unclassified"):
            acceptance.inventory(["example/compose.yml", "other/nested/compose.yml"])

    def test_hosted_guard_and_removed_docker_overrides(self):
        env = {**ENV, "DOCKER_CONTEXT": "remote", "DOCKER_HOST": "ssh://elsewhere",
               "DOCKER_CONFIG": "/tmp/remote", "COMPOSE_FILE": "compose.atlantis.yml", "PATH": "/bin"}
        self.assertEqual(acceptance.hosted_env(env), {**ENV, "PATH": "/bin"})
        for key, value in [("RUNNER_ENVIRONMENT", "self-hosted"), ("RUNNER_ARCH", "ARM64"),
                           ("GITHUB_ACTIONS", "false"), ("GITHUB_RUN_ID", ""),
                           ("GITHUB_RUN_ATTEMPT", "0")]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                acceptance.hosted_env({**ENV, key: value})

    @patch.object(acceptance, "cmd")
    def test_non_hosted_refusal_does_not_invoke_docker(self, cmd):
        with patch.dict(os.environ, {}, clear=True), self.assertRaises(ValueError):
            acceptance.verify("example/compose.yml", Path("/unused"))
        cmd.assert_not_called()


class BindingTests(unittest.TestCase):
    def test_exact_fixed_loopback_and_internal_only(self):
        self.assertEqual(acceptance.plan(config(), PROJECT), (SERVICE, EXPECTED, 3000, 3030))
        internal = config()
        internal["services"][SERVICE] = {"expose": ["8080"]}
        self.assertEqual(acceptance.plan(internal, PROJECT), (SERVICE, {}, 8080, None))
        observed = record()
        observed["ports"] = {"8080/tcp": None}
        self.assertEqual(acceptance.runtime(observed, {}, PROJECT, SERVICE), ({}, "172.18.0.2"))

    def test_config_refuses_wildcard_udp_bad_or_duplicate_ports(self):
        for alteration in [{"host_ip": "0.0.0.0"}, {"host_ip": "::"}, {"protocol": "udp"},
                           {"published": "0"}, {"target": "80-81"}]:
            spec = config()
            spec["services"][SERVICE]["ports"][0].update(alteration)
            with self.subTest(alteration=alteration), self.assertRaises(ValueError):
                acceptance.plan(spec, PROJECT)
        spec = config()
        spec["services"][SERVICE]["ports"].append(dict(spec["services"][SERVICE]["ports"][0]))
        with self.assertRaises(ValueError):
            acceptance.plan(spec, PROJECT)

    def test_refuses_unowned_network_host_modes_and_mounts(self):
        for change in ({"network_mode": "host"}, {"privileged": True},
                       {"volumes": [{"type": "bind", "source": "/var/run/docker.sock"}]}):
            spec = config()
            spec["services"][SERVICE].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                acceptance.plan(spec, PROJECT)
        for network in ({"name": "external", "external": True}, {"name": "other_default"}):
            spec = config()
            spec["networks"]["default"] = network
            with self.assertRaises(ValueError):
                acceptance.plan(spec, PROJECT)
        spec = config()
        spec["volumes"] = {"data": {"name": "other_volume"}}
        with self.assertRaises(ValueError):
            acceptance.plan(spec, PROJECT)

    def test_runtime_rejects_binding_drift_host_extra_and_wrong_project(self):
        for change in ({"ports": {"3000/tcp": [{"HostIp": "0.0.0.0", "HostPort": "3030"}]}},
                       {"ports": {"3000/tcp": [{"HostIp": "127.0.0.1", "HostPort": "3031"}]}},
                       {"ports": {**EXPECTED, "80/tcp": [{"HostIp": "127.0.0.1", "HostPort": "80"}]}},
                       {"ports": {}}, {"network_mode": "host"}, {"project": "other"},
                       {"running": False}, {"networks": {NETWORK: {}, "other": {}}}):
            data = record()
            data.update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                acceptance.runtime(data, EXPECTED, PROJECT, SERVICE)
        self.assertEqual(acceptance.runtime(record(), EXPECTED, PROJECT, SERVICE), (EXPECTED, "172.18.0.2"))

    @patch.object(acceptance.socket, "socket")
    @patch.object(acceptance, "cmd")
    def test_nonloopback_probe_only_default_interfaces_and_requires_refusal(self, cmd, socket_factory):
        cmd.side_effect = lambda command, env: json.dumps(
            [{"dev": "eth0"}] if "route" in command
            else [{"addr_info": [{"local": "10.1.2.3"}]}])
        socket = socket_factory.return_value.__enter__.return_value
        socket.connect_ex.return_value = errno.ECONNREFUSED
        self.assertEqual(acceptance.probe_nonloopback(3030, ENV), 1)
        socket.connect_ex.assert_called_once_with(("10.1.2.3", 3030))
        socket.connect_ex.return_value = 0
        with self.assertRaises(ValueError):
            acceptance.probe_nonloopback(3030, ENV)

    def test_expected_page_heading(self):
        body = "<title>Howdy from example</title><h1>Howdy, World!</h1>"
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(acceptance.heading(body, SERVICE, "http://127.0.0.1/", Path(tmp)),
                             "server-rendered")
            # Existing root smoke contract allows the Topcoat cowboy suffix.
            self.assertEqual(acceptance.heading("<title>Topcoat</title><h1>Howdy, World! 🤠</h1>",
                                                "rust-topcoat", "http://127.0.0.1/", Path(tmp)),
                             "server-rendered")
            with patch.object(acceptance, "render", return_value="<h1>Other</h1>"):
                with self.assertRaises(ValueError):
                    acceptance.heading("<title>Other</title><h1>Other</h1>", SERVICE,
                                       "http://127.0.0.1/", Path(tmp))
            with patch.object(acceptance, "render", return_value="<h1>Howdy, World!</h1>"):
                self.assertEqual(acceptance.heading("<title>Example</title>", SERVICE,
                                                    "http://127.0.0.1/", Path(tmp)), "browser-rendered")


    def test_actual_http_probe_requires_html_media_type_and_title(self):
        class Handler(BaseHTTPRequestHandler):
            content_type = "text/html; charset=utf-8"

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", self.content_type)
                self.end_headers()
                self.wfile.write(b"<title>Test</title><h1>Howdy, World!</h1>")

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            url, route, body = acceptance.page_url("127.0.0.1", port, SERVICE, timeout=2)
            self.assertEqual(route, "/")
            self.assertIn("<h1>Howdy, World!</h1>", body)
            Handler.content_type = "text/plain"
            with patch.object(acceptance.time, "sleep", return_value=None):
                with self.assertRaisesRegex(ValueError, "No successful HTML"):
                    acceptance.page_url("127.0.0.1", port, SERVICE, timeout=0.1)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


class TransactionTests(unittest.TestCase):
    def scenario(self, *, build_fails=False, cleanup_leaks=False, path="example/compose.yml"):
        calls = []
        source = "a" * 40
        project = acceptance.project_for(path, acceptance.run_identity(ENV))
        network = project + "_default"
        spec = config()
        spec["networks"]["default"]["name"] = network
        observed = record()
        observed.update(project=project, network_mode=network,
                        networks={network: {"IPAddress": "172.18.0.2"}})

        def fake_command(command, env, **kwargs):
            calls.append(tuple(command))
            if command[0] == "git":
                return source + "\n"
            self.assertEqual(tuple(command[:3]), acceptance.DOCKER)
            if "info" in command:
                return "x86_64\n"
            if "config" in command:
                return json.dumps(spec)
            if "up" in command:
                if build_fails:
                    raise subprocess.CalledProcessError(1, command)
                return ""
            if "inspect" in command:
                return json.dumps(observed)
            if "ps" in command and "--filter" not in command:
                return "a" * 64 + "\n"
            if "--filter" in command:
                return "leftover" if cleanup_leaks else ""
            return ""

        with tempfile.TemporaryDirectory() as tmp:
            evidence = Path(tmp)
            with (patch.dict(os.environ, {**ENV, "PR_HEAD_SHA": source}, clear=True),
                  patch.object(acceptance.Path, "is_socket", return_value=True),
                  patch.object(acceptance, "tracked", return_value={"included": [path]}),
                  patch.object(acceptance, "cmd", side_effect=fake_command),
                  patch.object(acceptance, "probe_nonloopback", return_value=1),
                  patch.object(acceptance, "page_url", return_value=(
                      "http://127.0.0.1:3030/", "/", "<title>Test</title><h1>Howdy, World!</h1>"))):
                if build_fails or cleanup_leaks:
                    with self.assertRaises((subprocess.CalledProcessError, ValueError)):
                        acceptance.verify(path, evidence)
                else:
                    acceptance.verify(path, evidence)
            receipt = json.loads((evidence / "receipt.json").read_text())
        self.assertEqual(receipt["pr_head"], source)
        self.assertTrue(any("down" in command and "--volumes" in command for command in calls))
        return receipt

    def test_success_receipt_and_scoped_cleanup(self):
        receipt = self.scenario()
        self.assertEqual(receipt["status"], "passed")
        self.assertEqual(receipt["observed_bindings"], EXPECTED)
        self.assertEqual(receipt["cleanup"], "verified")
        self.assertEqual(receipt["nonloopback_refused_interfaces"], 1)
        self.assertNotIn("172.18.0.2", json.dumps(receipt))

    def test_failed_start_still_cleans_up(self):
        receipt = self.scenario(build_fails=True)
        self.assertEqual(receipt["status"], "failed")
        self.assertEqual(receipt["phase"], "build-start")
        self.assertEqual(receipt["cleanup"], "verified")

    def test_leftover_resource_invalidates_success(self):
        receipt = self.scenario(cleanup_leaks=True)
        self.assertEqual(receipt["status"], "failed")
        self.assertEqual(receipt["cleanup"], "failed")


    def test_reconcile_requires_exact_revision_and_all_receipts(self):
        receipt = self.scenario()
        scope = {"included": ["example/compose.yml"], "excluded": {}}
        head = receipt["pr_head"]
        tested = receipt["tested_commit"]
        identity = acceptance.run_identity(ENV)
        manifest = dict(scope, pr_head=head, tested_commit=tested, **identity,
                        cases={receipt["path"]: {k: receipt[k] for k in
                               ("project", "service", "internal_port", "configured_bindings")}})
        result = acceptance.reconcile(manifest, [receipt], scope, head, tested, identity)
        self.assertEqual(result["passed"], 1)
        self.assertEqual(acceptance.reconcile(manifest, [], scope, head, tested, identity)["missing"],
                         ["example/compose.yml"])
        stale = dict(receipt, tested_commit="b" * 40)
        self.assertEqual(acceptance.reconcile(manifest, [stale], scope, head, tested, identity)["failed"],
                         ["example/compose.yml"])
        with self.assertRaises(ValueError):
            acceptance.reconcile(manifest, [receipt, receipt], scope, head, tested, identity)
        unsafe = {"3000/tcp": [{"HostIp": "0.0.0.0", "HostPort": "3030"}]}
        forged = dict(receipt, configured_bindings=unsafe, observed_bindings=unsafe)
        self.assertEqual(acceptance.reconcile(manifest, [forged], scope, head, tested, identity)["failed"],
                         ["example/compose.yml"])
        for change in ({"service": "other"}, {"internal_port": 8080}, {"run_attempt": "2"},
                       {"project": "howdy61-other"}):
            invalid = dict(receipt, **change)
            self.assertEqual(acceptance.reconcile(manifest, [invalid], scope, head, tested, identity)["failed"],
                             ["example/compose.yml"])

    def test_relabelled_receipt_fails_even_with_same_service_and_port(self):
        first = self.scenario(path="example/compose.yml")
        second = self.scenario(path="other/compose.yml")
        scope = {"included": [first["path"], second["path"]], "excluded": {}}
        identity = acceptance.run_identity(ENV)
        head, tested = first["pr_head"], first["tested_commit"]
        plan_keys = ("project", "service", "internal_port", "configured_bindings")
        manifest = dict(scope, pr_head=head, tested_commit=tested, **identity,
                        cases={r["path"]: {k: r[k] for k in plan_keys} for r in (first, second)})
        self.assertEqual(acceptance.reconcile(manifest, [first, second], scope, head, tested, identity)["passed"], 2)
        relabelled = dict(first, path=second["path"])
        result = acceptance.reconcile(manifest, [first, relabelled], scope, head, tested, identity)
        self.assertEqual(result["failed"], [second["path"]])
        # Even a corrected path/project is not sufficient when plan service or port differs.
        manifest["cases"][second["path"]]["service"] = "other-service"
        relabelled["project"] = second["project"]
        self.assertEqual(acceptance.reconcile(manifest, [first, relabelled], scope, head, tested, identity)["failed"],
                         [second["path"]])
        with self.assertRaises(ValueError):
            acceptance.reconcile(manifest, [first, second], scope, head, tested,
                                 dict(identity, run_attempt="2"))

    def test_inventory_resolves_cases_without_build_or_start(self):
        scopes = {"included": ["example/compose.yml", "other/compose.yml"], "excluded": {}}
        identity = acceptance.run_identity(ENV)
        calls = []
        def fake_command(command, env, **kwargs):
            calls.append(tuple(command))
            self.assertEqual(tuple(command[:3]), acceptance.DOCKER)
            if "info" in command:
                return "x86_64"
            self.assertIn("config", command)
            spec = config()
            project = command[command.index("-p") + 1]
            spec["networks"]["default"]["name"] = project + "_default"
            return json.dumps(spec)
        with (patch.object(acceptance.Path, "is_socket", return_value=True),
              patch.object(acceptance, "cmd", side_effect=fake_command)):
            manifest = acceptance.planned_inventory(ENV, scopes)
        self.assertEqual(manifest["run_attempt"], "1")
        self.assertEqual(set(manifest["cases"]), set(scopes["included"]))
        self.assertEqual(manifest["cases"]["other/compose.yml"]["project"],
                         acceptance.project_for("other/compose.yml", identity))
        self.assertEqual(manifest["cases"]["other/compose.yml"]["configured_bindings"], EXPECTED)
        self.assertEqual(len(calls), 3)


if __name__ == "__main__":
    unittest.main()
