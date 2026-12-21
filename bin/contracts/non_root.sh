#!/usr/bin/env bash
# bin/contracts/non_root.sh
#
# Production images must not run as root (#17). Each endpoint's Dockerfile, and
# the dashboard's, must set a non-root USER in its final stage, or in the named
# stage that stage builds FROM. Semgrep's missing-user rule cannot enforce this:
# it only looks at Dockerfiles with their own CMD or ENTRYPOINT, so an image that
# inherits its CMD (caddy, #144) passed it while running as root.
#
# Exempt: the NGINX proxy. Its master process needs root to bind port 80, and
# nginx.conf drops the workers to the nginx user.

# Prints the USER the final stage runs as (inherited from a named stage it
# builds FROM), or nothing when no stage on that chain sets one. A variable
# such as $APP_UID is printed as written.
final_stage_user() {
  awk '
    { sub(/\r$/, "") }
    /^[[:space:]]*#/ { next }
    toupper($1) == "FROM" {
      n++
      base[n] = $2
      name[n] = (tolower($3) == "as") ? $4 : ""
      next
    }
    toupper($1) == "USER" && n { user[n] = $2 }
    END {
      i = n
      while (i > 0 && user[i] == "") {
        found = 0
        for (j = i - 1; j > 0; j--) {
          if (name[j] != "" && tolower(name[j]) == tolower(base[i])) { found = j; break }
        }
        if (!found) break
        i = found
      }
      if (i > 0) print user[i]
    }
  ' "$1"
}

# Prints a problem for the Dockerfile, or nothing when it runs as non-root.
non_root_problem() {
  local dockerfile="$1" user
  user="$(final_stage_user "$dockerfile")"
  case "${user%%:*}" in
    "") echo "$dockerfile: final stage sets no USER, so the image runs as root" ;;
    root | 0) echo "$dockerfile: final stage runs as root (USER $user)" ;;
  esac
}

contract_run() {
  : "${ROOT_DIR:?ROOT_DIR must be set}"
  local endpoint dockerfile problem
  local dockerfiles=(_dashboard/Dockerfile)

  while IFS= read -r endpoint; do
    [[ -f "$ROOT_DIR/$endpoint/Dockerfile" ]] && dockerfiles+=("$endpoint/Dockerfile")
  done < <(cd "$ROOT_DIR" && discover_endpoints)

  local checked=0 failed=0
  for dockerfile in "${dockerfiles[@]}"; do
    [[ -f "$ROOT_DIR/$dockerfile" ]] || continue
    checked=$((checked + 1))
    problem="$(cd "$ROOT_DIR" && non_root_problem "$dockerfile")"
    if [[ -n "$problem" ]]; then
      contract_error "$problem"
      failed=$((failed + 1))
    fi
  done
  contract_info "$((checked - failed)) of $checked production Dockerfiles run as non-root (proxy exempt)"
}
