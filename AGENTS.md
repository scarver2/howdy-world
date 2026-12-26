<!-- AGENTS.md -->
# AGENTS.md — Howdy World Endpoint Checklist

Instructions for AI agents and contributors adding or maintaining a Howdy World endpoint.
Read [POLICY.md](POLICY.md) and [ARCHITECTURE.md](ARCHITECTURE.md) first; this file is the
operational inventory. The baseline is [`ruby-on-rails/`](ruby-on-rails), with
[`bin/templates/generic/`](bin/templates/generic) as the scaffold source.

An endpoint is **complete** only when every item below exists and `bin/ci` passes.

## 0. Code navigation (graft)

This repo is indexed by [graft](https://www.npmjs.com/package/graft); the graph lives in
`graft/` (gitignored, local only). Prefer graft over grepping and reading whole files, and
**keep the index fresh or its answers are wrong**:

```bash
graft build    # refresh the wiring graph ($0, no key; unchanged files replay from cache)
graft check    # exits non-zero if graft/ is stale relative to the code
```

- Run `graft build` at the start of a session, after pulling or switching branches, and after
  adding or moving an endpoint, before relying on `graft ask`, `callers`, `blast` or the MCP tools.
- Run `graft check` before trusting results you will act on (renames, blast radius).
- A new clone has no `graft/`; run `graft build` once. Never commit `graft/`.

## 1. Endpoint directory (`<endpoint>/`)

The directory name is lowercase kebab-case (`<language>` or `<language>-<framework>`).

### Required (enforced by `bin/contracts/endpoints.sh`)

| File | Purpose |
|---|---|
| `.dockerignore` | Keep build context small |
| `.gitignore` | Ignore build/dependency output |
| `Dockerfile` | Production image |
| `compose.yml` | Standalone production run (`bin/up`) |
| `README.md` | What it is, `bin/run`, `bin/up` |

### Required by convention (Rails baseline + scaffold template)

| File | Purpose |
|---|---|
| `bin/_lib.sh` | Resolves `ENDPOINT_DIR`, sources root `bin/_lib.sh`, `cd`s into the endpoint |
| `bin/build` | Build the app |
| `bin/clean` | Remove build artifacts and dependencies |
| `bin/doctor` | Verify local toolchain |
| `bin/down` | `docker compose down` |
| `bin/lint` | Run the linter (or `abort "No linter configured for <endpoint>."`) |
| `bin/logs` | Tail compose logs |
| `bin/outdated` | List outdated dependencies |
| `bin/restart` | `down` then `up` |
| `bin/run` | Development run (`compose.dev.yml` when present) |
| `bin/setup` | Install dependencies (use the lockfile) |
| `bin/start` | Alias for `bin/up` |
| `bin/stop` | Alias for `bin/down` |
| `bin/test` | Smoke test: the endpoint returns `Howdy, World!` |
| `bin/up` | Production run (`compose.yml`) |
| `bin/update` | Update dependencies |

Start from `bin/scaffold <endpoint> [port]`; it copies the scaffold template and registers the
endpoint. Replace every `Not implemented.` stub with real logic or a deliberate `abort`.

### Optional

`compose.dev.yml` + `Dockerfile.dev` (hot-reload development), `NOTES.md`, `TODO.md`,
a dependency lockfile (see below).

### Behavior

- Responds with HTML containing `<h1>Howdy, World!</h1>` (or plain text `Howdy, World!`).
- Publishes host ports on loopback only: write `"127.0.0.1:3000:3000"` in `compose.yml` and
  `compose.dev.yml`, not `"3000:3000"`, which listens on every interface. `bin/ci` enforces
  this (`bin/contracts/loopback_ports.sh`). The Atlantis overlay (`compose.atlantis.yml`) is
  the one entry point meant to be reached over the LAN.
- Listens on a single internal port and works under its base path `/<endpoint>/`,
  or tolerates the proxy stripping it (see [POLICY.md](POLICY.md)).
- Builds from a **committed lockfile** with a deterministic install
  (`npm ci`, `bundle install --frozen`, `go.sum`, `mix.lock`, `shard.lock`, …). Pin the framework version.
- **Pins every version.** No `latest`, bare `alpine`, `stable` or `mainline` tags in `FROM` lines or
  installs (`npm install foo@latest`, `go install …@latest`); use an exact tag such as `nginx:1.31.11-alpine`.
  Third-party code vendored under an endpoint is exempt.
- Does not reference other endpoints (client-side SPAs and databases excepted).
- Does not hardcode its framework patch version in served content.

## 2. Prologs

Line 1 of every source file is a comment naming its repo-relative path (enforced by
`bin/contracts/prologs.sh`):

| Type | Prolog |
|---|---|
| `.sh`, `.yml`, `.conf`, `.rb`, `.py`, `.ex`, `.exs`, `.cr`, `Dockerfile*`, `.dockerignore`, `.gitignore` | `# <path>` |
| `.js`, `.ts`, `.go`, `.cs`, `.java`, `.rs`, `.zig`, `.odin`, `.mod` | `// <path>` |
| `.html` | `<!-- <path> -->` |
| `.css` | `/* <path> */` |
| `.clj` | `;; <path>` |
| `.php` | `<?php` then `// <path>` |
| `bin/*` scripts | shebang on line 1, `# <path>` on line 2 |
| `.md` | `<!-- <path> -->` (not enforced; new docs should include it) |

Files with no enforced prolog (`.mjs`, `.astro`, `.json`, lockfiles) may be left alone, because
the checker only warns for unknown types. Exempt: `.json`, `.md`, `.svg`, images, lockfiles.

## 3. Root registration (every new endpoint touches all of these)

1. `compose.yml` — service with `build: ./<endpoint>`, `container_name`, `expose` (kept alphabetical).
2. `_infrastructure/proxy/nginx/conf.d/<endpoint>.conf` — redirect `/<endpoint>` → `/<endpoint>/`
   and the `location ^~ /<endpoint>/` proxy block (see `bin/templates/nginx_endpoint.conf`).
3. `_dashboard/www/index.html` — link in the supported list (alphabetical).
4. `README.md` — entry in the language list (alphabetical).
5. `TODO.md` — checked `[x]` entry in **Languages and Frameworks** (alphabetical).
6. `BENCHMARK.md` — a row produced by running `bin/benchmark` (never hand-written numbers).

## 4. Verification

```bash
bin/ci                 # contracts: required files, prologs, proxy, root compose
<endpoint>/bin/test    # endpoint smoke test (needs Docker)
```

`bin/ci` is the GitHub Actions gate on PRs to `master`. It scans every root-level directory
except `graft/`, which it skips, so any other untracked local directory (a scratch checkout or
build output) fails it locally but not in CI.

## 5. Git and PRs

- Default branch `master`; branches `feat/<name>`, `fix/<name>`, `chore/<name>`.
- Conventional Commits. Never force-push `master`; never `--no-verify`.
- PR body: `## Summary`, `## Test plan`.

## 6. Selective stack merges

Run `bin/github stack merge --only PR --dry-run` or `--plan=json` first. Preserve exact heads and the requested merge set. Stop on ambiguous topology, stale state, conflicts or failed verification. Never use the web merge button for selective merges. Report partial merges honestly. Review the dry-run plan before execution. Noninteractive execution requires `--yes`; possible history repair requires `--repair-branches`. Recover only from verified transaction receipts and do not automatically continue a partially failed merge. The shipped CLI is read-only until an independently enforced repository-wide publication fence is qualified; never use a local lock, user assertion, direct base push, or rules bypass as a substitute. Native stack members inherit trunk merge requirements: never unstack to escape them. Refuse protected-trunk interior extraction unless equivalent enforcement has been independently proven, and stop on held members, out-of-stack dependents or shared head refs.

—
Stan Carver II
Made in Texas 🤠
https://stancarver.com
