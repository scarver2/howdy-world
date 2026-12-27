#!/usr/bin/env python3
# bin/standalone_acceptance.py
"""Isolated AMD64 hosted verification of tracked standalone/development Compose files."""
import argparse
import errno
import hashlib
import ipaddress
import json
import os
from pathlib import Path, PurePosixPath
import re
import socket
import subprocess
import time
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener

from assert_endpoint_smoke import NoRedirect, parse, render


EXCLUSIONS = {
    "compose.yml": "root stack; covered by endpoint container smoke",
    "compose.atlantis.yml": "live LAN overlay; never executed",
    "bin/templates/compose_service.yml": "service template",
    "bin/templates/generic/compose.yml": "scaffold template",
    "bin/templates/generic/compose.dev.yml": "scaffold template",
    "odin-http/compose.yml": "documented unsupported build; not executed",
}
COMPOSE_NAME = re.compile(r"(?:docker-)?compose.*\.ya?ml$", re.IGNORECASE)
STANDALONE_NAME = re.compile(r"(?:docker-)?compose(?:\.dev)?\.ya?ml$", re.IGNORECASE)
ENDPOINT = re.compile(r"(?:_dashboard|[a-z0-9]+(?:-[a-z0-9]+)*)$")
SHA = re.compile(r"[0-9a-f]{40}$")
DOCKER = ("docker", "--host", "unix:///var/run/docker.sock")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def inventory(paths):
    included, excluded = [], {}
    for name in sorted(set(paths)):
        path = PurePosixPath(name)
        if not COMPOSE_NAME.fullmatch(path.name):
            continue
        if name in EXCLUSIONS:
            excluded[name] = EXCLUSIONS[name]
        elif (len(path.parts) == 2 and ENDPOINT.fullmatch(path.parts[0])
              and path.parts[0] != "odin-http"
              and STANDALONE_NAME.fullmatch(path.name)):
            included.append(name)
        else:
            raise ValueError(f"Unclassified tracked Compose file: {name}")
    require(bool(included), "No standalone Compose files discovered")
    return {"included": included, "excluded": excluded}


def tracked():
    output = subprocess.check_output(["git", "ls-files", "-z"], text=True)
    return inventory(filter(None, output.split("\0")))


def hosted_env(env):
    require(env.get("GITHUB_ACTIONS") == "true"
            and env.get("RUNNER_ENVIRONMENT") == "github-hosted"
            and env.get("RUNNER_OS") == "Linux" and env.get("RUNNER_ARCH") == "X64",
            "Execution requires a disposable GitHub-hosted Linux x64 runner")
    run_identity(env)
    clean = {key: value for key, value in env.items()
             if not key.startswith(("DOCKER_", "COMPOSE_"))}
    # Existing Docker configuration/context cannot redirect the explicit local socket.
    return clean



def run_identity(env):
    identity = {"run_id": env.get("GITHUB_RUN_ID", ""),
                "run_attempt": env.get("GITHUB_RUN_ATTEMPT", "")}
    require(all(re.fullmatch(r"[1-9][0-9]*", v) for v in identity.values()),
            "Missing hosted run/attempt identity")
    return identity


def project_for(path, identity):
    return ("howdy61-" + identity["run_id"] + "-" + identity["run_attempt"]
            + "-" + hashlib.sha256(path.encode()).hexdigest()[:12])


def local_server(env):
    require(Path("/var/run/docker.sock").is_socket(), "Local Docker socket unavailable")
    require(cmd([*DOCKER, "info", "--format", "{{.Architecture}}"], env).strip() in ("x86_64", "amd64"),
            "Docker server is not AMD64")


def cmd(command, env, *, capture=True, timeout=60):
    result = subprocess.run(command, env=env, check=True, text=True,
                            capture_output=capture, timeout=timeout)
    return result.stdout if capture else ""


