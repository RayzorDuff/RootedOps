#!/usr/bin/env bash
set -Eeuo pipefail
# Fresh Ubuntu 24.04 isolated host preparation. Starting/restoring is explicit.
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEPLOYMENT_DIR="${1:-$REPO_ROOT/.test-deployment}"
if [[ ${EUID} -ne 0 ]]; then exec sudo bash "$0" "$@"; fi
# Prompt before any package installation, even when invoked through sudo.
if [[ ! -r /dev/tty ]]; then
  echo 'Interactive terminal required to select the hostname suffix.' >&2; exit 1
fi
printf 'Use default hostname suffix -test? [Y/n]: ' > /dev/tty
IFS= read -r USE_DEFAULT_SUFFIX < /dev/tty
case "$USE_DEFAULT_SUFFIX" in
  ''|y|Y|yes|YES) HOSTNAME_SUFFIX='-test' ;;
  n|N|no|NO)
    printf 'Enter hostname suffix (e.g. -test2; blank for production names): ' > /dev/tty
    IFS= read -r HOSTNAME_SUFFIX < /dev/tty ;;
  *) echo 'Please answer y or n.' >&2; exit 1 ;;
esac
if [[ -n "$HOSTNAME_SUFFIX" && ! "$HOSTNAME_SUFFIX" =~ ^-[a-z0-9]+(-[a-z0-9]+)*$ ]]; then
  echo 'Invalid suffix. Use -test2, or leave blank for no suffix.' >&2; exit 1
fi
printf 'Selected hostname suffix: %s\n' "${HOSTNAME_SUFFIX:-<none>}" > /dev/tty
source /etc/os-release
[[ "$ID" == ubuntu && "$VERSION_ID" == 24.04 ]] || {
  echo 'Supported bootstrap target: Ubuntu 24.04 LTS' >&2; exit 1;
}
# Optional host-only operator tooling; offline recovery guests keep the base bootstrap.
# Pass --with-codex after the deployment directory.
if [[ ${2:-} != "" && ${2:-} != --with-codex ]]; then
  echo 'Second argument must be --with-codex or omitted.' >&2; exit 1
fi
if [[ ${2:-} == --with-codex && ( -z ${SUDO_UID:-} || ${SUDO_UID:-0} == 0 ) ]]; then
  echo 'Run --with-codex through sudo from a non-root operator account.' >&2; exit 1
fi
export DEBIAN_FRONTEND=noninteractive
if [[ ${2:-} == --with-codex ]]; then
  source "$REPO_ROOT/scripts/install-native-codex.sh"
  native_codex_apt_update
  native_codex_apt_install ca-certificates curl gnupg ufw fail2ban git openssl python3 python3-yaml \
    python3-cryptography nginx certbot python3-certbot-nginx rclone postgresql-client
  native_codex_install_user "$SUDO_UID"
else
  apt-get update
  apt-get install -y ca-certificates curl gnupg ufw fail2ban git openssl python3 python3-yaml \
    python3-cryptography nginx certbot python3-certbot-nginx rclone postgresql-client
fi
# Use Ubuntu's maintained packages on a fresh host. Preserve existing Docker CE.
if ! command -v docker >/dev/null; then
  if [[ ${2:-} == --with-codex ]]; then native_codex_apt_install docker.io docker-compose-v2;
  else apt-get install -y docker.io docker-compose-v2; fi
fi
docker compose version >/dev/null || { echo 'Install the Compose v2 plugin for the existing Docker installation' >&2; exit 1; }
systemctl enable --now docker nginx fail2ban
ufw allow OpenSSH
ufw allow 80/tcp
ufw allow 443/tcp
ufw --force enable
# Docker-published ports bypass UFW: the test renderer binds all ports to loopback.
if [[ -n "${SUDO_UID:-}" && "$SUDO_UID" != 0 ]]; then
  # Clone/check pinned upstream and generate private files as the operator.
  # Existing root-owned checkouts from earlier bootstrap runs are repaired
  # narrowly; never add global Git safe.directory exceptions.
  rallly_checkout="$REPO_ROOT/docker/scheduling/rallly-selfhosted"
  if [[ -d "$rallly_checkout" && ! -L "$rallly_checkout" ]]; then
    chown -R "$SUDO_UID:${SUDO_GID}" "$rallly_checkout"
  fi
  sudo -u "#${SUDO_UID}" python3 "$REPO_ROOT/scripts/host_recovery.py" prepare "$DEPLOYMENT_DIR" --hostname-suffix="$HOSTNAME_SUFFIX"
else
  python3 "$REPO_ROOT/scripts/host_recovery.py" prepare "$DEPLOYMENT_DIR" --hostname-suffix="$HOSTNAME_SUFFIX"
fi
printf '%s\n' 'Host packages and private full-stack test configuration are ready.' \
  "Next: python3 $REPO_ROOT/scripts/host_recovery.py validate $DEPLOYMENT_DIR" \
  "Then: sudo python3 $REPO_ROOT/scripts/host_recovery.py start $DEPLOYMENT_DIR" \
  'See docs/operations/backup-and-recovery.md for external keys, setup accounts, DNS and full restore.' \
  'Optional AI worker tooling (providers stay disabled until credentials and operator approval are supplied):' \
  "  python3 $REPO_ROOT/scripts/ai_free_providers.py status" \
  "  python3 $REPO_ROOT/scripts/ai_antigravity_config.py diagnose" \
  'See docs/operations/omnigent.md for OpenCode 2.x free providers and persistent sandboxed Antigravity Auto mode.'
