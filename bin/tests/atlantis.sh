#!/usr/bin/env bash
# bin/tests/atlantis.sh
# Offline contract for the Atlantis wrapper: only the listed lifecycle operations,
# always the Atlantis context with the fixed project, files and overlay, never a
# local daemon, and target-bound doctor checks. Uses mock docker and curl.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/../.." && pwd)"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
mkdir -p "$TMP/bin"
cat > "$TMP/bin/docker" <<'MOCK'
#!/usr/bin/env bash
printf '%s|%s|%s|%s\n' "${DOCKER_CONTEXT:-}" "${DOCKER_HOST:-}" "${COMPOSE_FILE:-}${COMPOSE_PROJECT_NAME:-}${COMPOSE_PROFILES:-}" "$*" >> "$CALLS"
case "$*" in
  'context inspect atlantis --format {{.Endpoints.docker.Host}}') printf '%s\n' "${MOCK_ENDPOINT:-ssh://atlantis-docker}" ;;
  'context inspect --format {{.Endpoints.docker.Host}}') printf '%s\n' "${MOCK_CURRENT:-unix:///var/run/docker.sock}" ;;
  '--context atlantis info --format {{.Name}}')
    [[ "${MOCK_REACHABLE:-yes}" == yes ]] || { echo 'This account is currently not available.' >&2; exit 1; }
    echo Atlantis ;;
  *' config --services') printf '%s\n' infrastructure_proxy_nginx python-fastapi ruby-webrick ;;
  *' ps --status running --quiet') for ((n = 0; n < ${MOCK_RUNNING:-2}; n++)); do echo "id$n"; done ;;
esac
MOCK
cat > "$TMP/bin/curl" <<'MOCK'
#!/usr/bin/env bash
printf 'curl|%s\n' "${*: -1}" >> "$CALLS"
printf '%s' "${MOCK_HTTP:-200}"
MOCK
chmod +x "$TMP/bin/docker" "$TMP/bin/curl"
# Hostile caller environment: every variable here must be ignored or refused.
export PATH="$TMP/bin:$PATH" CALLS="$TMP/calls" \
  DOCKER_HOST=unix:///var/run/docker.sock DOCKER_CONTEXT=orbstack \
  COMPOSE_FILE=other.yml COMPOSE_PROJECT_NAME=other COMPOSE_PROFILES=all \
  HOWDY_COMPOSE_OVERRIDE=/tmp/other.yml
unset HOWDY_ATLANTIS_HTTP_PORT

FIXED="--context atlantis compose -p howdy-world -f $ROOT_DIR/compose.yml -f $ROOT_DIR/compose.atlantis.yml"
fail() { echo "FAIL: $*" >&2; exit 1; }
run() { : > "$CALLS"; "$ROOT_DIR/bin/atlantis" "$@" > "$TMP/out" 2> "$TMP/error"; }
called() { grep -Fqx -- "|||$1" "$CALLS" || { cat "$CALLS" >&2; fail "expected call: $1"; }; }
no_local() {
  if grep -Eq 'unix://|\|orbstack\||other' "$CALLS"; then cat "$CALLS" >&2; fail 'inherited target or Compose setting reached Docker'; fi
}
refused() {
  if run "$@"; then fail "expected '$*' to be refused"; fi
  [[ ! -s "$CALLS" ]] || { cat "$CALLS" >&2; fail "'$*' reached Docker"; }
}

run config
called "$FIXED config --quiet"
[[ "$(wc -l < "$CALLS" | tr -d ' ')" == 3 ]] || fail 'config: expected inspect, probe and one Compose call'
no_local

run up ruby-webrick
called "$FIXED config --services"
called "$FIXED up -d --build ruby-webrick"
no_local

run build python-fastapi ruby-webrick
called "$FIXED build python-fastapi ruby-webrick"
run ps;   called "$FIXED ps"
run logs; called "$FIXED logs --tail=200"
run logs ruby-webrick; called "$FIXED logs --tail=200 ruby-webrick"
run down; called "$FIXED down --remove-orphans"
run info; [[ "$(cat "$TMP/out")" == Atlantis ]] || fail 'info: expected daemon name'
no_local