def port_number(value):
    require(re.fullmatch(r"[0-9]+", str(value)) is not None, "Non-numeric port")
    number = int(value)
    require(1 <= number <= 65535, "Port out of range")
    return number


def plan(config, project):
    services = config.get("services") or {}
    require(len(services) == 1, "Expected exactly one standalone service")
    name, spec = next(iter(services.items()))
    require(re.fullmatch(r"[a-zA-Z0-9_-]+", name) is not None, "Invalid service name")
    require(not spec.get("network_mode") and not spec.get("privileged")
            and not spec.get("devices") and not spec.get("pid")
            and not spec.get("ipc") and not spec.get("volumes_from")
            and not spec.get("cap_add") and not spec.get("security_opt")
            and not spec.get("userns_mode") and not spec.get("cgroup")
            and not spec.get("uts"),
            "Unsafe container mode or host access")
    networks = config.get("networks") or {}
    require(set(networks) == {"default"} and not networks["default"].get("external")
            and networks["default"].get("name") == project + "_default"
            and networks["default"].get("driver", "bridge") == "bridge",
            "Expected only the disposable project-owned bridge")
    for volume in (config.get("volumes") or {}).values():
        require(not volume.get("external") and not volume.get("driver_opts")
                and volume.get("driver", "local") == "local"
                and volume.get("name", "").startswith(project + "_"),
                "External/host-backed named volume refused")
    require(not config.get("secrets") and not config.get("configs"),
            "Unexpected secrets/configs for standalone fixture")
    root = Path.cwd().resolve()
    for volume in spec.get("volumes") or []:
        if volume.get("type") == "bind":
            source = Path(volume["source"]).resolve()
            require(source.is_relative_to(root), "Host bind outside checkout refused")
        else:
            require(volume.get("type") == "volume", "Unexpected mount type")
    ports = {}
    for binding in spec.get("ports") or []:
        require(binding.get("host_ip") == "127.0.0.1"
                and binding.get("protocol", "tcp") == "tcp", "Non-loopback or non-TCP port")
        target = port_number(binding["target"])
        published = port_number(binding["published"])
        key = f"{target}/tcp"
        require(key not in ports, "Multiple host bindings for a standalone port")
        ports[key] = [{"HostIp": "127.0.0.1", "HostPort": str(published)}]
    if ports:
        require(len(ports) == 1, "Expected one standalone HTTP publication")
        key, mappings = next(iter(ports.items()))
        return name, ports, int(key.split("/")[0]), int(mappings[0]["HostPort"])
    exposed = spec.get("expose") or []
    require(len(exposed) == 1, "Expected one explicitly exposed internal HTTP port")
    raw = str(exposed[0]).split("/")
    require(len(raw) == 1 or raw[1:] == ["tcp"], "Non-TCP internal port")
    return name, ports, port_number(raw[0]), None



def resolved_case(path, env, identity):
    require(not Path(path).is_symlink(), "Symlinked Compose file refused")
    project = project_for(path, identity)
    compose = (*DOCKER, "compose", "--ansi", "never", "-p", project, "-f", path)
    config = json.loads(cmd([*compose, "config", "--format", "json"], env))
    service, expected, internal, published = plan(config, project)
    return {"project": project, "service": service, "configured_bindings": expected,
            "internal_port": internal}, compose, published


def planned_inventory(env, paths):
    identity = run_identity(env)
    local_server(env)
    # Resolve each case independently on the inventory runner. No builds,
    # starts, or other container mutations take place on this runner.
    return {**paths, **identity, "cases": {
        path: resolved_case(path, env, identity)[0] for path in paths["included"]}}


