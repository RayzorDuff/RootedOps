#!/usr/bin/env bash
set -Eeuo pipefail
# Fresh Ubuntu 24.04 isolated host preparation. Starting/restoring is explicit.
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEPLOYMENT_DIR="$REPO_ROOT/.test-deployment"
WITH_CODEX=0
HOSTNAME_SUFFIX_SET=0
HOSTNAME_SUFFIX=""
POSITIONAL_SEEN=0
while (($#)); do
  case "$1" in
    --with-codex) WITH_CODEX=1; shift ;;
    --hostname-suffix=*) HOSTNAME_SUFFIX="${1#--hostname-suffix=}"; HOSTNAME_SUFFIX_SET=1; shift ;;
    --hostname-suffix)
      (($# >= 2)) || { echo 'Missing value for --hostname-suffix.' >&2; exit 1; }
      HOSTNAME_SUFFIX="$2"; HOSTNAME_SUFFIX_SET=1; shift 2 ;;
    -h|--help)
      echo 'Usage: sudo bash linode_bootstrap.sh [DEPLOYMENT_DIR] [--hostname-suffix=-test3] [--with-codex]'
      exit 0 ;;
    -*) echo "Unknown option: $1" >&2; exit 1 ;;
    *)
      if (( POSITIONAL_SEEN )); then
        echo 'Only one positional deployment directory argument is supported.' >&2; exit 1
      fi
      DEPLOYMENT_DIR="$1"; POSITIONAL_SEEN=1; shift ;;
  esac
done
if [[ ${EUID} -ne 0 ]]; then
  args=("$DEPLOYMENT_DIR")
  (( HOSTNAME_SUFFIX_SET )) && args+=("--hostname-suffix=$HOSTNAME_SUFFIX")
  (( WITH_CODEX )) && args+=(--with-codex)
  exec sudo bash "$0" "${args[@]}"
fi
# Prompt before any package installation unless --hostname-suffix was explicitly supplied.
if (( ! HOSTNAME_SUFFIX_SET )); then
  if [[ ! -r /dev/tty ]]; then
    echo 'Interactive terminal or explicit --hostname-suffix=<suffix> required.' >&2; exit 1
  fi
  printf 'Use default hostname suffix -test? [Y/n]: ' > /dev/tty
  IFS= read -r USE_DEFAULT_SUFFIX < /dev/tty
  case "$USE_DEFAULT_SUFFIX" in
    ''|y|Y|yes|YES) HOSTNAME_SUFFIX='-test' ;;
    n|N|no|NO)
      printf 'Enter hostname suffix (e.g. -test3; blank for production names): ' > /dev/tty
      IFS= read -r HOSTNAME_SUFFIX < /dev/tty ;;
    *) echo 'Please answer y or n.' >&2; exit 1 ;;
  esac
fi
if [[ -n "$HOSTNAME_SUFFIX" && ! "$HOSTNAME_SUFFIX" =~ ^-[a-z0-9]+(-[a-z0-9]+)*$ ]]; then
  echo 'Invalid suffix. Use -test3, or leave blank for no suffix.' >&2; exit 1
fi
if [[ -w /dev/tty ]]; then
  printf 'Selected hostname suffix: %s\n' "${HOSTNAME_SUFFIX:-<none>}" > /dev/tty
else
  printf 'Selected hostname suffix: %s\n' "${HOSTNAME_SUFFIX:-<none>}"
fi
source /etc/os-release
[[ "$ID" == ubuntu && "$VERSION_ID" == 24.04 ]] || {
  echo 'Supported bootstrap target: Ubuntu 24.04 LTS' >&2; exit 1;
}
# Optional host-only operator tooling; offline recovery guests keep the base bootstrap.
if (( WITH_CODEX )) && [[ -z ${SUDO_UID:-} || ${SUDO_UID:-0} == 0 ]]; then
  echo 'Run --with-codex through sudo from a non-root operator account.' >&2; exit 1
fi
export DEBIAN_FRONTEND=noninteractive
if (( WITH_CODEX )); then
  source "$REPO_ROOT/scripts/install-native-codex.sh"
  native_codex_apt_update
  native_codex_apt_install ca-certificates curl gnupg ufw fail2ban git openssl python3 python3-venv python3-yaml \
    python3-cryptography nginx certbot python3-certbot-nginx rclone fuse3 postgresql-client
  native_codex_install_user "$SUDO_UID"
else
  apt-get update
  apt-get install -y ca-certificates curl gnupg ufw fail2ban git openssl python3 python3-venv python3-yaml \
    python3-cryptography nginx certbot python3-certbot-nginx rclone fuse3 postgresql-client
fi
# Use Ubuntu's maintained packages on a fresh host. Preserve existing Docker CE.
if ! command -v docker >/dev/null; then
  if (( WITH_CODEX )); then native_codex_apt_install docker.io docker-compose-v2;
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
  'See docs/operations/test3-clean-rebuild.md for clean Test3 rebuild and docs/operations/backup-and-recovery.md for restore.' \
  'Optional AI worker tooling (providers stay disabled until credentials and operator approval are supplied):' \
  "  python3 $REPO_ROOT/scripts/ai_free_providers.py status" \
  "  python3 $REPO_ROOT/scripts/ai_antigravity_config.py diagnose" \
  'See docs/operations/omnigent.md for OpenCode 2.x free providers and persistent sandboxed Antigravity Auto mode.'
