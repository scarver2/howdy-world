#!/usr/bin/env bash
# bin/tests/atlantis.sh
# Offline contract for the Atlantis wrapper: only the listed lifecycle operations,
# always the Atlantis context with the fixed project, files, overlay and builder,
# never a local daemon, and doctor checks bound to this project's own proxy,
# published port and dashboard. Uses mock docker and curl; nothing runs.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/../.." && pwd)"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
mkdir -p "$TMP/bin"
cat > "$TMP/bin/docker" <<'MOCK'
#!/usr/bin/env bash
printf '%s|%s|%s|%s\n' "${DOCKER_CONTEXT:-}" "${DOCKER_HOST:-}" "${COMPOSE_FILE:-}${COMPOSE_PROJECT_NAME:-}${COMPOSE_PROFILES:-}" "$*" >> "$CALLS"
[[ "$*" != *' build '* ]] ||
  printf 'builder=%s config=%s buildkit=%s\n' "${BUILDX_BUILDER:-}" "${BUILDX_CONFIG:-}" "${BUILDKIT_HOST:-}" >> "$CALLS"
F='--format {{.Endpoints.docker.Host}}'
case "$*" in
  "context inspect atlantis $F") printf '%s\n' "${MOCK_ENDPOINT:-ssh://atlantis-docker}" ;;
  "context inspect $F"|"context inspect saved $F") printf '%s\n' "${MOCK_CURRENT:-unix:///var/run/docker.sock}" ;;
  'context show') printf '%s\n' saved ;;
  "context inspect local $F") echo unix:///var/run/docker.sock ;;
  "context inspect alias $F") echo ssh://atlantis-docker ;;
  "context inspect remote $F") echo tcp://build.example:2376 ;;
  'context inspect '*) echo 'context not found' >&2; exit 1 ;;
  '--context atlantis info --format {{.Name}}')
    [[ "${MOCK_REACHABLE:-yes}" == yes ]] || { echo 'This account is currently not available.' >&2; exit 1; }
    echo Atlantis ;;
  '--context atlantis compose version --short')
    [[ "${MOCK_COMPOSE_VERSION-5.5.0}" != fail ]] || exit 1
    printf '%s\n' "${MOCK_COMPOSE_VERSION-5.5.0}" ;;
  '--context atlantis buildx inspect')
    [[ "${MOCK_BUILDX:-ok}" != fail ]] || exit 1
    printf 'Name:          %s\nDriver:        %s\nLast Activity: 2026-12-20\n\nNodes:\nName:             %s\nEndpoint:         %s\n' \
      "${MOCK_BUILDX_NAME:-atlantis}" "${MOCK_BUILDX_DRIVER:-docker}" "${MOCK_BUILDX_NAME:-atlantis}" "${MOCK_BUILDX_ENDPOINT:-atlantis}" ;;
  *' build '*)
    [[ -z "${MOCK_BUILD_FAILS:-}" || " $* " != *" $MOCK_BUILD_FAILS "* ]] || exit 1
    exit "${MOCK_BUILD_STATUS:-0}" ;;
  *' config --services')
    [[ "${MOCK_SERVICES-}" != fail ]] || exit 1
    printf '%s\n' ${MOCK_SERVICES-infrastructure_proxy_nginx dashboard python-fastapi ruby-webrick} ;;
  *' ps --status running --services')
    for svc in ${MOCK_RUNNING-infrastructure_proxy_nginx dashboard}; do echo "$svc"; done ;;
  *' port infrastructure_proxy_nginx 80')
    [[ "${MOCK_BINDING-0.0.0.0:8088}" != fail ]] || exit 1
    printf '%s\n' ${MOCK_BINDING-0.0.0.0:8088 [::]:8088}
    exit "${MOCK_PORT_STATUS:-0}" ;;
