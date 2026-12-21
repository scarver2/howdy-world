#!/usr/bin/env bash
# bin/tests/non_root.sh
#
# Cases for bin/contracts/non_root.sh: each writes a small Dockerfile and
# asserts the check accepts or rejects it. No Docker needed; run by bin/ci.

set -uo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
# shellcheck source=bin/contracts/non_root.sh
source "$ROOT/bin/contracts/non_root.sh"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
fails=0

# check <accept|reject> <name> <Dockerfile body>
check() {
  local want="$1" name="$2" got problem
  printf '%b\n' "$3" >"$TMP/Dockerfile"
  problem="$(non_root_problem "$TMP/Dockerfile")"
  [[ -z "$problem" ]] && got=accept || got=reject
  if [[ "$got" == "$want" ]]; then
    printf 'PASS  %-6s %s\n' "$want" "$name"
  else
    printf 'FAIL  expected %s, got %s: %s\n' "$want" "$got" "$name"
    fails=$((fails + 1))
  fi
}

echo "[non_root contract cases]"

check accept "USER app"                             'FROM alpine:3.20.10\nUSER app\nCMD ["sh"]'
check accept "lowercase instruction"                'from alpine:3.20.10\nuser app'
check accept "numeric uid:gid"                      'FROM alpine:3.20.10\nUSER 10001:10001'
check accept "variable (dotnet \$APP_UID)"          'FROM mcr.microsoft.com/dotnet/aspnet:10.0\nUSER $APP_UID'
check accept "USER set in the named stage it uses"  'FROM debian:bookworm-slim AS base\nUSER app\nFROM base\nCMD ["app"]'
check accept "two-level stage chain"                'FROM alpine AS a\nUSER app\nFROM a AS b\nFROM b'
check accept "last USER wins"                       'FROM alpine\nUSER root\nRUN apk add x\nUSER app'
check accept "FROM flag on the named stage"          'FROM --platform=linux/amd64 alpine:3.20.10 AS base\nUSER 10001\nFROM base'
check accept "FROM flag on the final stage"         'FROM alpine AS base\nUSER app\nFROM --platform=$BUILDPLATFORM base'
check accept "USER continued onto the next line"    'FROM alpine\nUSER \\\n  app'
check accept "USER after a heredoc"                 'FROM alpine\nCOPY <<EOF /note\nhello\nEOF\nUSER app'
check accept "USER after a RUN heredoc"             'FROM alpine\nRUN <<EOT sh\necho hi\nEOT\nUSER app'
check accept "USER after a quoted-delimiter heredoc" 'FROM alpine\nCOPY <<"EOF" /note\nUSER root\nEOF\nUSER app'
check accept "USER app split mid-word"              'FROM alpine\nUSER ap\\\np'
check accept "USER after a dotted heredoc delimiter" 'FROM alpine\nCOPY <<EOF.txt /note\nUSER root\nEOF.txt\nUSER app'
check accept "fd-prefixed RUN heredoc"              'FROM alpine\nRUN 3<<EOT cat <&3\nUSER root\nEOT\nUSER app'
check accept "USER after an escaped delimiter"       'FROM alpine\nCOPY <<\\EOF /note\nUSER root\nEOF\nUSER app'
check accept "USER after a spaced quoted delimiter" 'FROM alpine\nCOPY <<'"'"'EOF TXT'"'"' /note\nUSER root\nEOF TXT\nUSER app'
check accept "USER after a quoted name with a < and space" 'FROM alpine\nRUN echo <<'"'"'# <TXT'"'"'\n#\nUSER app'
check accept "USER after an escaped-backtick name"  'FROM alpine\nCOPY <<"E\\`OF" /note\nhello\nE\\`OF\nUSER app'
check accept "escape=\` continued USER"           '# escape=`\nFROM alpine\nUSER `\napp'
check accept "escape=\` leaves backslash alone"   '# escape=`\nFROM alpine\nRUN dir c:\\\nUSER app'
check accept "USER 010 (uid 10)"                    'FROM alpine\nUSER 010'

