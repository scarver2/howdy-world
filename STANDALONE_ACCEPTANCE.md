<!-- STANDALONE_ACCEPTANCE.md -->
# Standalone / development loopback acceptance

The [Standalone loopback acceptance (AMD64)](.github/workflows/standalone-acceptance.yml)
workflow addresses the standalone/development runtime scope of issue #61. It selects
tracked endpoint and dashboard Compose files, one disposable GitHub-hosted x86_64
runner and project per file. It deliberately does not run on developer machines,
self-hosted runners, the root stack, the Atlantis overlay, scaffold templates, or
the documented unsupported Odin HTTP build.

For each included file the job resolves Compose configuration, rejects unsafe or
ambiguous publication and host access, compares the exact declared host mappings
with Docker's runtime mappings, checks HTTP access and the Howdy heading (rendering
browser-driven pages where needed), checks non-loopback connection refusal on the
runner's own interfaces when publishing a port, and verifies project-owned
containers, networks and volumes are removed. Internal-only services are accessed
through their isolated project bridge without publishing a host port.

The inventory artifact records included files and every named exclusion. Per-file
receipts contain exact PR and tested commit SHAs, service and port mappings, access
and cleanup results, not full inspect output, host interface addresses, or environment
values. A missing or failed receipt is not a pass. Download artifacts before the
seven-day retention expires.

The workflow uses an explicit local Unix socket and strips inherited Docker/Compose
environment overrides. It is not a production or Atlantis acceptance workflow,
does not authorize any live change, and does not replace the ARM64 evidence requirement.
Run it on harness changes automatically or manually through GitHub Actions. Local
unit tests require no Docker:

```bash
python3 -m unittest discover -s bin/tests -p test_standalone_acceptance.py
```