esac
MOCK
cat > "$TMP/bin/curl" <<'MOCK'
#!/usr/bin/env bash
printf 'curl|%s\n' "${*: -1}" >> "$CALLS"
printf 'curl-args|%s\n' "$*" >> "$CALLS"
while [[ $# -gt 1 ]]; do [[ "$1" == -o ]] && out="$2"; shift; done
printf '%s' "${MOCK_BODY-<title>Howdy World</title>}" > "${out:?}"
printf '%s' "${MOCK_HTTP:-200}"
exit "${MOCK_CURL_STATUS:-0}"
MOCK
cat > "$TMP/bin/ssh" <<'MOCK'
#!/usr/bin/env bash
printf 'ssh|%s\n' "$*" >> "$CALLS"
[[ "$*" == '-G atlantis-docker' ]] || { echo "unexpected ssh call: $*" >&2; exit 2; }
[[ "${MOCK_SSH:-ok}" != fail ]] || exit 255
printf 'user cora\nhostname %s\nport 22\n' "${MOCK_SSH_HOST-atlantis.example}"
[[ -z "${MOCK_SSH_EXTRA:-}" ]] || printf '%s\n' "$MOCK_SSH_EXTRA"
MOCK
chmod +x "$TMP/bin/docker" "$TMP/bin/curl" "$TMP/bin/ssh"
# Hostile caller environment: every variable here must be ignored or refused.
export PATH="$TMP/bin:$PATH" CALLS="$TMP/calls" \
  DOCKER_HOST=unix:///var/run/docker.sock DOCKER_CONTEXT=orbstack \
  COMPOSE_FILE=other.yml COMPOSE_PROJECT_NAME=other COMPOSE_PROFILES=all \
  HOWDY_COMPOSE_OVERRIDE=/tmp/other.yml \
  BUILDX_BUILDER=other BUILDX_CONFIG="$TMP/other" BUILDKIT_HOST=tcp://other:1234 \
  DOCKER_CONFIG="$TMP/dockercfg"
mkdir -p "$DOCKER_CONFIG"
unset HOWDY_ATLANTIS_HTTP_PORT

FIXED="--context atlantis compose --parallel 4 -p howdy-world -f $ROOT_DIR/compose.yml -f $ROOT_DIR/compose.atlantis.yml"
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

# Held services come from compose.atlantis.yml alone: each is refused by name
# before any Docker call, and also if the resolved project enables it anyway.
held_checks() { # <wrapper root> <held service>
  local root="$1" held="$2" operation selected args
  for operation in build up; do
    : > "$CALLS"
    if "$root/bin/atlantis" "$operation" ruby-webrick "$held" > "$TMP/out" 2> "$TMP/error"; then fail "$operation accepted held $held"; fi
    grep -Fq "'$held' is held pending separate authorization." "$TMP/error" || fail "$operation: wrong reason for $held"
    [[ ! -s "$CALLS" ]] || fail "$operation of held $held reached Docker"
    for selected in '' ruby-webrick; do
      args=("$operation")
      [[ -z "$selected" ]] || args+=("$selected")
      : > "$CALLS"
      if MOCK_SERVICES="infrastructure_proxy_nginx dashboard ruby-webrick $held" "$root/bin/atlantis" "${args[@]}" > "$TMP/out" 2> "$TMP/error"; then
        fail "enabled held $held accepted for $operation $selected"
      fi
      grep -Fq "held service '$held' is enabled" "$TMP/error" || fail "$operation: wrong reason for enabled $held"
      if grep -Eq ' buildx inspect| howdy-world .* (build|up)( |$)' "$CALLS"; then
        fail "held $held reached build or start"
      fi
    done
  done
}
source "$ROOT_DIR/bin/functions/atlantis_held.sh"
root_held="$(atlantis_held_services "$ROOT_DIR/compose.atlantis.yml")" || fail 'cannot read root Atlantis holds'
while IFS= read -r held; do
  [[ -z "$held" ]] || held_checks "$ROOT_DIR" "$held"
done <<<"$root_held"
# One added line holds another endpoint; a profile in any other form, or no
# overlay at all, refuses build and up rather than losing the hold.
FIXTURE="$TMP/fixture"
mkdir -p "$FIXTURE/bin/functions"
cp "$ROOT_DIR/bin/atlantis" "$FIXTURE/bin/"
cp "$ROOT_DIR/bin/functions/atlantis_held.sh" "$FIXTURE/bin/functions/"
cp "$ROOT_DIR/compose.atlantis.yml" "$FIXTURE/"
atlantis_hold_endpoint go-gin "$FIXTURE/compose.atlantis.yml"
atlantis_hold_endpoint javascript-node "$FIXTURE/compose.atlantis.yml"
held_checks "$FIXTURE" go-gin
held_checks "$FIXTURE" javascript-node
unreadable_hold() {
  local operation
  for operation in build up; do
    : > "$CALLS"
    if "$FIXTURE/bin/atlantis" "$operation" ruby-webrick > "$TMP/out" 2> "$TMP/error"; then fail "$operation passed: $1"; fi
    grep -Fq 'could not read the held services' "$TMP/error" || fail "$operation: wrong reason: $1"
    [[ ! -s "$CALLS" ]] || fail "$operation reached Docker: $1"
  done
}
for entry in '  zig:\n    profiles: [atlantis-held]' '  zig: {profiles: ["atlantis-held"]}' '  zig: {profiles: [other]}'; do
  printf "services:\n$entry\n" > "$FIXTURE/compose.atlantis.yml"
  unreadable_hold "$entry"
done
rm "$FIXTURE/compose.atlantis.yml"
unreadable_hold 'no overlay'

# bin/ci's hold contract: the list, compose.yml, the resolved project and the
# dashboard marks must agree. MOCK_DEPLOYED stands in for the rendered project.
mkdir -p "$FIXTURE/_dashboard/www"
cp "$ROOT_DIR/bin/assert_atlantis_holds.py" "$FIXTURE/bin/"
printf '{}\n' > "$FIXTURE/ATLANTIS_HOLD_AUTHORIZATIONS.json"
hold_contract() { # <expected message, or empty for a pass> <held line> <deployed> <dashboard line>
  local got
  printf 'services:\n  go: {build: ./go}\n  zig: {build: ./zig}\n' > "$FIXTURE/compose.yml"
  printf 'services:\n%s\n' "$2" > "$FIXTURE/compose.atlantis.yml"
  printf '%s\n' '<li><a href="/go/">Go</a></li>' "$4" > "$FIXTURE/_dashboard/www/index.html"
  got="$(
    # This is intentionally a local inventory fixture, not a Git PR checkout.
    unset GITHUB_EVENT_NAME HOWDY_PR_BASE_SHA
    source "$ROOT_DIR/bin/contracts/atlantis_hold.sh"
    contract_error() { echo "$1"; }
    docker() {
      case "$*" in
        *compose.atlantis.yml*' config --services') printf '%s\n' $MOCK_DEPLOYED ;;
        *' config --services') printf '%s\n' go zig ;;
        *) fail "unexpected Docker command: $*" ;;
      esac
    }
    MOCK_DEPLOYED="$3" ROOT_DIR="$FIXTURE" contract_run
  )"
  if [[ -z "$1" ]]; then [[ -z "$got" ]] || fail "hold contract: unexpected '$got'"
  else [[ "$got" == *"$1"* ]] || fail "hold contract: expected '$1', got '$got'"; fi
}
HOLD_ZIG='  zig: {profiles: [atlantis-held]}'
LINK_ZIG='<li><a href="/zig/">Zig</a></li>'
MARK_ZIG='<li><a href="/zig/">Zig</a> (not on Atlantis yet)</li>'
hold_contract '' "$HOLD_ZIG" 'go' "$MARK_ZIG"
hold_contract '' '  # none held' 'go zig' "$LINK_ZIG"
hold_contract 'write each held endpoint as' '  zig: {profiles: [other]}' 'go' "$MARK_ZIG"
hold_contract "Held endpoint 'zgi' is not registered" '  zgi: {profiles: [atlantis-held]}' 'go zig' "$LINK_ZIG"
hold_contract "'zig' is still in the resolved Atlantis project" "$HOLD_ZIG" 'go zig' "$MARK_ZIG"
hold_contract "Held endpoint 'zig' needs exactly one dashboard link marked" "$HOLD_ZIG" 'go' "$LINK_ZIG"
hold_contract "Dashboard marks 'zig' held but compose.atlantis.yml does not" '  # none held' 'go zig' "$MARK_ZIG"

