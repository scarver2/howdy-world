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
# `! grep` would not stop the script under set -e, so fail explicitly.
if grep -q 'unix:///var/run/docker.sock' "$CALLS"; then
  echo 'Atlantis wrapper sent a call to the local Docker socket' >&2
  exit 1
fi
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

# Docker options that pick another daemon are refused before any Docker call.
for opt in '--context default' '--context=default' '-c default' '-H unix:///var/run/docker.sock' '--host=tcp://example:2375' '--config /tmp/other' '--log-level debug --context default'; do
  : > "$CALLS"
  # shellcheck disable=SC2086 # split the option and its value on purpose
  if "$ROOT_DIR/bin/atlantis" $opt ps 2> "$TMP/error"; then
    echo "Expected '$opt' to be refused" >&2; exit 1
  fi
  [[ ! -s "$CALLS" ]] || { echo "'$opt' reached Docker" >&2; exit 1; }
  grep -q 'always targets the atlantis context' "$TMP/error"
done

# Arguments after the Docker command are not Docker options.
: > "$CALLS"
"$ROOT_DIR/bin/atlantis" run --rm alpine sh -c 'true'
grep -Fq 'atlantis||--context atlantis run --rm alpine sh -c true' "$CALLS"

printf 'Atlantis Docker wrapper contract passed\n'
