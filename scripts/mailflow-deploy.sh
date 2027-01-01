#!/usr/bin/env bash
# Operator-only deployment entry point. Default is read-only preflight/pull.
set -euo pipefail
[[ $# -ge 2 && $# -le 3 && $2 =~ ^[a-f0-9]{40}$ ]] || { echo 'Usage: bash scripts/mailflow-deploy.sh ENV_FILE SOURCE_SHA [--apply]'; exit 2; }
[[ ${3:-} == '' || $3 == --apply ]] || exit 2
root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
env_file=$(realpath "$1")
source_sha=$2
umask 077
receipt_dir="${MAILFLOW_DEV_DIR:-$HOME/mailflow-dev}/releases/$source_sha"
mkdir -p "$receipt_dir"
receipt="$receipt_dir/deploy-check-$(date +%s)-$$.json"
sudo python3 "$root/scripts/mailflow_release.py" --env-file "$env_file" --source-sha "$source_sha" --output "$receipt"
sudo chown "$(id -u):$(id -g)" "$receipt"
if [[ ${3:-} == --apply ]]; then
    sudo docker compose --env-file "$env_file" -f "$root/docker/docker-compose.yml" --profile mail up -d --no-deps mailflow-backend mailflow-frontend
    echo 'Selected MailFlow application containers updated; complete the approved verification runbook.'
else
    echo "Preflight passed. Receipt: $receipt. No services started."
fi
