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
# such as $APP_UID is printed as written. When the chain reaches a base that
# is a build variable (FROM ${BASE}), prints "?<base>": which stage or image
# that names depends on build arguments the contract does not read.
#
# It reads Dockerfile instructions, not raw lines: a line ending in a
# backslash continues the instruction (joined with nothing in between, as
# Docker does; comment lines inside it are dropped), heredoc bodies opened by
# RUN, COPY or ADD (COPY <<EOF ... EOF) are skipped, and FROM flags such as
# --platform are skipped before the image and stage name.
final_stage_user() {
  awk '
    function finish(line,    w, nw, k, k0, rest, out, hd, strip) {
      nw = split(line, w, /[[:space:]]+/)
      k = (w[1] == "") ? 2 : 1
      k0 = k
      if (toupper(w[k]) == "FROM") {
        k++
        while (k <= nw && w[k] ~ /^--/) k++
        n++
        base[n] = w[k]
        name[n] = (tolower(w[k + 1]) == "as") ? w[k + 2] : ""
      } else if (toupper(w[k]) == "USER" && n) {
        user[n] = w[k + 1]
      }
      # Heredocs opened by this instruction: <<EOF, <<-EOF, <<"EOF", <<'"'"'EOF'"'"'.
      # Only RUN, COPY and ADD take heredocs, and only as their own word: a
      # quoted string such as LABEL x="<<EOF" or RUN echo "<<EOF" opens none.
      nheredoc = 0; hcur = 0
      if (toupper(w[k0]) !~ /^(RUN|COPY|ADD)$/) return
      # Unquote real delimiters (<<"EOF" -> <<EOF) first, then blank every
      # other quoted string.
      rest = line; out = ""
      while (match(rest, /<<-?("[^"]+"|\047[^\047]+\047)/)) {
        hd = substr(rest, RSTART, RLENGTH)
        gsub(/["\047]/, "", hd)
        out = out substr(rest, 1, RSTART - 1) hd
        rest = substr(rest, RSTART + RLENGTH)
      }
      rest = out rest
      gsub(/"[^"]*"/, "\"\"", rest)
      gsub(/\047[^\047]*\047/, "\047\047", rest)
      rest = " " rest
      # As BuildKit reads them: a whole word [fd]<<[-]NAME, where NAME runs
      # to the end of the word (EOF, EOF.txt, end-of-file).
      while (match(rest, /[[:space:]][0-9]*<<-?[^[:space:]<]+/)) {
        hd = substr(rest, RSTART + 1, RLENGTH - 1)
        sub(/^[0-9]*/, "", hd)
        strip = (substr(hd, 3, 1) == "-")
        sub(/^<<-?/, "", hd)
        heredoc[++nheredoc] = hd; hstrip[nheredoc] = strip
        rest = substr(rest, RSTART + RLENGTH)
      }
      hcur = (nheredoc > 0) ? 1 : 0
    }
    { sub(/\r$/, "") }
    hcur {
      body = $0
      if (hstrip[hcur]) sub(/^\t+/, "", body)
      if (body == heredoc[hcur]) hcur = (hcur < nheredoc) ? hcur + 1 : 0
      next
    }
    /^[[:space:]]*#/ { next }
    {
      line = $0
      # A line continues when it ends in a backslash that is not itself
      # escaped: RUN echo \\ ends the instruction, as Docker reads it.
      if (line ~ /(^|[^\\])\\[[:space:]]*$/) {
        sub(/\\[[:space:]]*$/, "", line)
        # Docker drops the backslash and newline and adds nothing, so
        # USER ro\ + ot reads as USER root.
        pending = pending line
        next
      }
      line = pending line
      pending = ""
      if (line !~ /^[[:space:]]*$/) finish(line)
    }
    END {
      if (pending != "") finish(pending)
      i = n
      while (i > 0 && user[i] == "") {
        if (base[i] ~ /\$/) { print "?" base[i]; exit }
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
  local dockerfile="$1" user uid
  user="$(final_stage_user "$dockerfile")"
  uid="${user%%:*}"
  # Any all-zero UID (00, 0000) is root: the runtime parses it as 0.
  [[ "$uid" =~ ^0+$ ]] && uid=0
  case "$uid" in
    "") echo "$dockerfile: final stage sets no USER, so the image runs as root" ;;
    root | 0) echo "$dockerfile: final stage runs as root (USER $user)" ;;
    "?"*) echo "$dockerfile: final stage sets no USER and builds FROM ${user#?}, a build variable the contract cannot resolve; set USER in the final stage" ;;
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
