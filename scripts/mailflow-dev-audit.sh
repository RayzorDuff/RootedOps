#!/usr/bin/env bash
# Audit the committed dependency manifests without changing the checkout or live services.
set -euo pipefail
[[ $# -eq 0 ]] || { echo "Usage: bash scripts/mailflow-dev-audit.sh"; exit 2; }
source "$(dirname "${BASH_SOURCE[0]}")/mailflow-dev-common.sh"
log="$DEV/logs/audit-$SHORT-$(date +%s).log"
name="mfdev-audit-$(date +%s)-$$"
cleanup() {
    docker rm -f "$name" >/dev/null 2>&1 || true
    kill "$KEEPALIVE" 2>/dev/null || true
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
echo "Revision $SHA; production dependency audit" | tee "$log"
git archive "$SHA" | docker run --name "$name" --rm -i --memory "$MEMORY" --cpus "$CPUS" node:22-alpine sh -ec '
  mkdir /workspace
  cd /workspace
  tar -xf -
  failed=0
  for component in backend frontend; do
    echo "=== $component: production dependency audit ==="
    (cd "$component" && npm audit --omit=dev --audit-level=high) || failed=1
  done
  exit "$failed"
' 2>&1 | tee -a "$log"
echo "Production dependency audit passed. Log: $log"
