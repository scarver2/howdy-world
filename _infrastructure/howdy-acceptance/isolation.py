# _infrastructure/howdy-acceptance/isolation.py
"""Per-worker Compose identities for the initial acceptance scope: Clojure, the
dashboard and the NGINX proxy.

Two workers cannot share the repository's own Compose files on one daemon. The
root compose.yml pins container_name for clojure, dashboard and
infrastructure_proxy_nginx, and publishes the proxy on 127.0.0.1:80;
clojure/compose.yml publishes 127.0.0.1:3000. Renaming the project does not
change any of those, so the second worker collides on names and ports.

`project()` writes a standalone project for one worker slot instead:
- the project is named howdy-<slot>, so its network and containers get
  Compose-generated names, and no service sets container_name;
- only the proxy publishes a port, on 127.0.0.1 with a dynamic host port;
- images build from that worker's own worktree, and no volume, bind, host
  namespace or privilege is used;
- NGINX resolves upstreams at request time by service name (nginx.conf's
  resolver), so on each project's own network "clojure" and "dashboard" are that
  worker's containers.

This runs nothing. Broker v1 runs only its fixed Python fixture, so a
broker-run Compose lifecycle needs its own reviewed design; until then this is
the identity plan that lifecycle has to meet, checked offline.
"""
import argparse
import json
import sys
from pathlib import Path

SLOTS = ("w1", "w2")
# service: (build context in the worktree, container port)
SERVICES = {
    "clojure": ("clojure", 3000),
    "dashboard": ("_dashboard", 8080),
    "infrastructure_proxy_nginx": ("_infrastructure/proxy/nginx", 80),
}
PROXY = "infrastructure_proxy_nginx"
FORBIDDEN = ("container_name", "network_mode", "pid", "ipc", "privileged", "cap_add", "devices",
             "volumes", "volumes_from", "userns_mode", "extra_hosts")


def project(slot, worktree):
    if slot not in SLOTS:
        raise ValueError(f"slot must be one of {', '.join(SLOTS)}")
    root = Path(worktree)
    if not root.is_absolute():
        raise ValueError("worktree must be an absolute path")
    services = {}
    for name, (context, port) in SERVICES.items():
        if not (root / context / "Dockerfile").is_file():
            raise ValueError(f"{context}/Dockerfile is missing from {root}")
        service = {"build": {"context": str(root / context), "dockerfile": "Dockerfile"},
                   "expose": [str(port)], "restart": "no"}
        if name == PROXY:
            service["ports"] = [f"127.0.0.1::{port}"]
            service["depends_on"] = ["clojure", "dashboard"]
        services[name] = service
    return {"name": f"howdy-{slot}", "services": services}


def problems(config, slot):
    """Why a (possibly Compose-normalized) project config is not an isolated slot project."""
    out = []
    if config.get("name") != f"howdy-{slot}":
        out.append("project name is not howdy-" + slot)
    services = config.get("services") or {}
    if set(services) != set(SERVICES):
        out.append("services are not exactly " + ", ".join(sorted(SERVICES)))
    for name, service in services.items():
        out += [f"{name} sets {key}" for key in FORBIDDEN if key in service]
        ports = service.get("ports") or []
        if name != PROXY and ports:
            out.append(f"{name} publishes a port")
        for port in ports:
            if isinstance(port, str):
                ip, _, rest = port.partition(":")
                host, _, target = rest.partition(":")
                port = {"host_ip": ip, "published": host or None, "target": target}
            if port.get("host_ip") != "127.0.0.1":
                out.append(f"{name} publishes beyond 127.0.0.1")
            if port.get("published") not in (None, ""):
                out.append(f"{name} pins host port {port.get('published')}")
    for net in (config.get("networks") or {}).values():
        if net and net.get("external"):
            out.append("project joins an external network")
    return out


def pinned(config):
    """In a normalized config, the fixed container names and host ports of the scope services."""
    out = []
    for name in SERVICES:
        service = (config.get("services") or {}).get(name) or {}
        if service.get("container_name"):
            out.append(f"{name}: container_name {service['container_name']}")
        for port in service.get("ports") or []:
            if port.get("published"):
                out.append(f"{name}: host port {port['published']}")
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description="Write one worker slot's isolated Compose project (JSON).")
    ap.add_argument("--slot", required=True, choices=SLOTS)
    ap.add_argument("--worktree", required=True)
    args = ap.parse_args(argv)
    try:
        config = project(args.slot, args.worktree)
    except ValueError as err:
        print(f"refusing: {err}", file=sys.stderr)
        return 2
    bad = problems(config, args.slot)
    if bad:
        print("refusing: " + "; ".join(bad), file=sys.stderr)
        return 1
    print(json.dumps(config, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