# Unknown services are refused after the config lookup, before any action.
if run up nosuch; then fail 'expected unknown service to be refused'; fi
grep -q "Unknown service 'nosuch'" "$TMP/error"
if grep -Fq ' up ' "$CALLS"; then fail 'unknown service reached compose up'; fi

# No raw Docker, no arbitrary commands, no Docker or Compose options, no extra
# arguments: each is refused before any Docker call.
refused
refused run --rm alpine sh -c true
refused exec python-fastapi sh
refused compose ps
refused -- bin/up
refused --context default ps
refused -Dcdefault ps
refused --log-level debug compose up
refused -H unix:///var/run/docker.sock ps
refused ps -a
refused config -f other.yml
refused down --volumes
refused info --format x
refused up -f other.yml
refused up --build
refused build 'svc;rm'
refused logs a b
grep -q "Unknown operation\|takes\|Refusing service name" "$TMP/error"

# The published port is validated; ports UGOS or root own are refused.
for port in 80 abc 70000 8088x; do
  if HOWDY_ATLANTIS_HTTP_PORT="$port" run ps; then fail "expected port '$port' to be refused"; fi
  [[ ! -s "$CALLS" ]] || fail "port '$port' reached Docker"
done

# Wrong endpoint: refused after the inspect, with no probe.
if MOCK_ENDPOINT=unix:///var/run/docker.sock run ps; then fail 'expected unsafe context to fail'; fi
[[ "$(wc -l < "$CALLS" | tr -d ' ')" == 1 ]]
grep -q 'Refusing unexpected' "$TMP/error"

# Unreachable: fail closed, and suggest no permission change.
if MOCK_REACHABLE=no run ps; then fail 'expected unreachable daemon to fail'; fi
[[ "$(wc -l < "$CALLS" | tr -d ' ')" == 2 ]]
grep -q 'no local Docker fallback' "$TMP/error"
grep -q 'changes no permissions' "$TMP/error"
if grep -Eiq 'usermod|docker group|-aG' "$TMP/error"; then fail 'unreachable hint suggests a permission grant'; fi

# doctor: every check is bound to the fixed project and the Atlantis URL.
run doctor || { cat "$TMP/out" "$TMP/error" >&2; fail 'healthy doctor should pass'; }
called "$FIXED config --services"
called "$FIXED ps --status running --quiet"
grep -Fqx 'curl|http://atlantis.local:8088/' "$CALLS" || fail 'doctor HTTP check not bound to Atlantis'
if grep -q localhost "$CALLS"; then fail 'doctor used a local URL'; fi
no_local
HOWDY_ATLANTIS_HTTP_PORT=9090 run doctor
grep -Fqx 'curl|http://atlantis.local:9090/' "$CALLS" || fail 'doctor ignored the configured port'
if MOCK_HTTP=502 run doctor; then fail 'doctor passed with HTTP 502'; fi
grep -q 'FAIL HTTP 502' "$TMP/error"
if MOCK_RUNNING=0 run doctor; then fail 'doctor passed with no running containers'; fi
grep -q 'no running containers' "$TMP/error"

# The local bin/doctor refuses when the active daemon is Atlantis, so a local
# default URL can't stand in for Atlantis health.
: > "$CALLS"
if (unset DOCKER_HOST DOCKER_CONTEXT; MOCK_CURRENT=ssh://atlantis-docker "$ROOT_DIR/bin/doctor") > "$TMP/out" 2>&1; then
  fail 'bin/doctor ran against the Atlantis context'
fi
grep -q 'bin/atlantis doctor' "$TMP/out" || fail 'bin/doctor did not point at bin/atlantis doctor'
if grep -Eq ' info|compose|curl' "$CALLS"; then fail 'bin/doctor checked Atlantis anyway'; fi
: > "$CALLS"
if DOCKER_HOST=ssh://atlantis-docker "$ROOT_DIR/bin/doctor" > "$TMP/out" 2>&1; then
  fail 'bin/doctor ran against DOCKER_HOST=atlantis'
fi
grep -q 'bin/atlantis doctor' "$TMP/out" || fail 'bin/doctor did not point at bin/atlantis doctor'

printf 'Atlantis Docker wrapper contract passed\n'
