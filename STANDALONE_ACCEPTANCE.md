<!-- STANDALONE_ACCEPTANCE.md -->
# Standalone / development loopback acceptance

The [Standalone loopback acceptance (AMD64)](.github/workflows/standalone-acceptance.yml)
workflow addresses the standalone/development runtime scope of issue #61. It selects
tracked endpoint and dashboard Compose files (canonical or legacy
`docker-compose` names, with `.yml` or `.yaml`, case-insensitive), one disposable GitHub-hosted x86_64
runner and project per file. It deliberately does not run on developer machines,
self-hosted runners, the root stack, scaffold templates, or
the documented unsupported Odin HTTP build. The named exclusions are exact;
an unclassified Compose-like path fails inventory rather than disappearing
from the matrix.

For each included file the job resolves Compose configuration, rejects unsafe or
ambiguous publication and host access (including unneeded capability grants,
security options, and explicit user namespace, cgroup or UTS modes), compares the exact declared host mappings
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
archive digests and artifact IDs. One excluded file's name was later replaced with
`compose.redacted.yml`, so that entry differs from the archives.
It records 44/46 access successes, all 38 published port mappings loopback-only, eight internal-only services, and verified cleanup
for every case. WEBrick and Topcoat failed at access; the historical evidence is
not a final pass or an authorization to merge.

The [subsequent successful durable receipt](https://github.com/scarver2/howdy-world/pull/218#issuecomment-8113928286)
for [run 52063678532](https://github.com/scarver2/howdy-world/actions/runs/52063678532)
attempt 1 records 46/46 supported standalone/development successes, 38 loopback
publications and eight internal-only services, with verified cleanup. The
receipt includes all per-file records and 48 archive digests; the
[independent acceptance](https://github.com/scarver2/howdy-world/pull/218#pullrequestreview-6521939876)
approved exact head `67f24e4a823cd4c60516a2896c6572f523c8018a`, subsequently
merged at `462c932ece0f5b4534d90b708aff92245caa65d3`.
[Issue #61 disposition](https://github.com/scarver2/howdy-world/issues/61#issuecomment-8124004817)
reconciles the separately retained ARM64 evidence. These historical receipts
are not fresh results for a changed harness or source tree, or production deployment.

The workflow uses an explicit local Unix socket and strips inherited Docker/Compose
environment overrides. It is not a production acceptance workflow,
does not authorize any live change, and does not replace the ARM64 evidence requirement.
Run it on harness changes automatically or manually through GitHub Actions. Local
unit tests require no Docker:

```bash
python3 -m unittest discover -s bin/tests -p test_standalone_acceptance.py
```
