#!/usr/bin/env python3
# bin/ci_endpoint_matrix.py
"""Select changed endpoint builds without rebuilding the entire stack for a route addition."""
import json
import subprocess
import sys


def output(*args, **kwargs):
    return subprocess.check_output(args, text=True, **kwargs)


def main():
    current = json.loads(output("docker", "compose", "config", "--format", "json"))
    services = set(current["services"]) - {"dashboard", "infrastructure_proxy_nginx"}
    base = sys.argv[1] if len(sys.argv) > 1 else ""
    if not base:
        print(json.dumps(sorted(services), separators=(",", ":")))
        return
    paths = output("git", "diff", "--name-only", base, "HEAD").splitlines()
    selected = {service for service in services if any(p.startswith(service + "/") for p in paths)}
    proxy = "_infrastructure/proxy/nginx/"
    for path in paths:
        if path.startswith(proxy + "conf.d/") and path.endswith(".conf"):
            service = path.rsplit("/", 1)[-1].removesuffix(".conf")
            if service in services:
                selected.add(service)
            elif service != "dashboard":
                selected.update(services)
        elif path.startswith("_infrastructure/proxy/"):
            selected.update(services)
        elif path in (".github/workflows/endpoint-smoke.yml", "bin/ci_endpoint_matrix.py"):
            # Exercise representative server and client-rendered endpoints when the selector changes.
            selected.update(s for s in ("rust-leptos", "javascript-react", "ruby-falcon") if s in services)
    if "compose.yml" in paths:
        original = output("git", "show", f"{base}:compose.yml")
        previous = json.loads(output("docker", "compose", "--project-directory", ".",
                                     "-f", "-", "config", "--format", "json", input=original))
        if {k: v for k, v in current.items() if k != "services"} != {
            k: v for k, v in previous.items() if k != "services"
        }:
            selected.update(services)
        else:
            selected.update(s for s in services if current["services"][s] != previous["services"].get(s))
    print(json.dumps(sorted(selected), separators=(",", ":")))


if __name__ == "__main__":
    main()
