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
require_command wc
require_command tr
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
      alternate) printf '%s\n' 'unix:///tmp/alternate.sock' ;;
      atlantis) printf '%s\n' 'ssh://atlantis-docker' ;;
      tcp) printf '%s\n' 'tcp://example:2375' ;;
      *) exit 1 ;;
    esac ;;
  '--host unix:///tmp/docker.sock '*|'--host unix:///tmp/alternate.sock '*)
    if [[ -z "${BUILDX_CONFIG:-}" ]]; then
      case "$*" in
        '--host unix:///tmp/docker.sock image inspect '*)
          exit "${MOCK_IMAGE_EXIT:-0}" ;;
        '--host unix:///tmp/docker.sock run --pull never '*)
          [[ "$*" == *' nginx -t'* ]] || exit 15
          if [[ "${MOCK_NGINX_EXIT:-0}" != 0 ]]; then
            echo '[emerg] 1#1: invalid fixture config' >&2
            exit "$MOCK_NGINX_EXIT"
          fi
          exit 0 ;;
        *' compose -f '*)
          [[ -z "${TMPDIR+x}" && "${COMPOSE_BAKE:-}" == false && "${COMPOSE_DISABLE_ENV_FILE:-}" == 1 && -z "${COMPOSE_ENV_FILES:-}${BUILDX_BAKE_FILE:-}${BUILDX_BAKE_FILE_SEPARATOR:-}" ]] || exit 17
          case "$*" in
            *' config --services') printf '%s\n' javascript-node infrastructure_proxy_nginx dashboard ;;
            *' down '*|*' down'|*' logs '*|*' logs'|*' ps '*|*' version') ;;
            *) exit 14 ;;
          esac
          exit "${MOCK_DOCKER_EXIT:-0}" ;;
        *) exit 14 ;;
      esac
    fi
    [[ -n "${BUILDX_CONFIG:-}" && "$BUILDX_CONFIG" != "$INHERITED_BUILDER_CONFIG" && -d "$BUILDX_CONFIG" ]] || exit 11
    if [[ "${MOCK_REQUIRE_DEFAULT_TMPDIR:-0}" == 1 && -n "${TMPDIR+x}" ]]; then exit 16; fi
    [[ -z "$(ls -A "$BUILDX_CONFIG")" ]] || exit 12
    [[ "${COMPOSE_BAKE:-}" == false && "${COMPOSE_DISABLE_ENV_FILE:-}" == 1 && -z "${COMPOSE_ENV_FILES:-}${BUILDX_BAKE_FILE:-}${BUILDX_BAKE_FILE_SEPARATOR:-}" ]] || exit 13
    printf '%s\n' "$BUILDX_CONFIG" >> "$BUILDER_CONFIGS"
    touch "$BUILDX_CONFIG/simulated-state"
    if [[ "$*" == *' compose -f compose.yml config --services' ]]; then
      printf '%s\n' javascript-node infrastructure_proxy_nginx dashboard
    fi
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
contract_info() { printf '%s\n' "$*" >> "$TMP/info"; }
unset HOWDY_CI_DOCKER_CONTEXT
: > "$CALLS"
# An unwritable/missing temp directory must not skip a cached-image check.
# Require a real probe (and no new Buildx allocation), not just exit zero.
before="$(wc -l < "$BUILDER_CONFIGS")"
TMPDIR="$TMP/no-such-directory" contract_run
[[ "$(wc -l < "$BUILDER_CONFIGS")" == "$before" ]]
grep -Fq 'configuration is valid' "$TMP/info"
grep -Fq -- '--host unix:///tmp/docker.sock image inspect nginx:test' "$CALLS"
grep -Fq -- '--host unix:///tmp/docker.sock run --pull never --rm --network none' "$CALLS"
# Reject pull flags before the image, not literal container command args.
count="$(wc -l < "$CALLS")"
if ci_local_docker_probe "$endpoint" run --rm --pull always nginx:test nginx -t; then
  echo 'Accepted pull override' >&2; exit 1
fi
if ci_local_docker_probe "$endpoint" run --rm --pull=always nginx:test nginx -t; then
  echo 'Accepted equals-form pull override' >&2; exit 1
