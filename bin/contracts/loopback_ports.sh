#!/usr/bin/env bash
# bin/contracts/loopback_ports.sh
#
# Compose files publish ports on 127.0.0.1 only (#18), so a dev or standalone
# run on a laptop is not reachable from the rest of the network. The one
# exception is the root compose.atlantis.yml: the shared Atlantis host is
# meant to be reached over the LAN.
#
# Accepted forms are short-syntax strings bound to 127.0.0.1, written as a
# block list or a one-line flow list:
#   ports:
#     - "127.0.0.1:3000:3000"
#   ports: ["127.0.0.1:3000:3000"]
# The Compose !override and !reset tags are read through. Anything else
# under ports: (long syntax, aliases, multi-line flow lists)
# fails closed as unsupported, so a formatting change cannot slip a port past
# the check.

# Prints "<line>: <problem>" for each ports entry in a compose file that is not
# bound to 127.0.0.1, or that uses a form this check does not read.
non_loopback_ports() {
  awk '
    function unquote(s) {
      gsub(/^[[:space:]]+|[[:space:]]+$/, "", s)
      gsub(/^["\047]|["\047]$/, "", s)
      return s
    }
    function check(entry) {
      entry = unquote(entry)
      if (entry == "") return
      if (entry ~ /^127\.0\.0\.1:[^:]*:[^:]+$/) return
      if (entry ~ /^\{/) {
        print NR ": " entry " is long syntax, which this check does not read; use \"127.0.0.1:<host>:<container>\""
      } else {
        print NR ": " entry " is not bound to 127.0.0.1; use \"127.0.0.1:<host>:<container>\""
      }
    }
    { sub(/\r$/, "") }
    /^[[:space:]]*#/ { next }
    match($0, /^[[:space:]]*ports:/) {
      indent = index($0, "p") - 1
      rest = substr($0, RLENGTH + 1)
      sub(/[[:space:]]+#.*$/, "", rest)
      gsub(/^[[:space:]]+|[[:space:]]+$/, "", rest)
      in_ports = 0
      # Compose merge tags: !override keeps the list below, !reset clears it.
      if (rest ~ /^!(override|reset)([[:space:]]|$)/) sub(/^![a-z]+[[:space:]]*/, "", rest)
      if (rest == "") { in_ports = 1; next }
      if (rest ~ /^\[.*\]$/) {
        inner = substr(rest, 2, length(rest) - 2)
        if (inner ~ /[{}\[\]]/) {
          print NR ": ports: " rest " holds mappings or nested lists, which this check does not read; use \"127.0.0.1:<host>:<container>\" strings"
          next
        }
        k = split(inner, items, ",")
        for (x = 1; x <= k; x++) check(items[x])
        next
      }
      print NR ": ports: " rest " is a form this check does not read; use a list of \"127.0.0.1:<host>:<container>\" strings"
      next
    }
    in_ports {
      if ($0 ~ /^[[:space:]]*$/) next
      lead = match($0, /[^[:space:]]/) - 1
      if (lead <= indent && $0 !~ /^[[:space:]]*-/) { in_ports = 0; next }
      if ($0 ~ /^[[:space:]]*-/) {
        if (lead < indent) { in_ports = 0; next }
        item_indent = lead
        entry = $0
        sub(/^[[:space:]]*-[[:space:]]*/, "", entry)
        sub(/[[:space:]]+#.*$/, "", entry)
        if (entry == "" || entry ~ /^[A-Za-z_]+:([[:space:]]|$)/) {
          print NR ": " entry " is long syntax, which this check does not read; use \"127.0.0.1:<host>:<container>\""
          next
        }
        check(entry)
      }
      # Other deeper lines continue a long-syntax item, already reported.
    }
  ' "$1"
}

# True for the one compose file allowed to publish on every interface.
loopback_exempt() {
  [[ "$1" == "compose.atlantis.yml" || "$1" == "compose.atlantis.yaml" ]]
}

contract_run() {
  : "${ROOT_DIR:?ROOT_DIR must be set}"
  local file problem problems checked=0 failed=0
  while IFS= read -r file; do
    loopback_exempt "$file" && continue
    checked=$((checked + 1))
    problems="$(non_loopback_ports "$ROOT_DIR/$file")"
    [[ -z "$problems" ]] && continue
    failed=$((failed + 1))
    while IFS= read -r problem; do
      contract_error "$file:$problem"
    done <<<"$problems"
  done < <(cd "$ROOT_DIR" && git ls-files '*compose*.yml' '*compose*.yaml')
  contract_info "$((checked - failed)) of $checked compose files publish on 127.0.0.1 only (compose.atlantis.yml exempt)"
}
