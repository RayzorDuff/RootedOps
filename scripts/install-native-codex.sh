#!/usr/bin/env bash
# Host-only opt-in. Safe to source for optional bootstrap package-lock helpers.
set -Eeuo pipefail
native_codex_apt_update() {
  local timeout="${ROOTEDOPS_APT_LOCK_TIMEOUT:-120}" started=$SECONDS result diagnostic
  [[ "$timeout" =~ ^[0-9]+$ ]] || { echo 'Invalid package lock timeout' >&2; return 1; }
  diagnostic=$(mktemp)
  while true; do
    if apt-get -o "DPkg::Lock::Timeout=$timeout" update 2>"$diagnostic"; then rm -f "$diagnostic"; return 0; else result=$?; fi
    if ! grep -Eq '^E: Could not get lock /var/lib/apt/lists/lock' "$diagnostic" || (( SECONDS - started >= timeout )); then
      cat "$diagnostic" >&2; rm -f "$diagnostic"; return "$result"
    fi
    echo 'Waiting for the package index lock; existing lock owner is preserved.' >&2
    sleep 2
  done
}
native_codex_apt_install() {
  apt-get -o "DPkg::Lock::Timeout=${ROOTEDOPS_APT_LOCK_TIMEOUT:-120}" install -y --no-install-recommends "$@"
}
native_codex_install_user() {
  local operator_uid="$1" script_root
  [[ "$operator_uid" =~ ^[0-9]+$ && "$operator_uid" -ge 1000 ]] || { echo 'A non-root operator UID is required.' >&2; return 1; }
  getent passwd "$operator_uid" >/dev/null || { echo 'Operator account not found.' >&2; return 1; }
  script_root="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
  native_codex_apt_install tmux
  # Package code runs ONLY as the operator, with the account HOME from sudo -H.
  sudo -H -u "#$operator_uid" /usr/bin/python3 "$script_root/install_native_codex.py"
}
native_codex_main() {
  [[ "$EUID" -eq 0 ]] || { echo 'Run through sudo from the intended operator account.' >&2; return 1; }
  local operator_uid="${SUDO_UID:-0}"
  if [[ ${1:-} == --operator-uid && $# == 2 ]]; then operator_uid="$2";
  elif [[ $# != 0 ]]; then echo 'Use --operator-uid UID only for a reviewed disposable host test.' >&2; return 1; fi
  [[ "$operator_uid" =~ ^[0-9]+$ && "$operator_uid" -ge 1000 ]] || { echo 'A non-root operator UID is required.' >&2; return 1; }
  source /etc/os-release
  [[ "$ID" == ubuntu && "$VERSION_ID" == 24.04 ]] || { echo 'Supported target: Ubuntu 24.04' >&2; return 1; }
  export DEBIAN_FRONTEND=noninteractive
  native_codex_apt_update
  native_codex_apt_install ca-certificates python3
  native_codex_install_user "$operator_uid"
}
if [[ ${BASH_SOURCE[0]} == "$0" ]]; then native_codex_main "$@"; fi