fi
[[ "$(wc -l < "$CALLS")" == "$count" ]]
ci_local_docker_probe "$endpoint" run --rm --network none nginx:test nginx -t --pull=always
# A genuinely absent image remains a skip, and nginx failure is reported.
: > "$CALLS"
: > "$TMP/info"
MOCK_IMAGE_EXIT=1 contract_run
grep -Fq 'skipped' "$TMP/info"
if grep -Fq 'run --pull' "$CALLS"; then exit 1; fi
if out="$(MOCK_NGINX_EXIT=1 contract_run 2>&1)"; then
  echo 'Invalid nginx config passed' >&2; exit 1
fi
[[ "$out" == *'invalid fixture config'* ]]
export HOWDY_CI_DOCKER_CONTEXT=atlantis
: > "$CALLS"
contract_run
if grep -Eq -- '(^--host|^run |^image )' "$CALLS"; then
  echo "Remote context reached a daemon operation" >&2
  exit 1
fi
# Pin root fixtures against caller overrides; the mock uses these exact
# Compose and log arguments. Do not change the caller shell environment.
export COMPOSE_FILE=compose.yml TAIL_LINES=200 COMPOSE_PROJECT_NAME=howdy-local-fixture
# Actual root entrypoints must not take the ordinary compose path when a
# remote context is selected. Aliases and restart inherit the same guard.
for context in atlantis tcp missing; do
  : > "$CALLS"
  for entry in up build down logs start stop restart; do
    if out="$(HOWDY_CI_DOCKER_CONTEXT="$context" "$ROOT/bin/$entry" 2>&1)"; then
      echo "Root $entry accepted nonlocal context: $context" >&2; exit 1
    fi
    [[ "$out" == *'remote daemons are refused'* ]]
  done
  if grep -Eq '^(--host|compose |run |image )' "$CALLS"; then
    echo 'Root entrypoint attempted a daemon operation on nonlocal context' >&2; exit 1
  fi
done
: > "$CALLS"
unset HOWDY_CI_DOCKER_CONTEXT
if out="$(env -u DOCKER_HOST -u DOCKER_CONTEXT MOCK_CONTEXT=atlantis "$ROOT/bin/up" 2>&1)"; then
  echo 'Root up accepted saved remote context' >&2; exit 1
fi
[[ "$out" == *'remote daemons are refused'* ]]
if grep -Eq '^(--host|compose )' "$CALLS"; then exit 1; fi
# Explicit local selection with inherited remote overrides must pin a Unix
# socket for each command, including service validation and actual build.
: > "$CALLS"
for entry in up down logs restart; do
  HOWDY_CI_DOCKER_CONTEXT=local "$ROOT/bin/$entry" >/dev/null
done
HOWDY_CI_DOCKER_CONTEXT=local "$ROOT/bin/build" javascript-node >/dev/null
for expected in 'up -d' 'down --remove-orphans' 'logs --tail=200' 'config --services' 'build javascript-node'; do
  grep -Fxq -- "--host unix:///tmp/docker.sock compose -f compose.yml $expected" "$CALLS"
done
if grep -Eq '^compose |^--host (ssh|tcp):' "$CALLS"; then exit 1; fi
# Honor the intended alternate local daemon instead of silently using the
# saved one, while refusing remote or ambiguous ambient selections.
: > "$CALLS"
env -u DOCKER_HOST DOCKER_CONTEXT=alternate "$ROOT/bin/down" >/dev/null
env -u DOCKER_CONTEXT DOCKER_HOST=unix:///tmp/alternate.sock "$ROOT/bin/logs" >/dev/null
grep -Fxq -- '--host unix:///tmp/alternate.sock compose -f compose.yml down --remove-orphans' "$CALLS"
grep -Fxq -- '--host unix:///tmp/alternate.sock compose -f compose.yml logs --tail=200' "$CALLS"
if grep -Fq -- '--host unix:///tmp/docker.sock' "$CALLS"; then
  echo 'Lifecycle used the saved daemon instead of the explicit local one' >&2; exit 1
fi
: > "$CALLS"
if env -u DOCKER_HOST DOCKER_CONTEXT=atlantis "$ROOT/bin/down" >/dev/null 2>&1 ||
   env -u DOCKER_CONTEXT DOCKER_HOST=ssh://atlantis-docker "$ROOT/bin/down" >/dev/null 2>&1 ||
   DOCKER_CONTEXT=alternate DOCKER_HOST=unix:///tmp/docker.sock "$ROOT/bin/down" >/dev/null 2>&1; then
  echo 'Accepted a remote or ambiguous ambient target' >&2; exit 1