run config
called "$FIXED config --quiet"
[[ "$(wc -l < "$CALLS" | tr -d ' ')" == 4 ]] || fail 'config: expected inspect, probe, Compose version and one Compose call'
called '--context atlantis compose version --short'
no_local

# Builds check buildx's current builder for the context, name no builder (Compose
# rejects the context builder by name), inherit no builder settings, and up never
# builds on its own.
run up ruby-webrick
called "$FIXED config --services"
called "--context atlantis buildx inspect"
called "$FIXED build ruby-webrick"
called "$FIXED up -d --no-build ruby-webrick"
grep -Fqx 'builder= config= buildkit=' "$CALLS" || fail 'build inherited a builder setting'
if grep -Fq -- '--builder' "$CALLS"; then fail 'build named a builder'; fi
no_local

run build python-fastapi ruby-webrick
called "$FIXED build python-fastapi ruby-webrick"
grep -Fqx 'builder= config= buildkit=' "$CALLS" || fail 'build inherited a builder setting'

# A failed build stops up before it starts anything.
: > "$CALLS"
if env MOCK_BUILD_STATUS=1 "$ROOT_DIR/bin/atlantis" up ruby-webrick > "$TMP/out" 2> "$TMP/error"; then fail 'up passed after a failed build'; fi
grep -Fq -- "$FIXED build ruby-webrick" "$CALLS" || fail 'up did not try the build'