check reject "no USER"                              'FROM caddy:2.11.9-alpine\nCOPY Caddyfile /etc/caddy/'
check reject "USER root"                            'FROM alpine\nUSER root'
check reject "USER 0"                               'FROM alpine\nUSER 0'
check reject "USER 0:0"                             'FROM alpine\nUSER 0:0'
check reject "USER root:root"                       'FROM alpine\nUSER root:root'
check reject "last USER is root"                    'FROM alpine\nUSER app\nUSER root'
check reject "USER only in the build stage"         'FROM rust:1.93.1-slim AS build\nUSER app\nFROM alpine:3.20.10\nCOPY --from=build /x /x'
check reject "commented-out USER"                   'FROM alpine\n# USER app'
check reject "final stage overrides its base with root" 'FROM alpine\nFROM alpine AS late\nUSER app\nFROM late AS x\nUSER root'
check reject "USER root after a quoted name with a <"  'FROM alpine:3.20.10\nUSER 10001\nRUN echo <<'"'"'# <TXT'"'"'\n#\nUSER root'
check reject "USER root after an escaped-backtick name" 'FROM alpine:3.20.10\nUSER 10001\nCOPY <<"E\\`OF" /note\nhello\nE\\`OF\nUSER root'
check reject "escape=\` continued USER root"     '# escape=`\nFROM alpine:3.20.10\nUSER `\nroot'
check reject "escape directive after a comment is ignored" '# note\n# escape=`\nFROM alpine\nUSER app\nUSER \\\nroot'
check reject "USER app inside a heredoc"            'FROM alpine:3.20.10\nCOPY <<EOF /note\nUSER app\nEOF'
check reject "USER app inside a <<- heredoc"        'FROM alpine\nRUN <<-EOT sh\n\tUSER app\n\tEOT'
check reject "USER app inside a quoted heredoc"     'FROM alpine\nCOPY <<'"'"'EOF'"'"' /note\nUSER app\nEOF'
check reject "continued USER root"                  'FROM alpine\nUSER app\nUSER \\\n  root'
check reject "USER text inside a continued RUN"     'FROM alpine\nRUN echo \\\n  USER app'
check reject "base is an unresolved build variable" 'ARG B=base\nFROM alpine AS base\nUSER app\nFROM ${B}'
check reject "heredoc marker quoted in a LABEL"      'FROM alpine\nUSER 10001\nLABEL example="<<EOF"\nUSER root'
check reject "heredoc marker quoted in a RUN"        'FROM alpine\nUSER 10001\nRUN echo "<<EOF"\nUSER root'
check reject "USER root split mid-word"              'FROM alpine\nUSER ro\\\not'
check reject "USER root after a dotted heredoc"     'FROM alpine\nUSER 10001\nCOPY <<EOF.txt /note\nhello\nEOF.txt\nUSER root'
check reject "escaped trailing backslash"         'FROM alpine\nUSER 10001\nRUN echo \\\\\nUSER root'
check reject "USER root after an escaped delimiter" 'FROM alpine\nUSER 10001\nCOPY <<\\EOF /note\nhello\nEOF\nUSER root'
check reject "USER root after a spaced delimiter"  'FROM alpine\nUSER 10001\nCOPY <<'"'"'EOF TXT'"'"' /note\nhello\nEOF TXT\nUSER root'
check reject "USER root after a <<< here-string"   'FROM alpine\nUSER 10001\nRUN cat <<<hello\nUSER root'
check reject "USER 00"                            'FROM alpine\nUSER 00'
check reject "USER 0000:0"                        'FROM alpine\nUSER 0000:0'

if ((fails)); then
  echo "non_root contract cases: $fails failed"
  exit 1
fi
echo "non_root contract cases: all passed"
