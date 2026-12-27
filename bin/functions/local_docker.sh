#!/usr/bin/env bash
# bin/functions/local_docker.sh
# Resolve a local Unix socket without contacting the configured daemon.

# Lightweight command/abort helpers; avoid loading the full root CLI.
# shellcheck source=bin/functions/commands.sh
source "${BASH_SOURCE[0]%/*}/commands.sh"

ci_docker_cli() {
  require_command docker
  env -u DOCKER_CONTEXT -u DOCKER_HOST -u DOCKER_TLS_VERIFY -u DOCKER_CERT_PATH \
    -u BUILDX_BUILDER -u BUILDX_CONFIG -u BUILDKIT_HOST docker "$@"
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

# Inspection and container-only syntax checks cannot build an image. Do not
# allocate or depend on Buildx state for these operations; still pin the socket
# and clear inherited daemon/builder configuration. The run never pulls.
ci_local_docker_probe() {
  local endpoint="$1"
  shift
  [[ "$endpoint" == unix:///* && "$endpoint" != *$'\n'* ]] || return 1
  require_command docker
  case "${1:-}" in
    image)
      [[ "${2:-}" == inspect ]] || return 1
      ci_docker_cli --host "$endpoint" "$@"
      ;;
    run)
      shift
      ci_docker_cli --host "$endpoint" run --pull never "$@"
      ;;
    *) return 1 ;;
  esac
}

ci_local_docker() (
  local endpoint="$1" arg builder_config
  shift
  [[ "$endpoint" == unix:///* && "$endpoint" != *$'\n'* ]] || return 1
  # Compose can select a different (even remote) Buildx builder despite the
  # daemon's --host. Do not allow a caller to override the builder, and use
  # fresh Buildx state so neither a global/current selection nor an inherited
  # BUILDX_CONFIG can redirect any build. The default builder is bound to the
  # explicitly selected daemon. No builder inspection/bootstrap is performed.
  for arg in "$@"; do
    case "$arg" in
      --builder|--builder=*) echo 'Refusing an explicit builder override for local Docker.' >&2; return 1 ;;
    esac
  done
  require_command mktemp
  require_command rm
  # If the caller's temp directory disappeared or is unwritable, preserve
  # local builder isolation using the system default. Unset TMPDIR only in
  # this subshell so Docker itself also has a usable temporary directory.
  if ! builder_config="$(mktemp -d 2>/dev/null)"; then
    unset TMPDIR
    builder_config="$(mktemp -d)" || abort "Unable to create disposable Buildx state."
  fi
  trap 'rm -rf -- "$builder_config"' EXIT
  # Empty values also prevent a Compose .env from reintroducing builder
  # routing. Disable default/alternate dotenv loading and Compose Bake here;
  # these repository scripts supply their own Compose file and local daemon.
  env -u DOCKER_CONTEXT -u DOCKER_HOST -u DOCKER_TLS_VERIFY -u DOCKER_CERT_PATH \
    -u BUILDX_BAKE_FILE -u BUILDX_BAKE_FILE_SEPARATOR \
    BUILDX_CONFIG="$builder_config" BUILDX_BUILDER='' BUILDKIT_HOST='' \
    COMPOSE_BAKE=false COMPOSE_DISABLE_ENV_FILE=1 COMPOSE_ENV_FILES='' \
    docker --host "$endpoint" "$@"
)
