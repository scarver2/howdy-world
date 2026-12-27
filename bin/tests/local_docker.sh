#!/usr/bin/env bash
# bin/tests/local_docker.sh
# Exercise CI Docker selection using a mock CLI only.

set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
source "$ROOT/bin/functions/local_docker.sh"
require_command mktemp
require_command rm
require_command touch
require_command ls
require_command sort
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
mkdir -p "$TMP/bin"
export CALLS="$TMP/calls" BUILDER_CONFIGS="$TMP/builder-configs"
mkdir -p "$TMP/inherited-builder"
touch "$TMP/inherited-builder/selected-remote"
export INHERITED_BUILDER_CONFIG="$TMP/inherited-builder"
cat > "$TMP/bin/docker" <<'MOCK'
#!/usr/bin/env bash
set -euo pipefail
[[ -z "${DOCKER_CONTEXT:-}${DOCKER_HOST:-}${DOCKER_TLS_VERIFY:-}${DOCKER_CERT_PATH:-}${BUILDX_BUILDER:-}${BUILDKIT_HOST:-}" ]] || exit 9
printf '%s\n' "$*" >> "$CALLS"
case "$*" in
  'context show') printf '%s\n' "${MOCK_CONTEXT:-local}" ;;
  'context inspect '*)
    case "$3" in
      local) printf '%s\n' 'unix:///tmp/docker.sock' ;;
      atlantis) printf '%s\n' 'ssh://atlantis-docker' ;;
      tcp) printf '%s\n' 'tcp://example:2375' ;;
      *) exit 1 ;;
    esac ;;
  '--host unix:///tmp/docker.sock '*)
    [[ -n "${BUILDX_CONFIG:-}" && "$BUILDX_CONFIG" != "$INHERITED_BUILDER_CONFIG" && -d "$BUILDX_CONFIG" ]] || exit 11
    [[ -z "$(ls -A "$BUILDX_CONFIG")" ]] || exit 12
    [[ "${COMPOSE_BAKE:-}" == false && "${COMPOSE_DISABLE_ENV_FILE:-}" == 1 && -z "${COMPOSE_ENV_FILES:-}${BUILDX_BAKE_FILE:-}${BUILDX_BAKE_FILE_SEPARATOR:-}" ]] || exit 13
    printf '%s\n' "$BUILDX_CONFIG" >> "$BUILDER_CONFIGS"
    touch "$BUILDX_CONFIG/simulated-state"
    exit "${MOCK_DOCKER_EXIT:-0}" ;;
  *) exit 10 ;;
