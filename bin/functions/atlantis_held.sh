#!/usr/bin/env bash
# bin/functions/atlantis_held.sh
# The endpoints held back from Atlantis are the one-line entries in
# compose.atlantis.yml. bin/atlantis and bin/ci both read them from here.

# Print the held services, one per line. Fail if the file is unreadable or has a
# profile written any other way, so a hold can't be missed because of its layout.
atlantis_held_services() {
  awk '
    /^[[:space:]]*#/ { next }
    /^  [a-z0-9][a-z0-9_-]*: \{profiles: \[atlantis-held\]\}$/ { sub(/^ +/, ""); sub(/:.*/, ""); print; next }
    /profiles|atlantis-held/ { bad = 1 }
    END { exit bad }
  ' "$1"
}

# Add a held entry in alphabetical place, so parallel endpoint PRs rarely conflict.
atlantis_hold_endpoint() {
  local endpoint="$1" file="$2" tmp
  tmp="$(mktemp)"
  LC_ALL=C awk -v name="$endpoint" '
    function add() { print "  " name ": {profiles: [atlantis-held]}"; added = 1 }
    /: \{profiles: \[atlantis-held\]\}$/ {
      held = $1; sub(/:$/, "", held)
      if (held == name) added = 1
      if (!added && held > name) add()
    }
    { print }
    END { if (!added) add() }
  ' "$file" > "$tmp"
  cat "$tmp" > "$file"
  rm -f "$tmp"
}
