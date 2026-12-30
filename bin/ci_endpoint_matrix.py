#!/usr/bin/env python3
# bin/ci_endpoint_matrix.py
"""Select endpoint builds affected by a pull request."""
import json
from pathlib import Path
import subprocess
import sys


def output(*args, **kwargs):
    return subprocess.check_output(args, text=True, **kwargs)


SHARED = {"dashboard", "infrastructure_proxy_nginx"}
ROUTES = "_infrastructure/proxy/nginx/conf.d/"
LINKS = "_dashboard/www/index.html"


def changed_services(services, paths):
    return {service for service in services if any(p.startswith(service + "/") for p in paths)}


def select(current, previous, paths):
    services = set(current["services"]) - SHARED
    selected = changed_services(services, paths)
    for path in paths:
        route = path.removeprefix(ROUTES).removesuffix(".conf")
        if path == ROUTES + route + ".conf" and route in services:
            # Every new endpoint adds its own route; it affects only that endpoint.
            selected.add(route)
        elif path == LINKS:
            continue
        elif path.startswith("_dashboard/") or path.startswith("_infrastructure/proxy/"):
            selected.update(services)
        if path in (".github/workflows/endpoint-smoke.yml", "bin/ci_endpoint_matrix.py",
                    "bin/assert_endpoint_smoke.py", "bin/tests/test_ci_endpoint_matrix.py",
                    "bin/tests/test_endpoint_smoke.py"):
            selected.update(services)
    if "compose.yml" in paths:
        if ({k: v for k, v in current.items() if k != "services"} !=
                {k: v for k, v in previous.items() if k != "services"} or
                any(current["services"].get(s) != previous["services"].get(s) for s in SHARED)):
            selected.update(services)
        else:
            selected.update(s for s in services if current["services"][s] != previous["services"].get(s))
    # Every smoke job also checks the dashboard page, so for its links one job is enough.
    if LINKS in paths and not selected and services:
        selected.add(min(services))
    return sorted(selected)


def has_test_service(service):
    """An endpoint opts in to its own checks with a test service in compose.dev.yml."""
    path = f"{service}/compose.dev.yml"
    return Path(path).is_file() and "test" in output(
        "docker", "compose", "-f", path, "--profile", "test", "config", "--services").splitlines()


def had_test_service(base, service):
    """Inspect a tracked base dev config. Failed Git/Compose reads are fatal."""
    path = f"{service}/compose.dev.yml"
    if path not in output("git", "ls-tree", "--name-only", base, "--", path).splitlines():
        return False
    original = output("git", "show", f"{base}:{path}")
    return "test" in output("docker", "compose", "--project-directory", service,
                            "-f", "-", "--profile", "test", "config", "--services",
                            input=original).splitlines()


def select_own(current, previous, paths, has_test=has_test_service, *, had_test):
    """New registrations and changed opted-in endpoints need their own checks."""
    services = set(current["services"]) - SHARED
    new = services - set(previous["services"])
    changed = changed_services(services, paths)
    selected = {s for s in new | changed if has_test(s)}
    missing = sorted(new - selected)
    if missing:
        raise SystemExit(f"New endpoints need a test service in compose.dev.yml: {', '.join(missing)}")
    removed = sorted(s for s in changed - new - selected if had_test(s))
    if removed:
        raise SystemExit(f"Existing endpoints cannot remove their test service: {', '.join(removed)}")
    return sorted(selected)


def main():
    current = json.loads(output("docker", "compose", "config", "--format", "json"))
    args = sys.argv[1:]
    own = "--own" in args
    base = next((arg for arg in args if arg != "--own"), "")
    if not base:
        selected = sorted(s for s in set(current["services"]) - SHARED if not own or has_test_service(s))
    else:
        paths = output("git", "diff", "--no-renames", "--name-only", base, "HEAD").splitlines()
        previous = current
        if "compose.yml" in paths:
            original = output("git", "show", f"{base}:compose.yml")
            previous = json.loads(output("docker", "compose", "--project-directory", ".",
                                         "-f", "-", "config", "--format", "json", input=original))
        selected = (select_own(current, previous, paths, had_test=lambda s: had_test_service(base, s))
                    if own else select(current, previous, paths))
    print(json.dumps(selected, separators=(",", ":")))


if __name__ == "__main__":
    main()