esac
MOCK
chmod +x "$TMP/bin/docker"
export PATH="$TMP/bin:$PATH" DOCKER_CONTEXT=atlantis DOCKER_HOST=ssh://atlantis-docker
export DOCKER_TLS_VERIFY=1 DOCKER_CERT_PATH=/tmp/cert BUILDX_BUILDER=atlantis
export BUILDX_CONFIG="$INHERITED_BUILDER_CONFIG" BUILDKIT_HOST=tcp://atlantis:1234
export COMPOSE_BAKE=true COMPOSE_ENV_FILES=other.env BUILDX_BAKE_FILE=other.hcl BUILDX_BAKE_FILE_SEPARATOR=other
unset HOWDY_CI_DOCKER_CONTEXT
endpoint="$(ci_local_docker_endpoint)"
[[ "$endpoint" == unix:///tmp/docker.sock ]]
# In isolated PATH fixtures, neither missing prerequisite may reach Docker
# or create builder state. The standard abort diagnostic must be retained.
mkdir -p "$TMP/no-tools" "$TMP/no-rm"
cat > "$TMP/no-rm/mktemp" <<'MOCK'
#!/bin/bash
printf 'Unexpected mktemp invocation\n' >> "$CALLS"
exit 99
MOCK
chmod +x "$TMP/no-rm/mktemp"
count="$(wc -l < "$CALLS")"
if out="$(PATH="$TMP/no-tools" ci_local_docker "$endpoint" compose build 2>&1)"; then
  echo 'Accepted missing mktemp' >&2; exit 1
fi
[[ "$out" == *'Missing required command: mktemp'* ]]
if out="$(PATH="$TMP/no-rm" ci_local_docker "$endpoint" compose build 2>&1)"; then
  echo 'Accepted missing rm' >&2; exit 1
fi
[[ "$out" == *'Missing required command: rm'* ]]
[[ "$(wc -l < "$CALLS")" == "$count" ]]
ci_local_docker "$endpoint" image inspect nginx:test
ci_local_docker "$endpoint" run --rm --network none nginx:test nginx -t
ci_local_docker "$endpoint" compose -f compose.yml build
ci_local_docker "$endpoint" compose -f compose.dev.yml up --build
# Fresh, disposable state for each invocation: none is the caller's state,
# none survives even on a failing Docker command, and its status propagates.
if MOCK_DOCKER_EXIT=23 ci_local_docker "$endpoint" compose build; then
  echo 'Docker failure was swallowed' >&2; exit 1
else
  [[ "$?" == 23 ]]
fi
[[ "$(sort -u "$BUILDER_CONFIGS" | wc -l | tr -d ' ')" == 5 ]]
while IFS= read -r path; do [[ ! -e "$path" ]]; done < "$BUILDER_CONFIGS"
[[ -f "$INHERITED_BUILDER_CONFIG/selected-remote" ]]
# Explicit builder override must fail before Docker sees any invocation.
count="$(wc -l < "$CALLS")"
for override in --builder --builder=atlantis; do
  if ci_local_docker "$endpoint" compose build "$override" atlantis; then
    echo 'Accepted explicit builder override' >&2; exit 1
  fi
done
[[ "$(wc -l < "$CALLS")" == "$count" ]]
for context in atlantis tcp missing; do
  export HOWDY_CI_DOCKER_CONTEXT="$context"
  if ci_local_docker_endpoint >/dev/null; then
    echo "Accepted nonlocal context: $context" >&2
    exit 1
  fi
done
if ci_local_docker ssh://atlantis-docker run anything; then
  echo "Accepted remote endpoint" >&2
  exit 1
fi
if grep -E -- '--host (ssh|tcp):' "$CALLS"; then
  echo "Remote daemon was contacted" >&2
  exit 1
fi
# Exercise the actual proxy contract with both local and remote contexts.
ROOT_DIR="$TMP/fixture"
mkdir -p "$ROOT_DIR/bin/functions" "$ROOT_DIR/_infrastructure/proxy/nginx/conf.d"
ln -s "$ROOT/bin/functions/local_docker.sh" "$ROOT_DIR/bin/functions/local_docker.sh"
ln -s "$ROOT/bin/functions/commands.sh" "$ROOT_DIR/bin/functions/commands.sh"
printf 'FROM nginx:test\n' > "$ROOT_DIR/_infrastructure/proxy/nginx/Dockerfile"
printf 'http {}\n' > "$ROOT_DIR/_infrastructure/proxy/nginx/nginx.conf"
source "$ROOT/bin/contracts/proxy.sh"
proxy_connect_timeout_problems() { :; }
contract_error() { echo "Unexpected contract error: $*" >&2; exit 1; }
contract_info() { :; }
unset HOWDY_CI_DOCKER_CONTEXT
: > "$CALLS"
contract_run
grep -Fq -- '--host unix:///tmp/docker.sock image inspect nginx:test' "$CALLS"
grep -Fq -- '--host unix:///tmp/docker.sock run --rm --network none' "$CALLS"
export HOWDY_CI_DOCKER_CONTEXT=atlantis
: > "$CALLS"
contract_run
if grep -Eq -- '(^--host|^run |^image )' "$CALLS"; then
  echo "Remote context reached a daemon operation" >&2
  exit 1
fi
echo "PASS  CI Docker targeting (mock CLI)"
