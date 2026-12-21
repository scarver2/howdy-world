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
# backslash (or the "# escape=" character) continues the instruction (joined with nothing in between, as
# Docker does; comment lines inside it are dropped), heredoc bodies opened by
# RUN, COPY or ADD (COPY <<EOF ... EOF) are skipped, and FROM flags such as
# --platform are skipped before the image and stage name.
final_stage_user() {
  awk '
    # Words are read as BuildKit reads them. A word ends at whitespace outside
    # quotes, and esc (backslash, or the "# escape=" character) escapes the
    # next character. Returns the index just past the word that starts at i.
    function wordend(line, i,    L, c, q) {
      L = length(line); q = ""
      while (i <= L) {
        c = substr(line, i, 1)
        if (q == "\047") { if (c == "\047") q = ""; i++; continue }
        if (q == "\"") { if (c == esc) i++; else if (c == "\"") q = ""; i++; continue }
        if (c ~ /[[:space:]]/) break
        if (c == "\047" || c == "\"") q = c
        else if (c == esc) i++
        i++
      }
      return i
    }
    # Shell-style unquoting of a heredoc name. Inside double quotes esc
    # escapes only a double quote, a dollar sign or esc itself; before any
    # other character (a backtick, say) it is kept.
    function unquote(w,    L, i, c, out, k) {
      L = length(w); out = ""; i = 1
      while (i <= L) {
        c = substr(w, i, 1)
        if (c == "\047") {
          k = index(substr(w, i + 1), "\047")
          if (!k) return out substr(w, i + 1)
          out = out substr(w, i + 1, k - 1); i += k + 1; continue
        }
        if (c == "\"") {
          i++
          while (i <= L && substr(w, i, 1) != "\"") {
            if (substr(w, i, 1) == esc && i < L && index("$\"" esc, substr(w, i + 1, 1))) i++
            out = out substr(w, i, 1); i++
          }
          i++; continue
        }
        if (c == esc && i < L) { out = out substr(w, i + 1, 1); i += 2; continue }
        out = out c; i++
      }
      return out
    }
    # Records the heredocs a RUN, COPY or ADD line opens. A heredoc is a whole
    # word [fd]<<[-]NAME with no further "<" anywhere in the raw word (quoted
    # parts included), and NAME is unquoted, so <<EOF, <<"EOF",
    # <<'"'"'EOF TXT'"'"', <<\EOF and <<EOF.txt all work. A "<<" inside a
    # quoted string (RUN echo "<<EOF") opens nothing.
    function scan_heredocs(line,    L, i, j, e, strip, name) {
      L = length(line); i = 1
      while (i <= L) {
        if (substr(line, i, 1) ~ /[[:space:]]/) { i++; continue }
        e = wordend(line, i)
        j = i
        while (j < e && substr(line, j, 1) ~ /[0-9]/) j++
        if (substr(line, j, 2) == "<<" && j + 2 < e && index(substr(line, j + 2, e - j - 2), "<") == 0) {
          j += 2; strip = 0
          if (substr(line, j, 1) == "-") { strip = 1; j++ }
          name = unquote(substr(line, j, e - j))
          if (name != "") { heredoc[++nheredoc] = name; hstrip[nheredoc] = strip }
        }
        i = e
      }
    }
    function finish(line,    w, nw, k, k0) {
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
      # Heredocs opened by this instruction. Only RUN, COPY and ADD take them.
      nheredoc = 0; hcur = 0
      if (toupper(w[k0]) !~ /^(RUN|COPY|ADD)$/) return
      scan_heredocs(line)
      hcur = (nheredoc > 0) ? 1 : 0
    }
    BEGIN { esc = "\\"; directives = 1 }
    { sub(/\r$/, "") }
    # Parser directives come first, before any other line. "# escape=`"
    # changes the character that continues a line and escapes in words.
    directives {
      if ($0 ~ /^#[[:space:]]*[A-Za-z][A-Za-z0-9]*[[:space:]]*=/) {
        d = $0; sub(/^#[[:space:]]*/, "", d)
        key = tolower(d); sub(/[[:space:]]*=.*$/, "", key)
        if (key == "escape") {
          v = d; sub(/^[^=]*=[[:space:]]*/, "", v); sub(/[[:space:]]*$/, "", v)
          if (v == "`" || v == "\\") esc = v
        }
        next
      }
      directives = 0
    }
    hcur {
      body = $0
      if (hstrip[hcur]) sub(/^\t+/, "", body)
      if (body == heredoc[hcur]) hcur = (hcur < nheredoc) ? hcur + 1 : 0
      next
    }
    /^[[:space:]]*#/ { next }
    {
      line = $0
      # A line continues when it ends in the escape character (a backslash
      # unless "# escape=" says otherwise) that is not itself escaped:
      # RUN echo \\ ends the instruction, as Docker reads it.
      E = (esc == "\\") ? "\\\\" : esc
      if (line ~ ("(^|[^" E "])" E "[[:space:]]*$")) {
        sub(E "[[:space:]]*$", "", line)
        # Docker drops the escape character and newline and adds nothing, so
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
