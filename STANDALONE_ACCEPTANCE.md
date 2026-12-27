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

The inventory artifact records included files, every named exclusion and an independent
resolved case plan (project, service, target port and declared bindings) before any
case starts. Per-file receipts contain run and attempt IDs, path-derived project,
exact PR and tested commit SHAs, service and port mappings, access and cleanup
results, not full inspect output, host interface addresses, or environment values.
Reconciliation compares each receipt with its own case plan, so relabeled or stale
receipts cannot count as successful cases. A missing or failed receipt is not a
pass. Rerun the entire workflow rather than individual failed jobs: different
attempts do not share evidence. Download artifacts before the seven-day retention
expires.

The [initial failed run evidence](STANDALONE_ACCEPTANCE_INITIAL.json) preserves the
original sanitized inventory, summary and 46 per-file receipts with their verified
archive digests and artifact IDs. It records 44/46 access successes, all 38 published
port mappings loopback-only, eight internal-only services, and verified cleanup
for every case. WEBrick and Topcoat failed at access; the historical evidence is
not a final pass or an authorization to merge.

The workflow uses an explicit local Unix socket and strips inherited Docker/Compose
environment overrides. It is not a production or Atlantis acceptance workflow,
does not authorize any live change, and does not replace the ARM64 evidence requirement.
Run it on harness changes automatically or manually through GitHub Actions. Local
unit tests require no Docker:

```bash
python3 -m unittest discover -s bin/tests -p test_standalone_acceptance.py
```
