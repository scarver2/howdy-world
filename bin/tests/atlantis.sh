#!/usr/bin/env bash
# bin/tests/atlantis.sh
# Offline contract for the Atlantis Docker wrapper: never fall back to local Docker.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/../.." && pwd)"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
mkdir -p "$TMP/bin"
cat > "$TMP/bin/docker" <<'MOCK'
#!/usr/bin/env bash
printf '%s|%s|%s\n' "${DOCKER_CONTEXT:-}" "${DOCKER_HOST:-}" "$*" >> "$CALLS"
if [[ "$*" == "context inspect atlantis --format {{.Endpoints.docker.Host}}" ]]; then
  printf '%s\n' "${MOCK_ENDPOINT:-ssh://atlantis-docker}"
elif [[ "$*" == "--context atlantis info --format {{.Name}}" ]]; then
  [[ "${MOCK_REACHABLE:-yes}" == yes ]] || exit 1
fi
MOCK
chmod +x "$TMP/bin/docker"
export PATH="$TMP/bin:$PATH" CALLS="$TMP/calls" DOCKER_HOST=unix:///var/run/docker.sock DOCKER_CONTEXT=orbstack
# The default-overlay assertions below must not depend on the caller's environment.
unset HOWDY_COMPOSE_OVERRIDE

"$ROOT_DIR/bin/atlantis" compose -f compose.yml config --quiet
[[ "$(wc -l < "$CALLS" | tr -d ' ')" == 3 ]]
! grep -q 'unix:///var/run/docker.sock' "$CALLS"
grep -Fq 'atlantis||--context atlantis compose -f compose.yml config --quiet' "$CALLS"

: > "$CALLS"
"$ROOT_DIR/bin/atlantis" -- "$ROOT_DIR/bin/up" --build -d >/dev/null
grep -Fq 'atlantis||compose -f ' "$CALLS"
grep -Fq ' up --build -d' "$CALLS"
grep -Fq -- "-f $ROOT_DIR/compose.atlantis.yml up --build -d" "$CALLS"

: > "$CALLS"
"$ROOT_DIR/bin/atlantis" compose ps
grep -Fq "atlantis||--context atlantis compose -f $ROOT_DIR/compose.yml -f $ROOT_DIR/compose.atlantis.yml ps" "$CALLS"

# Flags after the subcommand belong to it (or the container), not to Compose.
: > "$CALLS"
"$ROOT_DIR/bin/atlantis" compose run --rm svc sh -fc 'true'
grep -Fq "atlantis||--context atlantis compose -f $ROOT_DIR/compose.yml -f $ROOT_DIR/compose.atlantis.yml run --rm svc sh -fc true" "$CALLS"

# Compose options before the subcommand are skipped over, values included.
: > "$CALLS"
"$ROOT_DIR/bin/atlantis" compose -p demo --profile all ps
grep -Fq "atlantis||--context atlantis compose -f $ROOT_DIR/compose.yml -f $ROOT_DIR/compose.atlantis.yml -p demo --profile all ps" "$CALLS"

# An explicit Compose file is kept as given.
: > "$CALLS"
"$ROOT_DIR/bin/atlantis" compose -p demo -f other.yml ps
grep -Fq "atlantis||--context atlantis compose -p demo -f other.yml ps" "$CALLS"

: > "$CALLS"
export MOCK_ENDPOINT=unix:///var/run/docker.sock
if "$ROOT_DIR/bin/atlantis" compose ps 2> "$TMP/error"; then
  echo 'Expected unsafe context to fail' >&2; exit 1
fi
[[ "$(wc -l < "$CALLS" | tr -d ' ')" == 1 ]]
grep -q 'Refusing unexpected' "$TMP/error"
unset MOCK_ENDPOINT

: > "$CALLS"
export MOCK_REACHABLE=no
if "$ROOT_DIR/bin/atlantis" compose ps 2> "$TMP/error"; then
  echo 'Expected unreachable daemon to fail' >&2; exit 1
fi
[[ "$(wc -l < "$CALLS" | tr -d ' ')" == 2 ]]
grep -q 'no local Docker fallback' "$TMP/error"
unset MOCK_REACHABLE

printf 'Atlantis Docker wrapper contract passed\n'