fi
if grep -Fq -- '--host ' "$CALLS"; then exit 1; fi
# An explicitly exported project name is required when any implicit dotenv
# selection may have supplied it. Do not parse or source that file.
: > "$CALLS"
if out="$(env -u COMPOSE_PROJECT_NAME HOWDY_CI_DOCKER_CONTEXT=local "$ROOT/bin/down" 2>&1)"; then
  echo 'Accepted ambiguous project from COMPOSE_ENV_FILES' >&2; exit 1
fi
[[ "$out" == *'COMPOSE_PROJECT_NAME explicitly'* && ! -s "$CALLS" ]]
mkdir -p "$TMP/dotenv"
printf 'COMPOSE_PROJECT_NAME=other\n' > "$TMP/dotenv/.env"
if (cd "$TMP/dotenv"; unset COMPOSE_PROJECT_NAME COMPOSE_ENV_FILES; require_explicit_compose_project compose.yml); then
  echo 'Accepted ambiguous project from .env' >&2; exit 1
fi
(cd "$TMP/dotenv"; require_explicit_compose_project compose.yml)
# Teardown and logs must still reach local Docker if TMPDIR is invalid;
# these non-building operations require no builder state.
: > "$CALLS"
before="$(wc -l < "$BUILDER_CONFIGS")"
for entry in down logs; do
  HOWDY_CI_DOCKER_CONTEXT=local TMPDIR="$TMP/no-such-directory" \
    MOCK_REQUIRE_DEFAULT_TMPDIR=1 "$ROOT/bin/$entry" >/dev/null
done
[[ "$(wc -l < "$BUILDER_CONFIGS")" == "$before" ]]
while IFS= read -r path; do [[ ! -e "$path" ]]; done < "$BUILDER_CONFIGS"
[[ -f "$INHERITED_BUILDER_CONFIG/selected-remote" ]]
grep -Fxq -- '--host unix:///tmp/docker.sock compose -f compose.yml down --remove-orphans' "$CALLS"
grep -Fxq -- '--host unix:///tmp/docker.sock compose -f compose.yml logs --tail=200' "$CALLS"
# If neither temp allocation is possible, never fall back to an inherited
# builder or call a daemon. Mock mktemp only; no real failure injection.
mkdir -p "$TMP/failed-temp"
cat > "$TMP/failed-temp/mktemp" <<'MOCK'
#!/bin/bash
printf 'mktemp failure\n' >> "$CALLS"
exit 1
MOCK
chmod +x "$TMP/failed-temp/mktemp"
: > "$CALLS"
if out="$(PATH="$TMP/failed-temp:$PATH" TMPDIR="$TMP/no-such-directory" \
  ci_local_docker "$endpoint" compose -f compose.yml build 2>&1)"; then
  echo 'Accepted failed temporary state allocation' >&2; exit 1
fi
[[ "$out" == *'Unable to create disposable Buildx state.'* ]]
[[ "$(wc -l < "$CALLS" | tr -d ' ')" == 2 ]]
[[ "$(sort -u "$CALLS")" == 'mktemp failure' ]]
# Recovery still reaches Docker when both temp allocations would fail.
: > "$CALLS"
PATH="$TMP/failed-temp:$PATH" TMPDIR="$TMP/no-such-directory" HOWDY_CI_DOCKER_CONTEXT=local "$ROOT/bin/down" >/dev/null
PATH="$TMP/failed-temp:$PATH" TMPDIR="$TMP/no-such-directory" HOWDY_CI_DOCKER_CONTEXT=local "$ROOT/bin/logs" >/dev/null
if grep -Fq 'mktemp failure' "$CALLS"; then exit 1; fi
grep -Fxq -- '--host unix:///tmp/docker.sock compose -f compose.yml down --remove-orphans' "$CALLS"
grep -Fxq -- '--host unix:///tmp/docker.sock compose -f compose.yml logs --tail=200' "$CALLS"
echo "PASS  local Docker and root lifecycle targeting (mock CLI)"