def runtime(record, expected, project, service):
    require(record.get("running") is True, "Container is not running")
    require(record.get("project") == project and record.get("service") == service,
            "Container does not belong to the isolated project/service")
    network = project + "_default"
    require(record.get("network_mode") == network, "Unexpected runtime network mode")
    connected = record.get("networks") or {}
    require(set(connected) == {network}, "Unexpected connected networks")
    ports = record.get("ports")
    require(isinstance(ports, dict), "Missing runtime port evidence")
    actual = {key: value for key, value in ports.items() if value}
    require(actual == expected, "Actual host publication differs from exact Compose binding")
    addr = ipaddress.IPv4Address(connected[network]["IPAddress"])
    require(addr.is_private and not addr.is_loopback and not addr.is_unspecified,
            "Unexpected project bridge IPv4 address")
    return actual, str(addr)


def probe_nonloopback(port, env):
    # Test only IPv4 addresses assigned to this disposable runner's default
    # interfaces, without storing or printing the addresses in the receipt.
    routes = json.loads(cmd(["ip", "-j", "-4", "route", "show", "default"], env))
    devices = {item["dev"] for item in routes if item.get("dev")}
    addresses = set()
    for dev in devices:
        data = json.loads(cmd(["ip", "-j", "-4", "addr", "show", "dev", dev, "scope", "global"], env))
        for interface in data:
            for item in interface.get("addr_info", []):
                addr = ipaddress.IPv4Address(item["local"])
                if not addr.is_loopback:
                    addresses.add(str(addr))
    require(bool(addresses), "No non-loopback runner interface for refusal test")
    for address in sorted(addresses):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as client:
            client.settimeout(3)
            require(client.connect_ex((address, port)) == errno.ECONNREFUSED,
                    "Runner non-loopback connection was not refused")
    return len(addresses)


def page_url(host, port, endpoint, timeout=150):
    opener = build_opener(ProxyHandler({}), NoRedirect)
    routes = ["/"] if endpoint == "_dashboard" else ["/", f"/{endpoint}/"]
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for route in routes:
            url = f"http://{host}:{port}{route}"
            try:
                with opener.open(url, timeout=5) as response:
                    if response.status == 200 and response.headers.get_content_type() == "text/html":
                        body = response.read().decode("utf-8", "replace")
                        if parse(body).titles:
                            return url, route, body
            except (URLError, OSError):
                pass
        time.sleep(2)
    raise ValueError("No successful HTML response at root or endpoint prefix")


def heading(body, endpoint, url, evidence):
    expected = "Howdy World" if endpoint == "_dashboard" else "Howdy, World!"

    # Match the existing root smoke contract; the Topcoat demo adds a cowboy suffix.
    def matches(h):
        return h.strip() == expected if endpoint == "_dashboard" else expected in h

    if any(matches(h) for h in parse(body).headings):
        return "server-rendered"
    # Browser output is written only to the runner temp directory; the uploaded
    # receipt records the result, not full HTML, IP addresses, or browser logs.
    rendered = parse(render(url, evidence))
    require(any(matches(h) for h in rendered.headings),
            "Rendered page missing expected heading")
    return "browser-rendered"


