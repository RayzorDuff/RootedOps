#!/usr/bin/env bash
# Install and register a pinned Omnigent v0.24.0 native host for the current
# unprivileged Linux account (for example ai-dank, ai-edanks, or ai-rooted).
# Delegates authentication and per-user service management to upstream Omnigent.
# Never run as root or copy provider credentials into the Omnigent server.
set -Eeuo pipefail
umask 077

OMNIGENT_VERSION="0.24.0"
OMNIGENT_TAG="v${OMNIGENT_VERSION}"

if [[ "${EUID}" == 0 ]]; then
  echo "Run this as the intended unprivileged native agent account, not root." >&2
  exit 2
fi
[[ $# == 1 ]] || { echo "usage: $0 https://omnigent.example.net" >&2; exit 2; }
server="$1"
[[ "$server" == https://* ]] || { echo "Omnigent server URL must use HTTPS." >&2; exit 2; }
command -v uv >/dev/null || { echo "Install uv for this account before running this script." >&2; exit 2; }

mkdir -p -- "$HOME/.local/opt"
for parent in "$HOME/.local" "$HOME/.local/opt"; do
  [[ ! -L "$parent" ]] || { echo "Refusing symlinked Omnigent parent directory: $parent" >&2; exit 2; }
done

install_dir="$HOME/.local/opt/omnigent-${OMNIGENT_TAG}"
data_dir="${OMNIGENT_DATA_DIR:-$HOME/.omnigent}"
for directory in "$install_dir" "$data_dir"; do
  if [[ -L "$directory" ]]; then
    echo "Refusing symlinked Omnigent directory: $directory" >&2
    exit 2
  fi
  if [[ -e "$directory" ]]; then
    [[ -d "$directory" && "$(stat -c '%a' "$directory")" == 700 && "$(stat -c '%u' "$directory")" == "$(id -u)" ]] || {
      echo "Existing Omnigent directory must be user-owned mode 0700: $directory" >&2
      exit 2
    }
  else
    mkdir -m 700 -- "$directory"
  fi
done

if [[ ! -x "$install_dir/bin/omnigent" || ! -x "$install_dir/bin/omni" ]]; then
  uv venv --python 3.12 "$install_dir"
  # The Docker control plane serves the SPA; native workers need no web build.
  OMNIGENT_SKIP_WEB_UI=true uv pip install --python "$install_dir/bin/python" \
    "git+https://github.com/omnigent-ai/omnigent.git@${OMNIGENT_TAG}"
else
  version="$("$install_dir/bin/python" -c 'import importlib.metadata; print(importlib.metadata.version("omnigent"))')"
  [[ "$version" == "$OMNIGENT_VERSION" ]] || {
    echo "Unexpected existing Omnigent version ($version) in $install_dir; expected $OMNIGENT_VERSION." >&2
    exit 2
  }
fi

export OMNIGENT_DATA_DIR="$data_dir"
"$install_dir/bin/omnigent" login "$server"
"$install_dir/bin/omni" host enable --server "$server"
"$install_dir/bin/omni" host status
