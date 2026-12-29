#!/usr/bin/env bash
# bin/tests/scaffold.sh
# The real scaffold must write only source files and never contact Docker.
set -euo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
mkdir -p "$tmp/bin/templates/generic" "$tmp/_infrastructure/proxy/nginx/conf.d" "$tmp/tools"
cp "$root/bin/scaffold" "$tmp/bin/scaffold"
cp "$root/bin/templates/nginx_endpoint.conf" "$tmp/bin/templates/nginx_endpoint.conf"
printf '%s\n' '__ENDPOINT__' > "$tmp/bin/templates/generic/README.md"
cat > "$tmp/bin/_lib.sh" <<'STUB'
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"
banner() { :; }
abort() { echo "$*" >&2; exit 1; }
ensure_root_context() { :; }
ensure_clean_working_tree() { :; }
ensure_master_up_to_date() { :; }
git_current_branch() { echo master; }
confirm() { return 1; }
STUB
cat > "$tmp/tools/git" <<'STUB'
#!/usr/bin/env bash
case "$1" in
  show-ref) exit 1 ;;
  checkout|status) exit 0 ;;
  *) exit 97 ;;
esac
STUB
cat > "$tmp/tools/docker" <<'STUB'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "$DOCKER_CALL_LOG"
exit 98
STUB
chmod +x "$tmp/tools/git" "$tmp/tools/docker"
export DOCKER_CALL_LOG="$tmp/docker.calls"
export PATH="$tmp/tools:$PATH"
export DOCKER_HOST="tcp://atlantis.invalid:2375" DOCKER_CONTEXT="atlantis"
bash "$tmp/bin/scaffold" mock-endpoint 3000
test -f "$tmp/_infrastructure/proxy/nginx/conf.d/mock-endpoint.conf"
test -f "$tmp/mock-endpoint/README.md"
test ! -e "$DOCKER_CALL_LOG" || { echo "Scaffold invoked Docker:" >&2; cat "$DOCKER_CALL_LOG" >&2; exit 1; }
echo "Scaffold source-only regression passed"
