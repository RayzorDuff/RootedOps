#!/usr/bin/env bash
# Sourced by backup-stack after its host lock and EXIT cleanup are established.
# Stop future triggers, drain running oneshot writers, restore only active timers.
FENCED_COMMERCE_TIMERS=()
commerce_systemctl() { sudo systemctl "$@"; }
# Units that only this backup stopped. A reboot in the middle of a backup starts them again (commerce_standing.py).
COMMERCE_PAUSED_UNITS=/run/rootedops/commerce-backup-paused-units
COMMERCE_UNITS_NOTED=false
note_paused_unit() {
  [[ -d "${COMMERCE_PAUSED_UNITS%/*}" ]] || return 0
  COMMERCE_UNITS_NOTED=true
  printf '%s\n' "$1" | sudo tee -a "$COMMERCE_PAUSED_UNITS" >/dev/null
}
# An operator may have held or revoked a component while the backup ran: that removed it from the list.
still_paused_unit() { [[ "$COMMERCE_UNITS_NOTED" != true ]] || ! sudo test -f "$COMMERCE_PAUSED_UNITS" || sudo grep -Fxq "$1" "$COMMERCE_PAUSED_UNITS"; }
forget_paused_units() { [[ "$COMMERCE_UNITS_NOTED" != true ]] || sudo rm -f "$COMMERCE_PAUSED_UNITS"; }
resume_commerce_timers() {
  local timer state failed=0
  local -a remaining=()
  for timer in ${FENCED_COMMERCE_TIMERS[@]+"${FENCED_COMMERCE_TIMERS[@]}"}; do
    still_paused_unit "$timer" || continue
    # A start that returns success is not enough: the unit must be active again.
    if ! commerce_systemctl start "$timer" ||
       ! state=$(commerce_systemctl show "$timer" --property=ActiveState --value) || [[ "$state" != active ]]; then
      echo "Commerce unit was not restored: $timer" >&2
      remaining+=("$timer"); failed=1
    fi
  done
  FENCED_COMMERCE_TIMERS=(${remaining[@]+"${remaining[@]}"})
  (( failed )) || forget_paused_units || failed=1
  return "$failed"
}
fence_commerce_timers() {
  local timer service state result deadline socket
  local -a services=() catalog_endpoints=()
  [[ "${BACKUP_FENCE_COMMERCE_TIMERS:-false}" == true ]] || return 0
  [[ -z "${TEST_DEPLOYMENT:-}" ]] || { echo 'Host timer fencing forbidden in test profile' >&2; return 1; }
  [[ "${BACKUP_COMMERCE_DRAIN_SECONDS:-300}" =~ ^[1-9][0-9]*$ ]] || return 1
  # Admission, stock, catalog, postage, notification, WooCommerce scheduler, label, and tracking timers may be absent on hosts that precede installation.
  for timer in dank-customer-sync.timer dank-woo-stock.timer rootedops-stock-publisher.timer rootedops-order-admission.timer rootedops-catalog-tax.timer rootedops-postage-reconciliation.timer rootedops-commerce-notifications.timer rootedops-woo-scheduler.timer dank-usps-label@production.timer dank-usps-tracking@production.timer; do
    state=$(commerce_systemctl show "$timer" --property=LoadState --value) || return 1
    if [[ ( "$timer" == rootedops-stock-publisher.timer || "$timer" == rootedops-order-admission.timer || "$timer" == rootedops-catalog-tax.timer || "$timer" == rootedops-postage-reconciliation.timer || "$timer" == rootedops-commerce-notifications.timer || "$timer" == rootedops-woo-scheduler.timer || "$timer" == dank-usps-label@production.timer || "$timer" == dank-usps-tracking@production.timer ) && "$state" == not-found ]]; then
      state=$(commerce_systemctl show "${timer%.timer}.service" --property=LoadState --value) || return 1
      [[ "$state" == not-found ]] && continue
      [[ "$state" == loaded ]] || return 1
      services+=("${timer%.timer}.service")
      continue
    fi
    if [[ "$timer" == dank-woo-stock.timer && "$state" == not-found ]]; then
      # Replaced by the scoped publisher; a clean installation never had it.
      [[ $(commerce_systemctl show rootedops-stock-publisher.timer --property=LoadState --value) == loaded ]] && continue
    fi
    [[ "$state" == loaded ]] || { echo "Missing commerce timer: $timer" >&2; return 1; }
    services+=("${timer%.timer}.service")
    state=$(commerce_systemctl show "$timer" --property=ActiveState --value) || return 1
    case "$state" in
      active) FENCED_COMMERCE_TIMERS+=("$timer"); note_paused_unit "$timer" || return 1; commerce_systemctl stop "$timer" || return 1 ;;
      inactive) ;;
      *) echo "Unexpected timer state: $timer $state" >&2; return 1 ;;
    esac
  done
  # Socket-activated catalog and tax-metadata endpoints for n8n: refuse new runs, then drain running ones.
  for socket in rootedops-catalog-requests.socket rootedops-catalog-metadata.socket rootedops-tax-metadata.socket; do
    state=$(commerce_systemctl show "$socket" --property=LoadState --value) || return 1
    [[ "$state" == not-found ]] && continue
    [[ "$state" == loaded ]] || return 1
    state=$(commerce_systemctl show "$socket" --property=ActiveState --value) || return 1
    case "$state" in
      active) FENCED_COMMERCE_TIMERS+=("$socket"); note_paused_unit "$socket" || return 1; commerce_systemctl stop "$socket" || return 1 ;;
      inactive) ;;
      *) echo "Unexpected endpoint socket state: $socket $state" >&2; return 1 ;;
    esac
    catalog_endpoints+=("${socket%.socket}")
  done
  deadline=$((SECONDS + ${BACKUP_COMMERCE_DRAIN_SECONDS:-300}))
  for socket in ${catalog_endpoints[@]+"${catalog_endpoints[@]}"}; do
    while :; do
      state=$(commerce_systemctl list-units --plain --no-legend --state=active,activating,deactivating "$socket@*.service") || return 1
      [[ -z "$state" ]] && break
      (( SECONDS < deadline )) || { echo "Catalog endpoint run did not drain: $socket" >&2; return 1; }
      sleep 1
    done
  done
  for service in "${services[@]}"; do
    while :; do
      state=$(commerce_systemctl show "$service" --property=ActiveState --value) || return 1
      case "$state" in
        inactive) break ;;
        active|activating|deactivating)
          (( SECONDS < deadline )) || { echo "Commerce writer did not drain: $service" >&2; return 1; }
          sleep 1 ;;
        *) echo "Commerce writer failed or unknown: $service $state" >&2; return 1 ;;
      esac
    done
    result=$(commerce_systemctl show "$service" --property=Result --value) || return 1
    [[ "$result" == success ]] || { echo "Commerce writer unsuccessful: $service" >&2; return 1; }
  done
}
