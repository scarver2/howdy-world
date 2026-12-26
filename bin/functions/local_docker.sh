#!/usr/bin/env bash
# bin/functions/local_docker.sh
# Resolve a local Unix socket without contacting the configured daemon.

ci_docker_cli() {
  env -u DOCKER_CONTEXT -u DOCKER_HOST -u DOCKER_TLS_VERIFY -u DOCKER_CERT_PATH \
    -u BUILDX_BUILDER docker "$@"
}

ci_local_docker_endpoint() {
  local context endpoint
  context="${HOWDY_CI_DOCKER_CONTEXT:-}"
  if [[ -z "$context" ]]; then
    context="$(ci_docker_cli context show 2>/dev/null)" || return 1
  fi
  [[ -n "$context" ]] || return 1
  endpoint="$(ci_docker_cli context inspect "$context" --format '{{.Endpoints.docker.Host}}' 2>/dev/null)" || return 1
  # A named context can point at SSH or TCP. Never use those for CI.
  [[ "$endpoint" == unix:///* && "$endpoint" != *$'\n'* ]] || return 1
  printf '%s\n' "$endpoint"
}

ci_local_docker() {
  local endpoint="$1"
  shift
  [[ "$endpoint" == unix:///* && "$endpoint" != *$'\n'* ]] || return 1
  ci_docker_cli --host "$endpoint" "$@"
}
