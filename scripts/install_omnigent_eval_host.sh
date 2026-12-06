#!/usr/bin/env bash
# Install an isolated Omnigent v0.24.0 host for the current Linux account.
# Run separately as ai-dank, ai-edanks, or ai-rooted; never run as root.
set -Eeuo pipefail
umask 077

mkdir -p -- "$HOME/.local/opt" "$HOME/.local/share"
for parent in "$HOME/.local" "$HOME/.local/opt" "$HOME/.local/share"; do
  [[ ! -L "$parent" ]] || { echo "Refusing symlinked Omnigent parent directory." >&2; exit 2; }
done

if [[ "${EUID}" == 0 ]]; then
  echo "Run this as the intended unprivileged native agent account." >&2
  exit 2
fi
[[ $# == 1 ]] || { echo "usage: $0 https://omnigent-evaluation-host" >&2; exit 2; }
server="$1"
[[ "$server" == https://* ]] || { echo "Evaluation server URL must use HTTPS." >&2; exit 2; }
command -v uv >/dev/null || { echo "Install uv for this account before running this script." >&2; exit 2; }

install_dir="$HOME/.local/opt/omnigent-eval-v0.24.0"
data_dir="$HOME/.local/share/omnigent-eval-v0.24.0"
for directory in "$install_dir" "$data_dir"; do
  if [[ -L "$directory" ]]; then
    echo "Refusing symlinked evaluation directory: $directory" >&2
    exit 2
  fi
  if [[ -e "$directory" ]]; then
    [[ -d "$directory" && "$(stat -c '%a' "$directory")" == 700 && "$(stat -c '%u' "$directory")" == "$(id -u)" ]] || {
      echo "Existing evaluation directory must be user-owned mode 0700: $directory" >&2
      exit 2
    }
  else
    mkdir -m 700 -- "$directory"
  fi
done

if [[ ! -x "$install_dir/bin/omnigent" || ! -x "$install_dir/bin/omni" ]]; then
  uv venv --python 3.12 "$install_dir"
  uv pip install --python "$install_dir/bin/python" \
    "git+https://github.com/omnigent-ai/omnigent.git@v0.24.0"
else
  version="$("$install_dir/bin/python" -c 'import importlib.metadata; print(importlib.metadata.version("omnigent"))')"
  [[ "$version" == "0.24.0" ]] || { echo "Unexpected existing Omnigent version in isolated evaluation directory." >&2; exit 2; }
fi

# Keep server login and host identity in an evaluation-only data directory,
# separate from any existing Omnigent profile for this Linux user.
export OMNIGENT_DATA_DIR="$data_dir"
"$install_dir/bin/omnigent" login "$server"
"$install_dir/bin/omni" host enable
"$install_dir/bin/omni" host status
