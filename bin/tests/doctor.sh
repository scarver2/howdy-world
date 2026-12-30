#!/usr/bin/env bash
# bin/tests/doctor.sh
# Offline contract for bin/doctor: it checks a local Docker daemon only.
# Uses mock docker and curl; nothing runs.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/../.." && pwd)"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
mkdir -p "$TMP/bin" "$TMP/dockercfg"
cat > "$TMP/bin/docker" <<'MOCK'
#!/usr/bin/env bash
printf '%s|%s|%s\n' "${DOCKER_CONTEXT:-}" "${DOCKER_HOST:-}" "$*" >> "$CALLS"
F='--format {{.Endpoints.docker.Host}}'
case "$*" in
  "context inspect $F"|"context inspect saved $F") printf '%s\n' "${MOCK_CURRENT:-unix:///var/run/docker.sock}" ;;
  'context show') printf '%s\n' saved ;;
  "context inspect local $F") echo unix:///var/run/docker.sock ;;
  "context inspect ssh $F"|"context inspect alias $F") echo ssh://remote.example ;;
  "context inspect remote $F") echo tcp://build.example:2376 ;;
  'context inspect '*) echo 'context not found' >&2; exit 1 ;;
  *' config --services') printf '%s\n' infrastructure_proxy_nginx dashboard ;;
esac
MOCK
cat > "$TMP/bin/curl" <<'MOCK'
#!/usr/bin/env bash
printf 'curl|%s\n' "${*: -1}" >> "$CALLS"
while [[ $# -gt 1 ]]; do [[ "$1" == -o ]] && out="$2"; shift; done
[[ -z "${out:-}" ]] || printf '<title>Howdy World</title>' > "$out"
printf 200
MOCK
chmod +x "$TMP/bin/docker" "$TMP/bin/curl"
export PATH="$TMP/bin:$PATH" CALLS="$TMP/calls" DOCKER_CONFIG="$TMP/dockercfg"
fail() { echo "FAIL: $*" >&2; exit 1; }

# The local bin/doctor resolves the daemon Docker would use and refuses anything
# that is not local, before any daemon or HTTP check.
local_doctor() { : > "$CALLS"; env -u HOWDY_CI_DOCKER_CONTEXT -u DOCKER_HOST -u DOCKER_CONTEXT "$@" "$ROOT_DIR/bin/doctor" > "$TMP/out" 2>&1; }
local_refused() {
  local want="$1"; shift
  if local_doctor "$@"; then fail "bin/doctor ran with: $*"; fi
  grep -q -- "$want" "$TMP/out" || { cat "$TMP/out" >&2; fail "bin/doctor gave the wrong reason with: $*"; }
  if grep -Eq ' info|compose|curl' "$CALLS"; then cat "$CALLS" >&2; fail "bin/doctor checked a daemon with: $*"; fi
  # A rejected endpoint is never echoed: it can carry a password.
  if grep -Eq 'SYNTH(USER|PASS)|build\.example|example:2375' "$TMP/out"; then cat "$TMP/out" >&2; fail "bin/doctor printed the rejected endpoint with: $*"; fi
}
local_refused 'remote daemons are refused' MOCK_CURRENT=ssh://remote.example
local_refused 'remote daemons are refused' DOCKER_CONTEXT=ssh
local_refused 'remote daemons are refused' DOCKER_CONTEXT=alias
local_refused 'remote daemons are refused' DOCKER_CONTEXT=remote
local_refused 'remote daemons are refused' DOCKER_CONTEXT=missing
local_refused 'remote daemons are refused' DOCKER_HOST=ssh://remote.example
local_refused 'remote daemons are refused' DOCKER_HOST=tcp://example:2375
# Both set: refused either way round, whichever one is remote.
local_refused 'Both DOCKER_HOST and DOCKER_CONTEXT' DOCKER_HOST=tcp://example:2375 DOCKER_CONTEXT=ssh
local_refused 'Both DOCKER_HOST and DOCKER_CONTEXT' DOCKER_HOST=ssh://remote.example DOCKER_CONTEXT=local
# Positive controls: a local daemon gets past the guard to the daemon check.
local_doctor DOCKER_CONTEXT=local || true
grep -q '|--host unix:///var/run/docker.sock info' "$CALLS" || { cat "$TMP/out" >&2; fail 'bin/doctor refused a local context'; }
local_doctor DOCKER_HOST=unix:///var/run/docker.sock || true
grep -q '|--host unix:///var/run/docker.sock info' "$CALLS" || { cat "$TMP/out" >&2; fail 'bin/doctor refused a local DOCKER_HOST'; }
# Lifecycle commands require a Unix socket, so doctor may not suggest
# loopback TCP or named pipes are a supported preflight target.
for h in tcp://localhost:2375 tcp://127.0.0.1:2375 'tcp://[::1]:2375' npipe:////./pipe/docker_engine; do
  local_refused 'remote daemons are refused' DOCKER_HOST="$h"
done
local_doctor DOCKER_HOST=ssh://remote.example DOCKER_CONTEXT=alias HOWDY_CI_DOCKER_CONTEXT=local || true
grep -q '|--host unix:///var/run/docker.sock info' "$CALLS" || fail 'bin/doctor ignored explicit local override'
# The complete root preflight uses the same pinned target for every Docker
# query, even with a conflicting remote environment and saved context.
local_doctor DOCKER_HOST=ssh://remote.example DOCKER_CONTEXT=alias \
  HOWDY_CI_DOCKER_CONTEXT=local COMPOSE_FILE=compose.yml || { cat "$TMP/out" >&2; fail 'pinned local doctor failed'; }
for args in info 'compose -f compose.yml version' 'compose -f compose.yml config --services' 'compose -f compose.yml ps --status running --quiet'; do
  grep -Fq -- "|--host unix:///var/run/docker.sock $args" "$CALLS" || fail "local doctor did not pin: $args"
done
if grep -Eq '\|(info|compose)( |$)' "$CALLS"; then fail 'local doctor used an unpinned daemon'; fi

local_refused 'remote daemons are refused' DOCKER_HOST=tcp://localhost.example:2375
local_refused 'remote daemons are refused' DOCKER_HOST=tcp://127.0.0.1.example:2375
# Userinfo hides the real destination, which Docker connects to.
local_refused 'remote daemons are refused' DOCKER_HOST=tcp://localhost:SYNTHPASS@build.example:2375
local_refused 'remote daemons are refused' DOCKER_HOST=tcp://SYNTHUSER:SYNTHPASS@127.0.0.1:2375
local_refused 'remote daemons are refused' DOCKER_HOST=tcp://127.0.0.1:2375@build.example:2375
local_refused 'remote daemons are refused' 'DOCKER_HOST=tcp://[::1]:2375/x@build.example'

printf 'Local doctor contract passed\n'
