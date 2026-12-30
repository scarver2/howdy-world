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

    def test_legacy_yaml_and_case_variants_are_classified(self):
        names = ("compose.yaml", "COMPOSE.DEV.YAML", "docker-compose.yml",
                 "Docker-Compose.Dev.YmL", "DOCKER-COMPOSE.YAML", "docker-compose.dev.yaml")
        included = sorted(f"example/{name}" for name in names)
        result = acceptance.inventory([*acceptance.EXCLUSIONS, *included, "README.md"])
        self.assertEqual(result, {"included": included, "excluded": acceptance.EXCLUSIONS})

    def test_unknown_compose_like_variants_fail_closed(self):
        names = ("docker-compose.yml", "COMPOSE.YAML", "example/docker-compose.prod.yaml",
                 "example/compose_override.yml", "example/COMPOSE.ATLANTIS.YML",
                 "example/composeextra.yaml", "example/docker-composeextra.YML",
                 "example/compose-.yml", "example/docker-compose_.yaml",
                 "other/nested/DOCKER-COMPOSE.YAML", "bin/templates/Docker-Compose.yml",
                 "odin-http/docker-compose.yml", "odin-http/COMPOSE.YML")
        for name in names:
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "Unclassified"):
                acceptance.inventory(["example/compose.yml", name])

    @patch.object(acceptance, "cmd")
    def test_local_server_refuses_missing_socket_or_wrong_architecture(self, cmd):
        with patch.object(acceptance.Path, "is_socket", return_value=False), self.assertRaises(ValueError):
            acceptance.local_server(ENV)
        cmd.assert_not_called()
        with patch.object(acceptance.Path, "is_socket", return_value=True):
            cmd.return_value = "arm64"
            with self.assertRaises(ValueError):
                acceptance.local_server(ENV)
            for arch in ("x86_64", "amd64"):
                cmd.return_value = arch
                acceptance.local_server(ENV)
        self.assertTrue(all(call.args[0][:3] == list(acceptance.DOCKER) for call in cmd.call_args_list))

    def test_hosted_guard_and_removed_docker_overrides(self):
        env = {**ENV, "DOCKER_CONTEXT": "remote", "DOCKER_HOST": "ssh://elsewhere",
               "DOCKER_CONFIG": "/tmp/remote", "COMPOSE_FILE": "compose.atlantis.yml", "PATH": "/bin"}
        self.assertEqual(acceptance.hosted_env(env), {**ENV, "PATH": "/bin"})
        for key, value in [("RUNNER_ENVIRONMENT", "self-hosted"), ("RUNNER_ARCH", "ARM64"),
                           ("GITHUB_ACTIONS", "false"), ("RUNNER_OS", "Darwin"), ("GITHUB_RUN_ID", ""),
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

    def test_plan_refuses_each_unneeded_host_access_field(self):
        changes = {
            "network_mode": "host", "privileged": True, "devices": ["/dev/example"],
            "pid": "host", "ipc": "host", "volumes_from": ["other"],
            "cap_add": ["SYS_ADMIN"], "security_opt": ["seccomp:unconfined"],
            "userns_mode": "host", "cgroup": "host", "uts": "host",
        }
        for key, value in changes.items():
            unsafe = config()
            unsafe["services"][SERVICE][key] = value
            with self.subTest(field=key), self.assertRaisesRegex(ValueError, "Unsafe container"):
                acceptance.plan(unsafe, PROJECT)

    def test_plan_refuses_each_ambiguous_or_unowned_resource(self):
        cases = [
            ("no service", {"services": {}}),
            ("extra service", {"services": {**config()["services"], "second": {}}}),
            ("bad service name", {"services": {"not valid": config()["services"][SERVICE]}}),
            ("extra network", {"networks": {"default": {"name": NETWORK}, "other": {}}}),
            ("external network", {"networks": {"default": {"name": NETWORK, "external": True}}}),
            ("network name", {"networks": {"default": {"name": "other_default"}}}),
            ("network driver", {"networks": {"default": {"name": NETWORK, "driver": "host"}}}),
            ("external volume", {"volumes": {"v": {"name": PROJECT+"_v", "external": True}}}),
            ("volume driver opts", {"volumes": {"v": {"name": PROJECT+"_v", "driver_opts": {"type": "none"}}}}),
            ("volume driver", {"volumes": {"v": {"name": PROJECT+"_v", "driver": "other"}}}),
            ("volume name", {"volumes": {"v": {"name": "other_v"}}}),
            ("secrets", {"secrets": {"v": {}}}), ("configs", {"configs": {"v": {}}}),
        ]
        for name, change in cases:
            with self.subTest(name=name), self.assertRaises(ValueError):
                acceptance.plan({**config(), **change}, PROJECT)
        for volume in ({"type": "bind", "source": "/var/run/docker.sock"}, {"type": "tmpfs"}):
            unsafe = config()
            unsafe["services"][SERVICE]["volumes"] = [volume]
            with self.subTest(volume=volume), self.assertRaises(ValueError):
                acceptance.plan(unsafe, PROJECT)
        for expose in ([], ["80", "81"], ["80/udp"], ["0"], ["65536"]):
            unsafe = config()
            unsafe["services"][SERVICE] = {"expose": expose}
            with self.subTest(expose=expose), self.assertRaises(ValueError):
                acceptance.plan(unsafe, PROJECT)
        unsafe = config()
        unsafe["services"][SERVICE]["ports"].append(
            {"host_ip": "127.0.0.1", "target": 3001, "published": "3031", "protocol": "tcp"})
        with self.assertRaises(ValueError):
            acceptance.plan(unsafe, PROJECT)

    def test_runtime_refuses_incomplete_identity_and_address_evidence(self):
        for key in ("running", "project", "service", "network_mode", "networks", "ports"):
            data = record()
            del data[key]
            with self.subTest(missing=key), self.assertRaises(ValueError):
                acceptance.runtime(data, EXPECTED, PROJECT, SERVICE)
        for address in ("127.0.0.1", "0.0.0.0", "8.8.8.8", "not-an-address"):
            data = record()
            data["networks"][NETWORK]["IPAddress"] = address
            with self.subTest(address=address), self.assertRaises(ValueError):
                acceptance.runtime(data, EXPECTED, PROJECT, SERVICE)
        data = record()
        data["service"] = "other"
        with self.assertRaises(ValueError):
            acceptance.runtime(data, EXPECTED, PROJECT, SERVICE)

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
        for outcome in (0, errno.ETIMEDOUT, errno.EHOSTUNREACH):
            socket.connect_ex.return_value = outcome
            with self.subTest(outcome=outcome), self.assertRaises(ValueError):
                acceptance.probe_nonloopback(3030, ENV)
        cmd.side_effect = lambda command, env: "[]"
        with self.assertRaisesRegex(ValueError, "No non-loopback"):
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
            status = 200
            page = b"<title>Test</title><h1>Howdy, World!</h1>"

            def do_GET(self):
                self.send_response(self.status)
                self.send_header("Content-Type", self.content_type)
                self.end_headers()
                self.wfile.write(self.page)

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
            for media, status, page in (
                ("text/plain", 200, Handler.page),
                ("text/html", 404, Handler.page),
                ("text/html", 201, Handler.page),
                ("text/html", 200, b"<h1>Howdy, World!</h1>"),
            ):
                Handler.content_type, Handler.status, Handler.page = media, status, page
                with self.subTest(media=media, status=status, page=page):
                    with patch.object(acceptance.time, "sleep", return_value=None):
                        with self.assertRaisesRegex(ValueError, "No successful HTML"):
                            acceptance.page_url("127.0.0.1", port, SERVICE, timeout=0.1)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


class TransactionTests(unittest.TestCase):
    def scenario(self, *, build_fails=False, cleanup_leaks=False, cleanup_error=None,
                 refusal_fails=False, internal_only=False, path="example/compose.yml"):
        calls = []
        source = "a" * 40
        project = acceptance.project_for(path, acceptance.run_identity(ENV))
        network = project + "_default"
        spec = config()
        spec["networks"]["default"]["name"] = network
        observed = record()
        observed.update(project=project, network_mode=network,
                        networks={network: {"IPAddress": "172.18.0.2"}})

        if internal_only:
            spec["services"][SERVICE] = {"expose": ["3000"]}
            observed["ports"] = {"3000/tcp": None}
        heading = "Howdy World" if path.startswith("_dashboard/") else "Howdy, World!"
        target = "http://172.18.0.2:3000/" if internal_only else "http://127.0.0.1:3030/"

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
            if "down" in command and cleanup_error:
                raise cleanup_error
            if "inspect" in command:
                return json.dumps(observed)
            if "ps" in command and "--filter" not in command:
                return "a" * 64 + "\n"
            if "--filter" in command:
                resource = command[3]
                return "leftover" if cleanup_leaks is True or cleanup_leaks == resource else ""
            return ""

        with tempfile.TemporaryDirectory() as tmp:
            evidence = Path(tmp)
            with (patch.dict(os.environ, {**ENV, "PR_HEAD_SHA": source}, clear=True),
                  patch.object(acceptance.Path, "is_socket", return_value=True),
                  patch.object(acceptance, "tracked", return_value={"included": [path]}),
                  patch.object(acceptance, "cmd", side_effect=fake_command),
                  patch.object(acceptance, "probe_nonloopback", return_value=1,
                               side_effect=ValueError("nonloopback") if refusal_fails or internal_only else None),
                  patch.object(acceptance, "page_url", return_value=(
                      target, "/", f"<title>Test</title><h1>{heading}</h1>")),
                  patch.object(acceptance, "render", side_effect=AssertionError("Unexpected browser invocation"))):
                if build_fails or cleanup_leaks or cleanup_error or refusal_fails:
                    with self.assertRaises((OSError, subprocess.SubprocessError, ValueError)):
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
        for resource in ("ps", "network", "volume"):
            with self.subTest(resource=resource):
                receipt = self.scenario(cleanup_leaks=resource)
                self.assertEqual(receipt["status"], "failed")
                self.assertEqual(receipt["cleanup"], "failed")


    def test_cleanup_command_failure_invalidates_success(self):
        for error in (FileNotFoundError("docker not available"),
                      subprocess.CalledProcessError(1, ["docker", "compose", "down"]),
                      subprocess.TimeoutExpired(["docker", "compose", "down"], 120)):
            with self.subTest(error=error):
                receipt = self.scenario(cleanup_error=error)
                self.assertEqual(receipt["status"], "failed")
                self.assertEqual(receipt["cleanup"], "failed")

    def test_unsafe_resolved_configuration_never_reaches_container_mutation(self):
        path = "example/compose.yml"
        source = "a" * 40
        project = acceptance.project_for(path, acceptance.run_identity(ENV))
        for field, value in (("cap_add", ["SYS_ADMIN"]), ("security_opt", ["seccomp:unconfined"]),
                             ("userns_mode", "host"), ("cgroup", "host"), ("uts", "host")):
            with self.subTest(field=field), tempfile.TemporaryDirectory() as tmp:
                spec = config()
                spec["networks"]["default"]["name"] = project + "_default"
                spec["services"][SERVICE][field] = value
                calls = []
                def fake_command(command, env, **kwargs):
                    calls.append(tuple(command))
                    if command[0] == "git":
                        return source + "\n"
                    if "info" in command:
                        return "x86_64\n"
                    if "config" in command:
                        return json.dumps(spec)
                    self.fail(f"unexpected command after preflight: {command}")
                evidence = Path(tmp)
                with (patch.dict(os.environ, {**ENV, "PR_HEAD_SHA": source}, clear=True),
                      patch.object(acceptance.Path, "is_socket", return_value=True),
                      patch.object(acceptance, "tracked", return_value={"included": [path]}),
                      patch.object(acceptance, "cmd", side_effect=fake_command)):
                    with self.assertRaisesRegex(ValueError, "Unsafe container"):
                        acceptance.verify(path, evidence)
                receipt = json.loads((evidence / "receipt.json").read_text())
                self.assertEqual(receipt["status"], "failed")
                self.assertEqual(receipt["phase"], "resolved-config")
                self.assertEqual(receipt["cleanup"], "not-started")
                self.assertEqual(len(calls), 3)

    def test_refusal_failure_is_not_success_and_still_cleans(self):
        receipt = self.scenario(refusal_fails=True)
        self.assertEqual(receipt["phase"], "access")
        self.assertEqual(receipt["status"], "failed")
        self.assertEqual(receipt["cleanup"], "verified")
        self.assertNotIn("nonloopback_refused_interfaces", receipt)

    def one_manifest(self, receipt):
        identity = acceptance.run_identity(ENV)
        scope = {"included": [receipt["path"]], "excluded": {}}
        case = {k: receipt[k] for k in ("project", "service", "internal_port", "configured_bindings")}
        manifest = dict(scope, pr_head=receipt["pr_head"], tested_commit=receipt["tested_commit"],
                        **identity, cases={receipt["path"]: case})
        return manifest, scope, receipt["pr_head"], receipt["tested_commit"], identity

    def test_reconcile_validates_each_receipt_field(self):
        receipt = self.scenario()
        manifest, scope, head, tested, identity = self.one_manifest(receipt)
        self.assertEqual(acceptance.reconcile(manifest, [receipt], scope, head, tested, identity)["passed"], 1)
        changes = {
            "schema": 3, "pr_head": "b"*40, "tested_commit": "b"*40, "run_id": "2",
            "run_attempt": "2", "runner": "self-hosted", "docker_target": "remote",
            "project": "other", "service": "other", "internal_port": 3001,
            "status": "failed", "phase": "heading", "cleanup": "failed",
            "configured_bindings": {}, "observed_bindings": {}, "network_mode": "host",
            "http_status": 500, "route": "/other", "content_type": "text/plain",
            "heading": "missing", "access": "project-bridge-only", "nonloopback_refused_interfaces": 0,
        }
        for key, changed in changes.items():
            for candidate in (dict(receipt, **{key: changed}),
                              {k: v for k, v in receipt.items() if k != key}):
                with self.subTest(field=key, missing=key not in candidate):
                    result = acceptance.reconcile(manifest, [candidate], scope, head, tested, identity)
                    self.assertEqual(result["passed"], 0)
                    self.assertEqual(result["failed"], [receipt["path"]])
        for key, value in (("schema", 2.0), ("http_status", 200.0), ("internal_port", 3000.0),
                           ("nonloopback_refused_interfaces", True),
                           ("nonloopback_refused_interfaces", 1.0)):
            with self.subTest(field=key, value=value):
                result = acceptance.reconcile(manifest, [dict(receipt, **{key: value})],
                                              scope, head, tested, identity)
                self.assertEqual(result["passed"], 0)
        for candidate in (dict(receipt, path="other/compose.yml"),
                          {k: v for k, v in receipt.items() if k != "path"}):
            with self.assertRaisesRegex(ValueError, "Unexpected"):
                acceptance.reconcile(manifest, [candidate], scope, head, tested, identity)

    def test_reconcile_validates_each_inventory_field(self):
        receipt = self.scenario()
        manifest, scope, head, tested, identity = self.one_manifest(receipt)
        changes = {"pr_head": "b"*40, "tested_commit": "b"*40, "run_id": "2",
                   "run_attempt": "2", "included": [], "excluded": {"extra": "unexpected"},
                   "cases": {}}
        for key, value in changes.items():
            for candidate in (dict(manifest, **{key: value}),
                              {k: v for k, v in manifest.items() if k != key}):
                with self.subTest(field=key, missing=key not in candidate), self.assertRaises(ValueError):
                    acceptance.reconcile(candidate, [receipt], scope, head, tested, identity)
        changes = {"project": "other", "service": "bad name", "internal_port": 0,
                   "configured_bindings": []}
        for key, value in changes.items():
            for delete in (False, True):
                candidate = copy.deepcopy(manifest)
                case = candidate["cases"][receipt["path"]]
                if delete:
                    del case[key]
                else:
                    case[key] = value
                with self.subTest(field=key, missing=delete), self.assertRaises(ValueError):
                    acceptance.reconcile(candidate, [receipt], scope, head, tested, identity)

    def test_reconcile_refuses_forged_binding_even_when_case_agrees(self):
        receipt = self.scenario()
        bad_bindings = [
            {"3000/tcp": [{"HostIp": "0.0.0.0", "HostPort": "3030"}]},
            {"3000/udp": [{"HostIp": "127.0.0.1", "HostPort": "3030"}]},
            {"3000/tcp": [{"HostIp": "127.0.0.1", "HostPort": "65536"}]},
            {"3000/tcp": [{"HostIp": "127.0.0.1", "HostPort": "3030", "unexpected": True}]},
            {**EXPECTED, "3001/tcp": [{"HostIp": "127.0.0.1", "HostPort": "3031"}]},
            {"3000/tcp": []}, {"3000/tcp": EXPECTED["3000/tcp"]*2},
        ]
        for bindings in bad_bindings:
            candidate = dict(receipt, configured_bindings=bindings, observed_bindings=bindings)
            manifest, scope, head, tested, identity = self.one_manifest(candidate)
            with self.subTest(bindings=bindings):
                result = acceptance.reconcile(manifest, [candidate], scope, head, tested, identity)
                self.assertEqual(result["failed"], [candidate["path"]])
        candidate = dict(receipt, internal_port=3001)
        manifest, scope, head, tested, identity = self.one_manifest(candidate)
        self.assertEqual(acceptance.reconcile(manifest, [candidate], scope, head, tested, identity)["passed"], 0)

    def test_internal_only_receipt_cannot_claim_a_host_probe(self):
        receipt = self.scenario(path="_dashboard/compose.yml", internal_only=True)
        self.assertEqual(receipt["configured_bindings"], {})
        self.assertEqual(receipt["observed_bindings"], {})
        self.assertEqual(receipt["access"], "project-bridge-only")
        self.assertNotIn("nonloopback_refused_interfaces", receipt)
        manifest, scope, head, tested, identity = self.one_manifest(receipt)
        self.assertEqual(acceptance.reconcile(manifest, [receipt], scope, head, tested, identity)["passed"], 1)
        for change in ({"access": "loopback"}, {"nonloopback_refused_interfaces": 1}, {"route": "/_dashboard/"}):
            with self.subTest(change=change):
                result = acceptance.reconcile(manifest, [dict(receipt, **change)], scope, head, tested, identity)
                self.assertEqual(result["passed"], 0)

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
