#!/usr/bin/env python3
# bin/ci_endpoint_matrix.py
"""Select endpoint builds for a pull request from changed paths."""
import json
import subprocess
import sys

services = subprocess.check_output(
    ["docker", "compose", "config", "--services"], text=True
).splitlines()
services = sorted(set(services) - {"dashboard", "infrastructure_proxy_nginx"})
base = sys.argv[1] if len(sys.argv) > 1 else ""
if not base:
    selected = services
else:
    paths = subprocess.check_output(
        ["git", "diff", "--name-only", base, "HEAD"], text=True
    ).splitlines()
    shared = any(
        p in ("compose.yml", ".github/workflows/endpoint-smoke.yml", "bin/ci_endpoint_matrix.py")
        or p.startswith("_infrastructure/proxy/")
        for p in paths
    )
    selected = services if shared else [
        s for s in services if any(p.startswith(s + "/") for p in paths)
    ]
print(json.dumps(selected, separators=(",", ":")))
