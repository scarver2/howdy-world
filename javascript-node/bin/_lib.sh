#!/usr/bin/env bash
# javascript-node/bin/_lib.sh

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENDPOINT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
source "$ENDPOINT_DIR/../bin/_lib.sh"
source "$ROOT_DIR/bin/functions/local_docker.sh"
cd "$ENDPOINT_DIR"
ensure_endpoint_context

require_node() {
  require_command node
  require_command npm
  local pinned
  pinned="$(node -p "require('./package.json').engines.node")"
  [[ "$(node --version)" == "v$pinned" ]] || abort "Install Node.js $pinned before running this command."
}

local_compose() {
  require_command docker
  local endpoint
  require_explicit_compose_project "${2:-compose.yml}"
  endpoint="$(local_lifecycle_docker_endpoint)" || abort "Select a local Unix Docker context using HOWDY_CI_DOCKER_CONTEXT; remote daemons are refused."
  ci_local_docker "$endpoint" compose "$@"
}
