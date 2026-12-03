#!/usr/bin/env bash
# Sourced by backup-stack after its host lock and EXIT cleanup are established.
# Stop future triggers, drain running oneshot writers, restore only active timers.
FENCED_COMMERCE_TIMERS=()
commerce_systemctl() { sudo systemctl "$@"; }
resume_commerce_timers() {
  local timer failed=0
  local -a remaining=()
  for timer in "${FENCED_COMMERCE_TIMERS[@]}"; do
    if ! commerce_systemctl start "$timer"; then
      remaining+=("$timer"); failed=1
    fi
  done
  FENCED_COMMERCE_TIMERS=("${remaining[@]}")
  return "$failed"
}
fence_commerce_timers() {
  local timer service state result deadline
  [[ "${BACKUP_FENCE_COMMERCE_TIMERS:-false}" == true ]] || return 0
  [[ -z "${TEST_DEPLOYMENT:-}" ]] || { echo 'Host timer fencing forbidden in test profile' >&2; return 1; }
  [[ "${BACKUP_COMMERCE_DRAIN_SECONDS:-300}" =~ ^[1-9][0-9]*$ ]] || return 1
  # Fixed reviewed service set. Additional external writers need separate review.
  for timer in dank-customer-sync.timer dank-woo-stock.timer; do
    state=$(commerce_systemctl show "$timer" --property=LoadState --value) || return 1
    [[ "$state" == loaded ]] || { echo "Missing commerce timer: $timer" >&2; return 1; }
    state=$(commerce_systemctl show "$timer" --property=ActiveState --value) || return 1
    case "$state" in
      active) FENCED_COMMERCE_TIMERS+=("$timer"); commerce_systemctl stop "$timer" || return 1 ;;
      inactive) ;;
      *) echo "Unexpected timer state: $timer $state" >&2; return 1 ;;
    esac
  done
  deadline=$((SECONDS + ${BACKUP_COMMERCE_DRAIN_SECONDS:-300}))
  for service in dank-customer-sync.service dank-woo-stock.service; do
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
