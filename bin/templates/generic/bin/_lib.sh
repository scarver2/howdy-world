#!/usr/bin/env bash
# __ENDPOINT__/bin/_lib.sh

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENDPOINT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
source "$ENDPOINT_DIR/../bin/_lib.sh"
# local_compose: Docker Compose on a local daemon only. Never call docker directly.
source "$ROOT_DIR/bin/functions/local_docker.sh"
cd "$ENDPOINT_DIR"
ensure_endpoint_context