if grep -Fq ' up -d ' "$CALLS"; then fail 'up started containers after a failed build'; fi

# Builds run a few services at a time: one Compose call for the whole stack opens
# more SSH connections than the server accepts. up still starts everything once.
MANY='s1 s2 s3 s4 s5'
MOCK_SERVICES="$MANY" run up
[[ "$(grep -F -- "$FIXED build" "$CALLS")" == "|||$FIXED build s1 s2
|||$FIXED build s3 s4
|||$FIXED build s5" ]] || { cat "$CALLS" >&2; fail 'up: expected the full stack built in batches of two'; }
[[ "$(grep -Fc -- "$FIXED up" "$CALLS")" == 1 ]] || fail 'up: expected one start'
called "$FIXED up -d --no-build"
MOCK_SERVICES="$MANY" run build s1 s2 s3
called "$FIXED build s1 s2"
called "$FIXED build s3"
# A failed batch stops the later ones, and starts nothing.
if MOCK_SERVICES="$MANY" MOCK_BUILD_FAILS=s3 run up; then fail 'up passed after a failed batch'; fi
if grep -Fq -- "$FIXED build s5" "$CALLS" || grep -Fq ' up -d ' "$CALLS"; then fail 'a failed batch did not stop up'; fi
# A failed or empty service lookup builds and starts nothing.
for services in fail ''; do
  if MOCK_SERVICES="$services" run up; then fail "up passed with service lookup '$services'"; fi
  if grep -Eq -- "howdy-world .* (build|up)( |\$)" "$CALLS"; then fail "up went on with service lookup '$services'"; fi
done

# buildx's current builder for the context must be the context's own docker
# builder; anything else, or no answer, refuses before building.
build_refused() {
  local why="$1"; shift
  if env "$@" "$ROOT_DIR/bin/atlantis" build ruby-webrick > "$TMP/out" 2> "$TMP/error"; then fail "build passed: $why"; fi
  grep -q 'Refusing to build' "$TMP/error" || { cat "$TMP/error" >&2; fail "build refused for the wrong reason: $why"; }
}
: > "$CALLS"
build_refused 'buildx inspect fails'          MOCK_BUILDX=fail
build_refused 'another builder is current'    MOCK_BUILDX_NAME=kiri MOCK_BUILDX_DRIVER=docker-container MOCK_BUILDX_ENDPOINT=kiri
build_refused 'same name, container driver'   MOCK_BUILDX_DRIVER=docker-container
build_refused 'same name, other endpoint'     MOCK_BUILDX_ENDPOINT=other
if grep -Fq -- "$FIXED build" "$CALLS"; then fail 'a refused builder still built'; fi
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

# A saved buildx instance named like the context could build elsewhere: refuse
# build and up before any Docker call; other operations are unaffected.
mkdir -p "$DOCKER_CONFIG/buildx/instances" && : > "$DOCKER_CONFIG/buildx/instances/atlantis"
refused build ruby-webrick
grep -q "saved buildx builder named 'atlantis'" "$TMP/error"
refused up
run ps; called "$FIXED ps"
rm "$DOCKER_CONFIG/buildx/instances/atlantis"

# The published port is validated; ports UGOS or root own are refused.
for port in 80 abc 70000 8088x; do
  if HOWDY_ATLANTIS_HTTP_PORT="$port" run ps; then fail "expected port '$port' to be refused"; fi
  [[ ! -s "$CALLS" ]] || fail "port '$port' reached Docker"
done

# Wrong endpoint: refused after the inspect, with no probe.
if MOCK_ENDPOINT=unix:///var/run/docker.sock run ps; then fail 'expected unsafe context to fail'; fi
[[ "$(wc -l < "$CALLS" | tr -d ' ')" == 1 ]]
grep -q 'Refusing unexpected' "$TMP/error"
if MOCK_ENDPOINT='tcp://SYNTHUSER:SYNTHPASS@build.example:2376' run ps; then fail 'expected a tcp endpoint to fail'; fi
if grep -Eq 'SYNTH(USER|PASS)|build\.example' "$TMP/out" "$TMP/error"; then fail 'bin/atlantis printed the rejected endpoint'; fi

# Unreachable: fail closed, and suggest no permission change.
if MOCK_REACHABLE=no run ps; then fail 'expected unreachable daemon to fail'; fi
[[ "$(wc -l < "$CALLS" | tr -d ' ')" == 2 ]]
grep -q 'no local Docker fallback' "$TMP/error"
grep -q 'changes no permissions' "$TMP/error"
if grep -Eiq 'usermod|docker group|-aG' "$TMP/error"; then fail 'unreachable hint suggests a permission grant'; fi

# doctor: every check is bound to this project's proxy, port and dashboard.
run doctor || { cat "$TMP/out" "$TMP/error" >&2; fail 'healthy doctor should pass'; }
called "$FIXED config --services"
called "$FIXED ps --status running --services"
called "$FIXED port infrastructure_proxy_nginx 80"
grep -Fqx 'curl|http://atlantis.local:8088/' "$CALLS" || fail 'doctor HTTP check not bound to Atlantis'
grep -Fqx 'ssh|-G atlantis-docker' "$CALLS" || fail 'doctor did not read the SSH route'
grep -Fq -- '--connect-to atlantis.local:8088:atlantis.example:8088 ' "$CALLS" || fail 'doctor HTTP check not pinned to the SSH route host'
if grep -Fq 'atlantis.example' "$TMP/out" "$TMP/error"; then fail 'doctor printed the SSH route host'; fi
grep -q 'partial stack: 2 of 4' "$TMP/out" || fail 'doctor did not report a partial stack'
if grep -q localhost "$CALLS"; then fail 'doctor used a local URL'; fi
no_local
MOCK_RUNNING='infrastructure_proxy_nginx dashboard python-fastapi ruby-webrick' run doctor
grep -q 'full stack: all 4' "$TMP/out" || fail 'doctor did not report the full stack'
# An orphan container does not stand in for a stopped configured service.
MOCK_RUNNING='infrastructure_proxy_nginx dashboard python-fastapi orphan' run doctor
grep -q 'partial stack: 3 of 4' "$TMP/out" || { cat "$TMP/out" >&2; fail 'doctor counted an orphan as a configured service'; }
HOWDY_ATLANTIS_HTTP_PORT=9090 MOCK_BINDING=0.0.0.0:9090 run doctor
grep -Fqx 'curl|http://atlantis.local:9090/' "$CALLS" || fail 'doctor ignored the configured port'
grep -Fq -- '--connect-to atlantis.local:9090:atlantis.example:9090 ' "$CALLS" || fail 'doctor pinned the wrong port'
# curl must ignore any curl config file: -q works only as the first argument.
grep -Eq '^curl-args\|-q ' "$CALLS" || fail 'doctor did not pass -q as the first curl argument'

# Negative controls: each must fail doctor.
doctor_fails() {
  local why="$1" want="$2"; shift 2
  if env "$@" "$ROOT_DIR/bin/atlantis" doctor > "$TMP/out" 2> "$TMP/error"; then fail "doctor passed: $why"; fi
  grep -q -- "$want" "$TMP/error" || { cat "$TMP/error" >&2; fail "doctor gave the wrong reason: $why"; }
}
# The HTTP check goes only to the SSH route's host; anything that stops it
# from being pinned fails, without an HTTP request.
doctor_unpinned() {
  local why="$1" want="$2"; shift 2
  : > "$CALLS"
  doctor_fails "$why" "$want" "$@"
  if grep -q '^curl|' "$CALLS"; then fail "doctor sent HTTP without a pinned host: $why"; fi
}
doctor_unpinned 'ssh -G fails'                'could not read the atlantis-docker SSH route' MOCK_SSH=fail
doctor_unpinned 'route uses ProxyJump'        'jump host or proxy command' MOCK_SSH_EXTRA='proxyjump bastion'
doctor_unpinned 'route uses ProxyCommand'     'jump host or proxy command' MOCK_SSH_EXTRA='proxycommand nc %h %p'
# Mixed records: a "none" record never excuses a real one, in either order.
doctor_unpinned 'proxyjump none + proxycommand'  'jump host or proxy command' MOCK_SSH_EXTRA=$'proxyjump none\nproxycommand nc %h %p'
doctor_unpinned 'proxycommand + proxyjump none'  'jump host or proxy command' MOCK_SSH_EXTRA=$'proxycommand nc %h %p\nproxyjump none'
doctor_unpinned 'proxycommand none + proxyjump'  'jump host or proxy command' MOCK_SSH_EXTRA=$'proxycommand none\nproxyjump bastion'
doctor_unpinned 'no host name'                'no usable host name' MOCK_SSH_HOST=''
doctor_unpinned 'host name with a space'      'no usable host name' MOCK_SSH_HOST='evil host'
doctor_unpinned 'host name with userinfo'     'no usable host name' MOCK_SSH_HOST='u@evil.example'
doctor_unpinned 'host name with a port'       'no usable host name' MOCK_SSH_HOST='evil.example:80'
doctor_unpinned 'host name is only a dot'     'no usable host name' MOCK_SSH_HOST='.'
doctor_unpinned 'two terminal dots'           'no usable host name' MOCK_SSH_HOST='evil.example..'
if grep -Fq 'evil' "$TMP/error"; then fail 'doctor printed a rejected SSH host'; fi
# A route with ProxyJump none is direct; an IPv6 host is bracketed.
: > "$CALLS"
MOCK_SSH_EXTRA='proxyjump none' run doctor
MOCK_SSH_EXTRA=$'proxyjump none\nproxycommand none' run doctor
MOCK_SSH_HOST='fd00::5' run doctor
grep -Fq -- '--connect-to atlantis.local:8088:[fd00::5]:8088 ' "$CALLS" || fail 'IPv6 SSH host not bracketed'
# An absolute name keeps its terminal dot (ssh -G preserves it).
MOCK_SSH_HOST='atlantis.example.' run doctor
grep -Fq -- '--connect-to atlantis.local:8088:atlantis.example.:8088 ' "$CALLS" || fail 'absolute SSH host name not accepted'

doctor_fails 'endpoint only, no proxy'      'infrastructure_proxy_nginx is not running' MOCK_RUNNING='ruby-webrick'
doctor_fails 'proxy without dashboard'      'dashboard is not running' MOCK_RUNNING='infrastructure_proxy_nginx ruby-webrick'
doctor_fails 'nothing running'              'is not running' MOCK_RUNNING=''
# Another workload owns the requested port: our nginx kept 8088, 9090 answers 2xx.
doctor_fails 'port owned by someone else'   'does not publish port 9090' HOWDY_ATLANTIS_HTTP_PORT=9090
doctor_fails 'nginx publishes no port'      'does not publish port 8088' MOCK_BINDING=''
doctor_fails 'port lookup fails'            'could not look up' MOCK_BINDING=fail
# A failed command whose output looks right is still a failure.
doctor_fails 'port lookup fails after printing 8088' 'could not look up' MOCK_PORT_STATUS=1
doctor_fails 'curl times out after the title'        'transfer did not complete (curl status 28, HTTP 200)' MOCK_CURL_STATUS=28
doctor_fails 'port is a prefix match only'  'does not publish port 8088' MOCK_BINDING=0.0.0.0:18088
doctor_fails 'HTTP error'                   'not the Howdy World dashboard (HTTP 502)' MOCK_HTTP=502
doctor_fails 'unrelated 2xx page'           'not the Howdy World dashboard (HTTP 200)' MOCK_BODY='<title>UGOS</title>'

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
local_refused 'remote daemons are refused' MOCK_CURRENT=ssh://atlantis-docker
local_refused 'remote daemons are refused' DOCKER_CONTEXT=atlantis
local_refused 'remote daemons are refused' DOCKER_CONTEXT=alias
local_refused 'remote daemons are refused' DOCKER_CONTEXT=remote
local_refused 'remote daemons are refused' DOCKER_CONTEXT=missing
local_refused 'remote daemons are refused' DOCKER_HOST=ssh://atlantis-docker
local_refused 'remote daemons are refused' DOCKER_HOST=tcp://example:2375
# Both set: refused either way round, whichever one points at Atlantis.
local_refused 'Both DOCKER_HOST and DOCKER_CONTEXT' DOCKER_HOST=tcp://example:2375 DOCKER_CONTEXT=atlantis
local_refused 'Both DOCKER_HOST and DOCKER_CONTEXT' DOCKER_HOST=ssh://atlantis-docker DOCKER_CONTEXT=local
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
local_doctor DOCKER_HOST=ssh://atlantis-docker DOCKER_CONTEXT=alias HOWDY_CI_DOCKER_CONTEXT=local || true
grep -q '|--host unix:///var/run/docker.sock info' "$CALLS" || fail 'bin/doctor ignored explicit local override'
# The complete root preflight uses the same pinned target for every Docker
# query, even with a conflicting remote environment and saved context.
local_doctor DOCKER_HOST=ssh://atlantis-docker DOCKER_CONTEXT=alias \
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

# The Compose plugin must understand the overlay's !override (v2.24.4+) before
# any operation, down included; an unreadable version is refused too.
compose_refused() {
  local why="$1" want="$2" op="$3"; shift 3
  : > "$CALLS"
  if env "$@" "$ROOT_DIR/bin/atlantis" "$op" > "$TMP/out" 2> "$TMP/error"; then fail "$op passed: $why"; fi
  grep -q -- "$want" "$TMP/error" || { cat "$TMP/error" >&2; fail "$op refused for the wrong reason: $why"; }
  if grep -Fq -- "$FIXED" "$CALLS"; then cat "$CALLS" >&2; fail "$op reached Compose: $why"; fi
}
compose_refused 'Compose 2.24.3'          'older than 2.24.4' down MOCK_COMPOSE_VERSION=2.24.3
compose_refused 'Compose 2.23.9'          'older than 2.24.4' up   MOCK_COMPOSE_VERSION=2.23.9
compose_refused 'Compose 1.29.2'          'older than 2.24.4' ps   MOCK_COMPOSE_VERSION=1.29.2
compose_refused 'unreadable version'      'could not read the Docker Compose plugin version' down MOCK_COMPOSE_VERSION=fail
compose_refused 'garbage version'         'could not read the Docker Compose plugin version' down MOCK_COMPOSE_VERSION=dev
for v in 2.24.4 v2.24.4 2.25.0 3.0.0 5.5.0; do
  MOCK_COMPOSE_VERSION="$v" run down || fail "Compose $v refused"
  called "$FIXED down --remove-orphans"
done

printf 'Atlantis Docker wrapper contract passed\n'
