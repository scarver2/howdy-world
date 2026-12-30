#!/usr/bin/env bash
# bin/tests/scaffold.sh
# Run bin/scaffold in a throwaway repository with a mock Docker CLI. It must never
# call Docker, and what it generates must refuse a remote daemon, publish on
# loopback only, start the proxy without the endpoint, and be held from Atlantis.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
fail() { echo "FAIL  scaffold: $*" >&2; exit 1; }

mkdir -p "$TMP/bin" "$TMP/dockercfg"
export CALLS="$TMP/calls" DOCKER_CONFIG="$TMP/dockercfg" PATH="$TMP/bin:$PATH"
unset DOCKER_HOST DOCKER_CONTEXT HOWDY_CI_DOCKER_CONTEXT COMPOSE_PROJECT_NAME COMPOSE_ENV_FILES COMPOSE_FILE
cat > "$TMP/bin/docker" <<'MOCK'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "$CALLS"
case "$*" in
  'context show') echo "${MOCK_CONTEXT:-atlantis}" ;;
  'context inspect local '*) echo unix:///tmp/docker.sock ;;
  'context inspect atlantis '*) echo ssh://atlantis-docker ;;
esac
MOCK
chmod +x "$TMP/bin/docker"

repo="$TMP/repo"
mkdir -p "$repo/_infrastructure/proxy"
cp -R "$ROOT/bin" "$ROOT/compose.yml" "$ROOT/compose.atlantis.yml" "$repo/"
cp -R "$ROOT/_infrastructure/proxy/nginx" "$repo/_infrastructure/proxy/"
# No caller Git setting or hook may reach the throwaway repository.
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
git init -q -b master "$repo"
git -C "$repo" add -A
git -C "$repo" -c user.name=test -c user.email=test@example.invalid commit -qm base
git clone -q --bare "$repo" "$TMP/origin.git"
git -C "$repo" remote add origin "$TMP/origin.git"

# The saved context is remote, as it can be on a real workstation.
: > "$CALLS"
DOCKER_HOST=tcp://atlantis.invalid:2375 DOCKER_CONTEXT=atlantis MOCK_CONTEXT=atlantis \
  "$repo/bin/scaffold" go-gin 3000 <<<n > "$TMP/out" 2>&1 || { cat "$TMP/out" >&2; fail 'did not finish'; }
[[ ! -s "$CALLS" ]] || { cat "$CALLS" >&2; fail 'called Docker'; }

grep -Fqx '  go-gin: {profiles: [atlantis-held]}' "$repo/compose.atlantis.yml" || fail 'new endpoint is not held from Atlantis'
source "$ROOT/bin/functions/atlantis_held.sh"
atlantis_held_services "$repo/compose.atlantis.yml" > "$TMP/held" || fail 'held list is unreadable'
LC_ALL=C sort -c "$TMP/held" || fail 'held list is not alphabetical'
atlantis_hold_endpoint go-gin "$repo/compose.atlantis.yml"
[[ "$(atlantis_held_services "$repo/compose.atlantis.yml")" == "$(cat "$TMP/held")" ]] || fail 'holding twice changed the list'
# Only added lines, so parallel endpoint PRs do not all move the same services.
[[ -z "$(git -C "$repo" diff compose.yml compose.atlantis.yml | grep '^-[^-]')" ]] || fail 'rewrote existing Compose lines'

conf="$repo/_infrastructure/proxy/nginx/conf.d/go-gin.conf"
grep -Fq 'set $upstream_go_gin go-gin;' "$conf" || fail 'nginx upstream is not a variable'
grep -Fq 'proxy_pass http://$upstream_go_gin:3000;' "$conf" || fail 'nginx does not use the variable upstream'
if grep -rq '__[A-Z]*__' "$repo/go-gin" "$conf"; then fail 'a placeholder was left behind'; fi

source "$ROOT/bin/contracts/loopback_ports.sh"
for file in compose.yml compose.dev.yml; do
  grep -q '127\.0\.0\.1:' "$repo/go-gin/$file" || fail "$file publishes no loopback port"
  [[ -z "$(non_loopback_ports "$repo/go-gin/$file")" ]] || fail "$file publishes beyond loopback"
done

# Every generated script that uses Docker: refused on a remote daemon before any
# call to it, and pinned to the local socket otherwise.
entries=(build up run test logs down start stop restart)
for remote in MOCK_CONTEXT=atlantis DOCKER_CONTEXT=atlantis DOCKER_HOST=ssh://atlantis-docker DOCKER_HOST=tcp://example:2375; do
  for entry in "${entries[@]}"; do
    : > "$CALLS"
    if env "$remote" "$repo/go-gin/bin/$entry" > "$TMP/out" 2>&1; then fail "bin/$entry accepted $remote"; fi
    grep -Fq 'remote daemons are refused' "$TMP/out" || { cat "$TMP/out" >&2; fail "bin/$entry: wrong reason for $remote"; }
    if grep -v '^context ' "$CALLS"; then fail "bin/$entry reached Docker with $remote"; fi
  done
done
for entry in "${entries[@]}"; do
  : > "$CALLS"
  MOCK_CONTEXT=local "$repo/go-gin/bin/$entry" > "$TMP/out" 2>&1 || { cat "$TMP/out" >&2; fail "bin/$entry refused a local daemon"; }
  grep -q '^--host unix:///tmp/docker.sock compose -f compose' "$CALLS" || fail "bin/$entry did not call Compose"
  if grep -v -e '^context ' -e '^--host unix:///tmp/docker.sock compose ' "$CALLS"; then fail "bin/$entry did not pin the local socket"; fi
done

echo 'PASS  scaffold never calls Docker; generated endpoint is local-only and held (mock CLI)'
