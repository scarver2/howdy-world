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

# Ordinary lifecycle invocations must honor an explicitly selected *local*
# daemon or refuse it, rather than fall back to a different saved daemon.
# CI cache probes above still ignore ambient Docker overrides deliberately.
local_lifecycle_docker_endpoint() {
  local endpoint="" context=""
  if [[ -n "${HOWDY_CI_DOCKER_CONTEXT:-}" ]]; then
    context="$HOWDY_CI_DOCKER_CONTEXT"
  elif [[ -n "${DOCKER_HOST:-}" && -n "${DOCKER_CONTEXT:-}" ]]; then
    echo 'Both DOCKER_HOST and DOCKER_CONTEXT are set; unset one or select HOWDY_CI_DOCKER_CONTEXT.' >&2
    return 1
  elif [[ -n "${DOCKER_HOST:-}" ]]; then
    endpoint="$DOCKER_HOST"
  elif [[ -n "${DOCKER_CONTEXT:-}" ]]; then
    context="$DOCKER_CONTEXT"
  else
    context="$(ci_docker_cli context show 2>/dev/null)" || return 1
  fi
  if [[ -n "${context:-}" ]]; then
    endpoint="$(ci_docker_cli context inspect "$context" --format '{{.Endpoints.docker.Host}}' 2>/dev/null)" || return 1
  fi
  [[ "${endpoint:-}" == unix:///* && "$endpoint" != *$'\n'* ]] || return 1
  printf '%s\n' "$endpoint"
}

# Compose dotenv loading is deliberately disabled to prevent hidden builder
# routing. Never silently drop a possible project-name selection in such a
# file (including when an operator is trying to recover an existing stack).
require_explicit_compose_project() {
  local compose_file="$1" compose_dir=.
  [[ "$compose_file" != */* ]] || compose_dir="${compose_file%/*}"
  if [[ -z "${COMPOSE_PROJECT_NAME:-}" && ( -n "${COMPOSE_ENV_FILES:-}" || -e .env || -L .env || -e "$compose_dir/.env" || -L "$compose_dir/.env" ) ]]; then
    abort "Compose dotenv loading is disabled; export the intended COMPOSE_PROJECT_NAME explicitly before continuing."
  fi
}

# Inspection and container-only syntax checks cannot build an image. Do not
# allocate or depend on Buildx state for these operations; still pin the socket
# and clear inherited daemon/builder configuration. The run never pulls.
ci_local_docker_probe() {
  local endpoint="$1"
  local -a run_args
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
      run_args=("$@")
      # Only the Docker options needed by the cached-nginx probe are
      # accepted. Stop parsing at the image: arguments after it belong to
      # the container command, not Docker. Never permit a second pull flag.
      while (($#)) && [[ "$1" == -* ]]; do
        case "$1" in
          --rm) shift ;;
          --network)
            [[ "${2:-}" == none ]] || return 1
            shift 2 ;;
          -v)
            [[ -n "${2:-}" && "$2" != -* ]] || return 1
            shift 2 ;;
          *) echo 'Refusing unsupported Docker probe option.' >&2; return 1 ;;
        esac
      done
      (($#)) && [[ -n "$1" ]] || return 1
      ci_docker_cli --host "$endpoint" run --pull never "${run_args[@]}"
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
  # These exact Compose subcommands cannot build. Do not make recovery
  # (logs/down) depend on mktemp, rm, or Buildx state allocation. Still
  # pin the socket and prevent implicit environment/builder selection.
  if [[ "${1:-}" == compose && "${2:-}" == -f && -n "${3:-}" ]]; then
    case "${4:-}" in
      config|logs|down|ps|version)
        env -u TMPDIR -u DOCKER_CONTEXT -u DOCKER_HOST -u DOCKER_TLS_VERIFY -u DOCKER_CERT_PATH \
          -u BUILDX_CONFIG -u BUILDX_BAKE_FILE -u BUILDX_BAKE_FILE_SEPARATOR \
          BUILDX_BUILDER='' BUILDKIT_HOST='' COMPOSE_BAKE=false \
          COMPOSE_DISABLE_ENV_FILE=1 COMPOSE_ENV_FILES='' docker --host "$endpoint" "$@"
        return $? ;;
    esac
  fi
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

# Compose for an endpoint's own bin/ scripts: local_compose -f <file> <args>.
# Refuses a remote daemon before calling it.
local_compose() {
  require_command docker
  local endpoint
  require_explicit_compose_project "${2:-compose.yml}"
  endpoint="$(local_lifecycle_docker_endpoint)" || abort "Select a local Unix Docker context using HOWDY_CI_DOCKER_CONTEXT; remote daemons are refused."
  ci_local_docker "$endpoint" compose "$@"
}
