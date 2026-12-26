#!/usr/bin/env python3
# bin/ci_endpoint_matrix.py
"""Select endpoint builds affected by a pull request."""
import json
import subprocess
import sys


def output(*args, **kwargs):
    return subprocess.check_output(args, text=True, **kwargs)


def select(current, previous, paths):
    services = set(current["services"]) - {"dashboard", "infrastructure_proxy_nginx"}
    selected = {service for service in services if any(p.startswith(service + "/") for p in paths)}
    for path in paths:
        if path.startswith("_dashboard/") or path.startswith("_infrastructure/proxy/"):
            selected.update(services)
        if path in (".github/workflows/endpoint-smoke.yml", "bin/ci_endpoint_matrix.py",
                    "bin/assert_endpoint_smoke.py", "bin/tests/test_ci_endpoint_matrix.py",
                    "bin/tests/test_endpoint_smoke.py"):
            selected.update(services)
    if "compose.yml" in paths:
        shared = {"dashboard", "infrastructure_proxy_nginx"}
        if ({k: v for k, v in current.items() if k != "services"} !=
                {k: v for k, v in previous.items() if k != "services"} or
                any(current["services"].get(s) != previous["services"].get(s) for s in shared)):
            selected.update(services)
        else:
            selected.update(s for s in services if current["services"][s] != previous["services"].get(s))
    return sorted(selected)


def main():
    current = json.loads(output("docker", "compose", "config", "--format", "json"))
    base = sys.argv[1] if len(sys.argv) > 1 else ""
    if not base:
        selected = sorted(set(current["services"]) - {"dashboard", "infrastructure_proxy_nginx"})
    else:
        paths = output("git", "diff", "--no-renames", "--name-only", base, "HEAD").splitlines()
        previous = current
        if "compose.yml" in paths:
            original = output("git", "show", f"{base}:compose.yml")
            previous = json.loads(output("docker", "compose", "--project-directory", ".",
                                         "-f", "-", "config", "--format", "json", input=original))
        selected = select(current, previous, paths)
    print(json.dumps(selected, separators=(",", ":")))


if __name__ == "__main__":
    main()
