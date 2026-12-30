#!/usr/bin/env bash
# bin/contracts/atlantis_hold.sh
# This contract renders Compose only; it never contacts a daemon.
contract_run() {
  : "${ROOT_DIR:?ROOT_DIR must be set}"
  source "$ROOT_DIR/bin/functions/atlantis_held.sh"

  local overlay="$ROOT_DIR/compose.atlantis.yml" page="$ROOT_DIR/_dashboard/www/index.html"
  local held registered deployed original before before_deployed original_overlay errors line base_dir
  local manifest=ATLANTIS_HOLD_AUTHORIZATIONS.json base_receipts='{}' base_path changed
  local base="${HOWDY_PR_BASE_SHA:-}"
  local -a previous=()
  if ! held="$(atlantis_held_services "$overlay")"; then
    contract_error "compose.atlantis.yml: write each held endpoint as '  <endpoint>: {profiles: [atlantis-held]}'"
    return
  fi
  if ! registered="$(COMPOSE_PROFILES='*' docker compose -f "$ROOT_DIR/compose.yml" config --services)" ||
     ! deployed="$(COMPOSE_PROFILES='' docker compose -f "$ROOT_DIR/compose.yml" -f "$overlay" config --services)"; then
    contract_error "Root or Atlantis Compose config does not render"
    return
  fi
  if [[ "${GITHUB_EVENT_NAME:-}" == pull_request || -n "$base" ]]; then
    if [[ ! "$base" =~ ^[a-f0-9]{40}$ ]] ||
       ! original="$(git -C "$ROOT_DIR" show "$base:compose.yml")" ||
       ! original_overlay="$(git -C "$ROOT_DIR" show "$base:compose.atlantis.yml")" ||
       ! base_path="$(git -C "$ROOT_DIR" ls-tree --name-only "$base" -- "$manifest")" ||
       ! changed="$(git -C "$ROOT_DIR" diff --name-only "$base" --)" ||
       ! base_dir="$(mktemp -d)"; then
      contract_error "Cannot determine the exact PR base's service and Atlantis hold inventory"
      return
    fi
    # Render the actual base overlay as well as the root. The previous master
    # may use the old node-deployment-held profile, not the new one-line syntax.
    # Any registered base service excluded from Atlantis is retained as held.
    if ! printf '%s\n' "$original" > "$base_dir/compose.yml" ||
       ! printf '%s\n' "$original_overlay" > "$base_dir/compose.atlantis.yml" ||
       ! before="$(COMPOSE_PROFILES='*' docker compose --project-directory "$ROOT_DIR" -f "$base_dir/compose.yml" config --services)" ||
       ! before_deployed="$(COMPOSE_PROFILES='' docker compose --project-directory "$ROOT_DIR" -f "$base_dir/compose.yml" -f "$base_dir/compose.atlantis.yml" config --services)"; then
      rm -f -- "$base_dir/compose.yml" "$base_dir/compose.atlantis.yml"
      rmdir -- "$base_dir"
      contract_error "Cannot render the exact PR base's service and Atlantis hold inventory"
      return
    fi
    rm -f -- "$base_dir/compose.yml" "$base_dir/compose.atlantis.yml"
    rmdir -- "$base_dir"
    # Absence on pre-manifest master means zero authorization, never the
    # candidate's manifest. A present but unreadable base receipt fails closed.
    if [[ -n "$base_path" ]] && { [[ "$base_path" != "$manifest" ]] ||
       ! base_receipts="$(git -C "$ROOT_DIR" show "$base:$manifest")"; }; then
      contract_error "Cannot read the exact PR base's Atlantis hold authorizations"
      return
    fi
    previous=("$before" "$before_deployed" "$base_receipts" "$changed")
  fi
  if ! errors="$(python3 "$ROOT_DIR/bin/assert_atlantis_holds.py" "$page" "$registered" "$held" "$deployed" "$ROOT_DIR/$manifest" "${previous[@]}")"; then
    if [[ -z "$errors" ]]; then
      contract_error "Atlantis hold admission validator failed"
    else
      while IFS= read -r line; do
        contract_error "$line"
      done <<<"$errors"
    fi
  fi
}
