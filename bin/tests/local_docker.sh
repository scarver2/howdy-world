#!/usr/bin/env bash
# bin/tests/local_docker.sh
# Exercise CI Docker selection using a mock CLI only.

set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
source "$ROOT/bin/functions/local_docker.sh"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
mkdir -p "$TMP/bin"
export CALLS="$TMP/calls"
cat > "$TMP/bin/docker" <<'MOCK'
#!/usr/bin/env bash
set -euo pipefail
[[ -z "${DOCKER_CONTEXT:-}${DOCKER_HOST:-}${DOCKER_TLS_VERIFY:-}${DOCKER_CERT_PATH:-}${BUILDX_BUILDER:-}" ]] || exit 9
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
  '--host unix:///tmp/docker.sock '*) exit 0 ;;
  *) exit 10 ;;
esac
MOCK
chmod +x "$TMP/bin/docker"
export PATH="$TMP/bin:$PATH" DOCKER_CONTEXT=atlantis DOCKER_HOST=ssh://atlantis-docker
export DOCKER_TLS_VERIFY=1 DOCKER_CERT_PATH=/tmp/cert BUILDX_BUILDER=atlantis
unset HOWDY_CI_DOCKER_CONTEXT
endpoint="$(ci_local_docker_endpoint)"
[[ "$endpoint" == unix:///tmp/docker.sock ]]
ci_local_docker "$endpoint" image inspect nginx:test
ci_local_docker "$endpoint" run --rm --network none nginx:test nginx -t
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
