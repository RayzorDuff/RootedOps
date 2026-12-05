#!/usr/bin/env bash
# Explicit host provisioning only; never restores or authenticates OAuth sessions.
set -Eeuo pipefail

AGENT_ACCOUNTS=(ai-edanks ai-dank ai-rooted)
CODEX_VERSION=0.174.0

agent_account() {
  local account="$1" home="/home/$1" entry uid gid actual_home shell
  if ! getent passwd "$account" >/dev/null; then
    adduser --disabled-password --gecos "" "$account"
  fi
  entry="$(getent passwd "$account")"
  IFS=: read -r _ _ uid gid _ actual_home shell <<< "$entry"
  [[ "$uid" =~ ^[0-9]+$ && "$uid" -ge 1000 && "$actual_home" == "$home" && "$shell" == /bin/bash ]] ||
    { echo "Unexpected account identity: $account" >&2; return 1; }
  [[ -d "$home" && ! -L "$home" && "$(stat -c %u "$home")" == "$uid" ]] ||
    { echo "Unsafe home: $account" >&2; return 1; }
  # Refuse privileged existing accounts rather than silently alter group policy.
  local group
  for group in $(id -nG "$account"); do
    case "$group" in "$account"|users) ;; *) echo "Unexpected group: $account ($group)" >&2; return 1;; esac
  done
  chmod 700 "$home"
}

agent_install() {
  local account="$1"
  # All writes/downloaded code execute as the account; no root execution of installers.
  sudo -H -u "$account" /usr/bin/env -i HOME="/home/$account" USER="$account" LOGNAME="$account" PATH=/usr/bin:/bin /bin/bash -s -- "$CODEX_VERSION" <<'USER_SCRIPT'
set -Eeuo pipefail
umask 077
version="$1"
for dir in "$HOME/.local" "$HOME/.local/bin" "$HOME/GitHub" "$HOME/.codex" "$HOME/.ssh"; do
  [[ ! -L "$dir" ]] || { echo 'Unexpected directory symlink' >&2; exit 1; }
  mkdir -p "$dir"
  [[ -O "$dir" && -d "$dir" ]] || exit 1
done
chmod 700 "$HOME/.local" "$HOME/.local/bin" "$HOME/.codex" "$HOME/.ssh" "$HOME/GitHub"
export PATH="$HOME/.local/bin:/usr/bin:/bin"
# Reuse a working installed AGY; upstream installer discovers its current release.
# Record actual version; this is not a pinned AGY artifact.
if [[ ! -x "$HOME/.local/bin/agy" ]]; then
  installer="$(mktemp)"
  trap 'rm -f "$installer"' EXIT
  curl --fail --silent --show-error --location https://antigravity.google/cli/install.sh -o "$installer"
  /bin/bash "$installer"
fi
"$HOME/.local/bin/agy" --help >/dev/null
agy_version="$("$HOME/.local/bin/agy" --version 2>/dev/null || echo 'unknown')"
printf 'Antigravity CLI version (unpinned upstream release): %s\n' "$agy_version"
if [[ -x "$HOME/.local/bin/codex" ]]; then
  actual="$("$HOME/.local/bin/codex" --version)"
  [[ "$actual" == "codex-cli $version" ]] ||
    { echo "Existing Codex version differs from reviewed pin; preserve and review migration" >&2; exit 1; }
else
  export NPM_CONFIG_USERCONFIG=/dev/null NPM_CONFIG_GLOBALCONFIG="$HOME/.local/rootedops-empty-global.npmrc"
  [[ ! -L "$NPM_CONFIG_GLOBALCONFIG" ]] || exit 1
  : > "$NPM_CONFIG_GLOBALCONFIG"
  npm install --global --prefix "$HOME/.local" "@openai/codex@$version"
fi
"$HOME/.local/bin/codex" --version
printf '%s\n' 'Agent binaries ready; authentication not performed.'
USER_SCRIPT
}

agent_main() {
  [[ "$EUID" == 0 && $# == 0 ]] || { echo 'Run as root with no arguments on a reviewed Ubuntu host.' >&2; return 1; }
  source /etc/os-release
  [[ "$ID" == ubuntu && "$VERSION_ID" == 24.04 ]] || return 1
  command -v node >/dev/null && command -v npm >/dev/null && command -v curl >/dev/null ||
    { echo 'Install Ubuntu nodejs, npm, and curl first.' >&2; return 1; }
  for account in "${AGENT_ACCOUNTS[@]}"; do
    agent_account "$account"
    agent_install "$account"
  done
}
if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then agent_main "$@"; fi
