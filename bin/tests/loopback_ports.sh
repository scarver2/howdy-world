#!/usr/bin/env bash
# bin/tests/loopback_ports.sh
# Cases for bin/contracts/loopback_ports.sh (no Docker needed): which ports
# forms pass, which fail, the root compose.atlantis.yml exception, and that
# .yaml compose files are checked too.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
# shellcheck source=bin/contracts/loopback_ports.sh
source "$ROOT/bin/contracts/loopback_ports.sh"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
fails=0

pass() { printf 'PASS  %s\n' "$1"; }
fail() { printf 'FAIL  %s\n' "$1"; fails=$((fails + 1)); }

# expect_error <yes|no> <file> <name>: whether contract_run reported <file>.
expect_error() {
  local reported=no
  if grep -q "^$2:" <<<"$errors"; then reported=yes; fi
  if [[ "$reported" == "$1" ]]; then pass "$3"; else fail "$3"; fi
}

check() {
  local want="$1" name="$2" got
  printf '%b\n' "$3" >"$TMP/compose.yml"
  got=reject
  if [[ -z "$(non_loopback_ports "$TMP/compose.yml")" ]]; then got=accept; fi
  if [[ "$got" == "$want" ]]; then pass "$(printf '%-6s %s' "$want" "$name")"; else fail "expected $want, got $got: $name"; fi
}

echo "[loopback_ports contract cases]"

S='services:\n  app:\n    image: x\n'
check accept "block list on 127.0.0.1"         "${S}"'    ports:\n      - "127.0.0.1:3000:3000"'
check accept "unquoted, range and protocol"    "${S}"'    ports:\n      - 127.0.0.1:3000-3001:3000-3001/tcp'
check accept "dynamic loopback host port"      "${S}"'    ports:\n      - "127.0.0.1::8080"'
check accept "inline list on 127.0.0.1"        "${S}"'    ports: ["127.0.0.1:3000:3000", '"'"'127.0.0.1:80:80'"'"']'
check accept "empty inline list"               "${S}"'    ports: []'
check accept "commented-out ports"             "${S}"'    # ports:\n    #   - "3000:3000"'
check accept "ports ends at the next key"      "${S}"'    ports:\n      - "127.0.0.1:3000:3000"\n    environment:\n      - "A=3000:3000"'
check reject "block list, bare port"           "${S}"'    ports:\n      - "3000:3000"'
check reject "block list, 0.0.0.0"             "${S}"'    ports:\n      - "0.0.0.0:3000:3000"'
check reject "block list, container port only" "${S}"'    ports:\n      - "3000"'
check reject "inline list, bare port"          "${S}"'    ports: ["3000:3000"]'
check reject "inline list, one bad of two"     "${S}"'    ports: ["127.0.0.1:80:80", "3000:3000"]'
check reject "inline list, unquoted bare"      "${S}"'    ports: [3000:3000]'
check reject "inline mapping"                  "${S}"'    ports: [{target: 3000, published: 3000}]'
check reject "multi-line flow list"            "${S}"'    ports: [\n      "3000:3000"]'
check reject "YAML alias"                      "${S}"'    ports: *app_ports'
check reject "long syntax item"                "${S}"'    ports:\n      - target: 3000\n        published: 3000'
check reject "long syntax flow item"           "${S}"'    ports:\n      - {target: 3000, published: 3000}'
check reject "!override bare port"             "${S}"'    ports: !override\n      - "3000:3000"'
check reject "quoted \"ports\" key, bare port"      "${S}"'    "ports": ["3000:3000"]'
check reject "single-quoted key, bare port"       "${S}"'    '"'"'ports'"'"': ["3000:3000"]'
check reject "space before the colon"             "${S}"'    ports : ["3000:3000"]'
check reject "flow-style service map, bare port"  'services: {web: {image: nginx, ports: ["3000:3000"]}}'
check reject "flow map, quoted key, bare port"    '{"services": {"web": {"ports": ["3000:3000"]}}}'
check reject "alias to an anchored bare list"     'x-ports: &p ["3000:3000"]\nservices:\n  app:\n    ports: *p'
check reject "anchored map merged into a service" 'x-base: &b\n  ports: ["3000:3000"]\nservices:\n  app:\n    <<: *b'
check reject "entry that is an alias"             'x-port: &p "127.0.0.1:3000:3000"\nservices:\n  app:\n    ports: [*p]'
check reject "long syntax with host_ip 0.0.0.0"   "${S}"'    ports:\n      - target: 3000\n        host_ip: 0.0.0.0'
check reject "integer port"                       "${S}"'    ports: [3000]'
check reject "ports as a mapping"                 "${S}"'    ports: {web: "3000:3000"}'
check reject "file that does not parse"           "${S}"'    ports: ["3000:3000"\n  bad: ]'
check reject "alias key resolving to ports, bare"  'x-port-key: &pk ports\nservices:\n  app:\n    image: nginx\n    *pk : ["3000:3000"]'
check reject "complex (non-string) mapping key"   "${S}"'    ? [ports]\n    : ["3000:3000"]'
check reject "top-level include"                  'include:\n  - other/compose.yml\nservices:\n  app:\n    image: x'
check reject "extends.file"                       "${S}"'    extends:\n      file: other/compose.yml\n      service: web'
check reject "extends through an alias with file" 'x-ext: &e {file: other.yml, service: web}\nservices:\n  app:\n    extends: *e'
check reject "extends.file through a merge key"   'x-external: &external {file: other.yml}\nservices:\n  app:\n    extends: {<<: *external, service: web}'
check reject "same-file extends through a merge"  'x-base: &b {service: base}\nservices:\n  app:\n    extends: {<<: *b}'
check reject "include through a top-level merge"  'x-inc: &i {include: [other/compose.yml]}\n<<: *i\nservices:\n  app:\n    image: x'
check accept "!override on 127.0.0.1"          "${S}"'    ports: !override\n      - "127.0.0.1:3000:3000"'
check accept "!reset []"                      "${S}"'    ports: !reset []'
check accept "quoted \"ports\" key on 127.0.0.1"     "${S}"'    "ports": ["127.0.0.1:3000:3000"]'
check accept "flow-style service map, loopback"   'services: {web: {image: nginx, ports: ["127.0.0.1:3000:3000"]}}'
check accept "multi-line flow list, loopback"     "${S}"'    ports: [\n      "127.0.0.1:3000:3000",\n      "127.0.0.1:80:80"]'
check accept "long syntax with host_ip 127.0.0.1" "${S}"'    ports:\n      - target: 3000\n        published: 3000\n        host_ip: 127.0.0.1'
check accept "!reset with no value"               "${S}"'    ports: !reset'
check accept "environment value mentioning ports" "${S}"'    environment:\n      PORTS: "3000:3000"'
check accept "alias key resolving to ports, loopback" 'x-port-key: &pk ports\nservices:\n  app:\n    image: nginx\n    *pk : ["127.0.0.1:3000:3000"]'
check accept "extends a service in the same file" "${S}"'    extends: base\n    ports: ["127.0.0.1:3000:3000"]'
check accept "extends mapping without file"       "${S}"'    extends: {service: base}'
check accept "merge key inside a service"         'x-env: &env {environment: {A: "1"}}\nservices:\n  app:\n    <<: *env\n    image: x'

