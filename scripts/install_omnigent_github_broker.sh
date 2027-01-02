#!/usr/bin/env bash
# Install or remove the GitHub App credential broker (RootedOps #317) on a worker host.
# Idempotent. Installs files only: it does not create the App configuration,
# start the service, change any worker account or enable the gh shim unless asked.
set -euo pipefail

usage() {
  echo "usage: $0 [install|--enable-gh-shim|--disable-gh-shim|--uninstall]" >&2
  exit 2
}

# DESTDIR stages the layout elsewhere (packaging and tests); ownership is then left alone.
DESTDIR="${DESTDIR:-}"
SOURCE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LIBEXEC=/usr/local/libexec/rootedops-github
BIN=/usr/local/bin
UNIT=/etc/systemd/system/rootedops-github-broker.service
CONFIG_DIR=/etc/rootedops/github-broker
OWNER=(-o root -g root)
if [[ -n "$DESTDIR" ]]; then
  OWNER=()
elif [[ $EUID -ne 0 ]]; then
  echo "run as root" >&2
  exit 1
fi

# Replace only links this installer made; never overwrite another program.
link() {
  local target="$1" name="$DESTDIR$2"
  if [[ -e "$name" || -L "$name" ]]; then
    if [[ ! -L "$name" || "$(readlink "$name")" != *rootedops-github* ]]; then
      echo "refusing to replace $2: it is not a RootedOps link" >&2
      exit 1
    fi
  fi
  ln -sfn "$target" "$name"
}

unlink_ours() {
  local name="$DESTDIR$1"
  if [[ -L "$name" && "$(readlink "$name")" == *rootedops-github* ]]; then
    rm -f "$name"
  fi
}

case "${1:-install}" in
  install)
    # Refuse before writing anything, so a conflict never leaves a partial install.
    for name in "$BIN/rootedops-workspace" "$BIN/rootedops-github"; do
      if [[ -e "$DESTDIR$name" || -L "$DESTDIR$name" ]] &&
         [[ ! -L "$DESTDIR$name" || "$(readlink "$DESTDIR$name")" != *rootedops-github* ]]; then
        echo "refusing to replace $name: it is not a RootedOps link" >&2
        exit 1
      fi
    done
    install -d -m 0755 "${OWNER[@]}" "$DESTDIR$LIBEXEC" "$DESTDIR$LIBEXEC/shims" \
      "$DESTDIR$BIN" "$DESTDIR$(dirname "$UNIT")"
    install -d -m 0700 "${OWNER[@]}" "$DESTDIR$CONFIG_DIR"
    for file in omnigent_github_broker.py omnigent_github_client.py omnigent_github_host.py omnigent_gh_access.py \
      omnigent_github_launch.py agentworks_capacity.py agentworks_admission.py agentworks_sessions.py \
      agentworks_reclaim.py agentworks_retirement.py; do
      install -m 0755 "${OWNER[@]}" "$SOURCE/$file" "$DESTDIR$LIBEXEC/$file"
    done
    install -m 0644 "${OWNER[@]}" "$SOURCE/../config/agentworks/capacity.json" "$DESTDIR$LIBEXEC/capacity.json"
    install -m 0644 "${OWNER[@]}" "$SOURCE/../config/omnigent/rootedops-github-broker.service" "$DESTDIR$UNIT"
    install -m 0600 "${OWNER[@]}" "$SOURCE/../config/omnigent/github-broker.json.example" \
      "$DESTDIR$CONFIG_DIR/config.json.example"
    link "$LIBEXEC/omnigent_github_client.py" "$LIBEXEC/git-credential-rootedops"
    link "$LIBEXEC/omnigent_github_client.py" "$LIBEXEC/shims/gh"
    link "$LIBEXEC/omnigent_github_client.py" "$BIN/rootedops-workspace"
    link "$LIBEXEC/omnigent_github_broker.py" "$BIN/rootedops-github"
    python3 -B "$SOURCE/agentworks_release.py" stamp "$DESTDIR$LIBEXEC" >/dev/null
    echo "installed; create $CONFIG_DIR/config.json, then: systemctl daemon-reload &&" \
      "systemctl enable --now rootedops-github-broker"
    ;;
  --enable-gh-shim)
    [[ -e "$DESTDIR$LIBEXEC/shims/gh" || -L "$DESTDIR$LIBEXEC/shims/gh" ]] || { echo "install first" >&2; exit 1; }
    link "$LIBEXEC/shims/gh" "$BIN/gh"
    echo "gh shim enabled: unchanged outside managed workspaces"
    ;;
  --disable-gh-shim)
    unlink_ours "$BIN/gh"
    echo "gh shim disabled"
    ;;
  --uninstall)
    # A worker host service pointing at the removed launcher would not start again.
    dropins=("$DESTDIR"/home/*/.config/systemd/user/omnigent-host.service.d/rootedops-github.conf)
    if [[ -e "${dropins[0]}" ]]; then
      printf 'refusing to uninstall: remove the host launcher drop-in first: %s\n' "${dropins[@]}" >&2
      exit 1
    fi
    if [[ -z "$DESTDIR" ]]; then
      systemctl disable --now rootedops-github-broker 2>/dev/null || true
    fi
    for name in "$BIN/gh" "$BIN/rootedops-workspace" "$BIN/rootedops-github"; do
      unlink_ours "$name"
    done
    rm -rf "$DESTDIR$LIBEXEC"
    rm -f "$DESTDIR$UNIT"
    echo "removed; configuration, policy state, deploy keys and rootedops-gh were left in place"
    ;;
  *) usage ;;
esac
