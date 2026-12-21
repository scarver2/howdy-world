#!/usr/bin/env bash
# bin/contracts/loopback_ports.sh
#
# Compose files publish ports on 127.0.0.1 only (#18), so a dev or standalone
# run on a laptop is not reachable from the rest of the network. The one
# exception is compose.atlantis.yml: the shared Atlantis host is meant to be
# reached over the LAN.

# Prints "<line>: <entry>" for each short-syntax ports entry in a compose file
# that is not bound to 127.0.0.1.
non_loopback_ports() {
  awk '
    { sub(/\r$/, "") }
    /^[[:space:]]*#/ { next }
    match($0, /^[[:space:]]*ports:[[:space:]]*(#.*)?$/) {
      in_ports = 1; indent = index($0, "p") - 1; next
    }
    in_ports {
      if ($0 ~ /^[[:space:]]*$/) next
      lead = match($0, /[^[:space:]]/) - 1
      if ($0 !~ /^[[:space:]]*-/ && lead <= indent) { in_ports = 0; next }
      if ($0 ~ /^[[:space:]]*-/) {
        entry = $0
        sub(/^[[:space:]]*-[[:space:]]*/, "", entry)
        sub(/[[:space:]]*#.*$/, "", entry)
        gsub(/["\047]/, "", entry)
        if (entry !~ /^127\.0\.0\.1:/) print NR ": " entry
      }
    }
  ' "$1"
}

contract_run() {
  : "${ROOT_DIR:?ROOT_DIR must be set}"
  local file problem problems checked=0 failed=0
  while IFS= read -r file; do
    [[ "$file" == "compose.atlantis.yml" ]] && continue
    checked=$((checked + 1))
    problems="$(non_loopback_ports "$ROOT_DIR/$file")"
    [[ -z "$problems" ]] && continue
    failed=$((failed + 1))
    while IFS= read -r problem; do
      contract_error "$file:$problem is not bound to 127.0.0.1 (use \"127.0.0.1:<host>:<container>\")"
    done <<<"$problems"
  done < <(cd "$ROOT_DIR" && git ls-files '*compose*.yml')
  contract_info "$((checked - failed)) of $checked compose files publish on 127.0.0.1 only (compose.atlantis.yml exempt)"
}