def verify(path, evidence):
    env = hosted_env(os.environ)
    require(path in tracked()["included"], "File is excluded or untracked")
    identity = run_identity(env)
    project = project_for(path, identity)
    head = env.get("PR_HEAD_SHA") or env.get("GITHUB_SHA", "")
    tested = cmd(["git", "rev-parse", "HEAD"], env).strip()
    require(SHA.fullmatch(head) and SHA.fullmatch(tested), "Missing exact source SHA")
    evidence.mkdir(parents=True, exist_ok=True)
    receipt = {"schema": 2, "path": path, "pr_head": head, "tested_commit": tested, **identity,
               "runner": "github-hosted-linux-amd64", "docker_target": "local Unix socket",
               "project": project, "status": "failed", "phase": "preflight", "cleanup": "not-started"}
    compose = (*DOCKER, "compose", "--ansi", "never", "-p", project, "-f", path)
    started = False
    try:
        local_server(env)
        receipt["phase"] = "resolved-config"
        case, compose, published = resolved_case(path, env, identity)
        receipt.update(case)
        service, expected, internal = case["service"], case["configured_bindings"], case["internal_port"]
        receipt["phase"] = "build-start"
        started = True
        cmd([*compose, "up", "-d", "--build"], env, capture=False, timeout=1200)
        receipt["phase"] = "runtime-bindings"
        ids = cmd([*compose, "ps", "-q", service], env).splitlines()
        require(len(ids) == 1 and re.fullmatch(r"[0-9a-f]{12,64}", ids[0]),
                "Expected one running container ID")
        template = ('{"running":{{json .State.Running}},"network_mode":{{json .HostConfig.NetworkMode}},'
                    '"ports":{{json .NetworkSettings.Ports}},"networks":{{json .NetworkSettings.Networks}},'
                    '"project":{{json (index .Config.Labels "com.docker.compose.project")}},'
                    '"service":{{json (index .Config.Labels "com.docker.compose.service")}}}')
        record = json.loads(cmd([*DOCKER, "inspect", "--type", "container", "--format", template, ids[0]], env))
        actual, internal_address = runtime(record, expected, project, service)
        receipt["observed_bindings"] = actual
        receipt["network_mode"] = "verified-project-default-bridge"
        receipt["phase"] = "access"
        if published is not None:
            host, port = "127.0.0.1", published
            receipt["access"] = "loopback"
            receipt["nonloopback_refused_interfaces"] = probe_nonloopback(published, env)
        else:
            host, port = internal_address, internal
            receipt["access"] = "project-bridge-only"
        endpoint = path.split("/")[0]
        url, route, body = page_url(host, port, endpoint)
        receipt.update(http_status=200, route=route, content_type="text/html", phase="heading")
        receipt["heading"] = heading(body, endpoint, url, evidence)
        receipt["status"] = "passed"
        receipt["phase"] = "verified"
    finally:
        try:
            if started:
                cmd([*compose, "down", "--volumes", "--remove-orphans"], env, capture=False, timeout=120)
                selector = "label=com.docker.compose.project=" + project
                for resource in (("ps", "-aq"), ("network", "ls", "-q"), ("volume", "ls", "-q")):
                    require(not cmd([*DOCKER, *resource, "--filter", selector], env).strip(),
                            "Project-owned runtime resources remain")
                receipt["cleanup"] = "verified"
        except (OSError, ValueError, subprocess.SubprocessError):
            receipt["cleanup"] = "failed"
            receipt["status"] = "failed"
            raise
        finally:
            (evidence / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")



def reconcile(manifest, receipts, expected_inventory, head, tested, identity):
    require(SHA.fullmatch(head) and SHA.fullmatch(tested), "Missing exact source SHA")
    require(manifest.get("pr_head") == head and manifest.get("tested_commit") == tested,
            "Inventory belongs to another source revision")
    require(all(manifest.get(k) == v for k, v in identity.items()),
            "Inventory belongs to another run or attempt")
    require(manifest.get("included") == expected_inventory["included"]
            and manifest.get("excluded") == expected_inventory["excluded"],
            "Inventory differs from tracked Compose scope")
    expected = set(manifest["included"])
    cases = manifest.get("cases")
    require(isinstance(cases, dict) and set(cases) == expected, "Missing independent case plans")
    for path, case in cases.items():
        require(case.get("project") == project_for(path, identity), "Invalid inventory case project")
        require(isinstance(case.get("service"), str)
                and re.fullmatch(r"[a-zA-Z0-9_-]+", case["service"])
                and type(case.get("internal_port")) is int and 1 <= case["internal_port"] <= 65535
                and isinstance(case.get("configured_bindings"), dict), "Invalid inventory case plan")
    actual = {}
    for receipt in receipts:
        path = receipt.get("path")
        require(path in expected and path not in actual, "Unexpected or duplicate receipt")
        actual[path] = receipt
    missing = sorted(expected - set(actual))
    failed = []
    for path, receipt in sorted(actual.items()):
        published = receipt.get("configured_bindings")
        case = cases[path]
        endpoint = path.split("/")[0]
        routes = ("/",) if endpoint == "_dashboard" else ("/", f"/{endpoint}/")
        valid = (type(receipt.get("schema")) is int and receipt["schema"] == 2
                 and receipt.get("pr_head") == head
                 and all(receipt.get(k) == v for k, v in identity.items())
                 and all(receipt.get(k) == case.get(k) for k in
                         ("project", "service", "internal_port", "configured_bindings"))
                 and receipt.get("tested_commit") == tested
                 and receipt.get("runner") == "github-hosted-linux-amd64"
                 and receipt.get("docker_target") == "local Unix socket"
                 and receipt.get("status") == "passed" and receipt.get("phase") == "verified"
                 and receipt.get("cleanup") == "verified"
                 and receipt.get("network_mode") == "verified-project-default-bridge"
                 and type(receipt.get("http_status")) is int and receipt["http_status"] == 200
                 and receipt.get("content_type") == "text/html"
                 and receipt.get("route") in routes
                 and type(receipt.get("internal_port")) is int
                 and receipt.get("heading") in ("server-rendered", "browser-rendered")
                 and isinstance(published, dict) and published == receipt.get("observed_bindings"))
        if published:
            try:
                key, mappings = next(iter(published.items()))
                target = port_number(key.removesuffix("/tcp"))
                require(key == f"{target}/tcp" and len(published) == 1
                        and isinstance(mappings, list) and len(mappings) == 1
                        and mappings[0] == {"HostIp": "127.0.0.1",
                                            "HostPort": str(port_number(mappings[0]["HostPort"]))},
                        "Receipt has invalid loopback binding")
                count = receipt.get("nonloopback_refused_interfaces")
                valid = (valid and receipt.get("access") == "loopback"
                         and type(count) is int and count > 0 and receipt.get("internal_port") == target)
            except (AttributeError, KeyError, TypeError, ValueError):
                valid = False
        else:
            valid = (valid and receipt.get("access") == "project-bridge-only"
                     and "nonloopback_refused_interfaces" not in receipt)
        if not valid:
            failed.append(path)
    return {"pr_head": head, "tested_commit": tested, **identity, "expected": len(expected),
            "passed": len(expected) - len(missing) - len(failed), "missing": missing,
            "failed": failed, "excluded": manifest["excluded"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inventory", type=Path)
    parser.add_argument("--verify")
    parser.add_argument("--evidence", type=Path)
    parser.add_argument("--reconcile", type=Path)
    args = parser.parse_args()
    if args.reconcile and not args.inventory and not args.verify:
        directory = args.reconcile
        identity = run_identity(os.environ)
        attempt = identity["run_attempt"]
        manifest = json.loads((directory / f"standalone-inventory-amd64-{attempt}"
                               / "standalone-inventory.json").read_text())
        receipts = [json.loads(path.read_text()) for path in
                    sorted(directory.glob(f"standalone-amd64-{attempt}-*/receipt.json"))]
        head = os.environ.get("PR_HEAD_SHA") or os.environ.get("GITHUB_SHA", "")
        tested = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
        result = reconcile(manifest, receipts, tracked(), head, tested, identity)
        (directory / "summary.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(result, indent=2))
        require(not result["missing"] and not result["failed"], "Incomplete standalone acceptance")
    elif args.inventory and not args.verify:
        env = hosted_env(os.environ)
        result = planned_inventory(env, tracked())
        result["tested_commit"] = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
        result["pr_head"] = os.environ.get("PR_HEAD_SHA") or os.environ.get("GITHUB_SHA", "")
        args.inventory.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(result["included"], separators=(",", ":")))
    elif args.verify and args.evidence and not args.inventory:
        verify(args.verify, args.evidence)
    else:
        parser.error("Choose --inventory FILE, --verify FILE --evidence DIR or --reconcile DIR")


if __name__ == "__main__":
    main()
