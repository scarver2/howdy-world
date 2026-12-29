#!/usr/bin/env bash
# bin/contracts/atlantis_hold.sh
# The held endpoints in compose.atlantis.yml: each names a real service, is absent
# from the project bin/atlantis would deploy, and is marked on the dashboard.

HELD_MARK='(not on Atlantis yet)'

contract_run() {
  : "${ROOT_DIR:?ROOT_DIR must be set}"
  source "$ROOT_DIR/bin/functions/atlantis_held.sh"

  local overlay="$ROOT_DIR/compose.atlantis.yml" page="$ROOT_DIR/_dashboard/www/index.html"
  local held deployed svc line
  if ! held="$(atlantis_held_services "$overlay")"; then
    contract_error "compose.atlantis.yml: write each held endpoint as '  <endpoint>: {profiles: [atlantis-held]}'"
    return
  fi
  # Renders the files only; no daemon is contacted.
  if ! deployed="$(COMPOSE_PROFILES='' docker compose -f "$ROOT_DIR/compose.yml" -f "$overlay" config --services 2>/dev/null)"; then
    contract_error "compose.yml with compose.atlantis.yml does not render"
    return
  fi

  for svc in $held; do
    yaml_has ".services" "$svc" "$ROOT_DIR/compose.yml" ||
      contract_error "compose.atlantis.yml holds '$svc', which is not a service in compose.yml"
    if grep -Fqx -- "$svc" <<<"$deployed"; then
      contract_error "Held endpoint '$svc' is still in the Atlantis project"
    fi
  done

  while IFS= read -r line; do
    svc="${line#*href=\"/}"
    svc="${svc%%/*}"
    if grep -Fqx -- "$svc" <<<"$held"; then
      [[ "$line" == *"$HELD_MARK"* ]] || contract_error "Dashboard link for held endpoint '$svc' must say '$HELD_MARK'"
    elif [[ "$line" == *"$HELD_MARK"* ]]; then
      contract_error "Dashboard says '$svc' is not on Atlantis, but compose.atlantis.yml does not hold it"
    fi
  done < <(grep 'href="/[a-z]' "$page")
}