# The exception covers the root Atlantis overlay only, and discovery reads
# .yaml as well as .yml.
repo="$TMP/repo"
mkdir -p "$repo/sub"
bad='services:\n  app:\n    ports:\n      - "3000:3000"\n'
printf '%b' "$bad" >"$repo/compose.atlantis.yml"
printf '%b' "$bad" >"$repo/sub/compose.atlantis.yml"
printf '%b' "$bad" >"$repo/sub/compose.yaml"
printf '%b' 'services:\n  app:\n    ports:\n      - "127.0.0.1:3000:3000"\n' >"$repo/compose.yml"
printf '%b' 'services:\n  app:\n    ports: ["127.0.0.1:1:1"]\n' >"$repo/sub/compose.gone.yml"
git -C "$repo" init -q && git -C "$repo" add -A
# Tracked but missing from the working tree: must be reported, not counted as passing.
rm "$repo/sub/compose.gone.yml"
errors="$(
  contract_error() { echo "$1"; }
  contract_info() { :; }
  ROOT_DIR="$repo" contract_run
)"
expect_error no compose.atlantis.yml "root compose.atlantis.yml is exempt"
expect_error yes sub/compose.atlantis.yml "a nested compose.atlantis.yml is not exempt"
expect_error yes sub/compose.yaml ".yaml compose files are checked"
expect_error no compose.yml "loopback compose.yml passes"
expect_error yes sub/compose.gone.yml "a tracked file that cannot be read is reported"

# Discovery failures are reported, and differ from a tracked file that is missing.
run_contract_in() {
  (
    contract_error() { echo "$1"; }
    contract_info() { :; }
    ROOT_DIR="$1" contract_run
  )
}
expect_message() {
  if grep -q "$2" <<<"$3"; then pass "$1"; else fail "$1 (got: ${3:-nothing})"; fi
}
mkdir -p "$TMP/not-a-repo"
expect_message "a failed listing is reported, not counted as success" "could not list tracked compose files" "$(run_contract_in "$TMP/not-a-repo")"
git init -q "$TMP/empty-repo"
expect_message "a listing with no compose files is reported" "found no tracked compose files" "$(run_contract_in "$TMP/empty-repo")"
expect_message "a missing tracked file says so, not a listing failure" "^sub/compose.gone.yml:.*could not be" "$errors"

if ((fails)); then
  echo "loopback_ports contract cases: $fails failed"
  exit 1
fi
echo "loopback_ports contract cases: all passed"
