#!/usr/bin/env bash
# Install Omnigent's pinned native host CLI for the current Linux account.
# Run separately as ai-dank, ai-edanks, or ai-rooted; never run as root.
set -Eeuo pipefail

if [[ "${EUID}" == 0 ]]; then
  echo "Run this as the intended unprivileged native agent account." >&2
  exit 2
fi
[[ $# == 1 ]] || { echo "usage: $0 https://omnigent-evaluation-host" >&2; exit 2; }
server="$1"
[[ "$server" == https://* ]] || { echo "Evaluation server URL must use HTTPS." >&2; exit 2; }
command -v uv >/dev/null || { echo "Install uv for this account before running this script." >&2; exit 2; }

uv tool install --python 3.12 "git+https://github.com/omnigent-ai/omnigent.git@v0.24.0"
# Sign in interactively through the evaluation Authentik application.
# This stores the native Omnigent host credential only in this Linux account.
omnigent login "$server"
# Upstream installs a per-user system service; it does not need Docker access.
omni host enable
omni host status
