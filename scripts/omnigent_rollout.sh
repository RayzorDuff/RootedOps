#!/usr/bin/env bash
# Repeatable Omnigent rollout entry point. All logic and safeguards live in omnigent_rollout.py
# (tested by tests/test_omnigent_rollout.py); this wrapper only enforces the operator context.
#
#   bash scripts/omnigent_rollout.sh plan    --approved-sha SHA [--allow-first-install] [--allow-postgres-recreate]
#   bash scripts/omnigent_rollout.sh apply   --approved-sha SHA [--allow-first-install] [--allow-postgres-recreate]
#   bash scripts/omnigent_rollout.sh verify
#   bash scripts/omnigent_rollout.sh rollback --receipt ID      # configuration rollback only
#   bash scripts/omnigent_rollout.sh recover                    # after an interrupted apply
#   bash scripts/omnigent_rollout.sh backup [--online]
#   bash scripts/omnigent_rollout.sh restore-check --backup DIR # isolated database restore acceptance
#   bash scripts/omnigent_rollout.sh storage [--keep N] [--min-age-days D] [--verify-hashes]  # read-only; deletes nothing
#
# The private config is read from $ROOTEDOPS_OMNIGENT_ROLLOUT_CONFIG (default ~/.config/rootedops/omnigent-rollout.json,
# mode 0600; see docs/operations/omnigent.md). "--plan" is accepted for compatibility with the earlier scaffold.
set -euo pipefail
umask 077
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
[[ "$(id -u)" != 0 ]] || { echo "Run as the repository operator, not root" >&2; exit 2; }
[[ $# -ge 1 ]] || { sed -n '2,14p' "${BASH_SOURCE[0]}" >&2; exit 2; }
cmd="$1"; shift
[[ "$cmd" != "--plan" ]] || cmd="plan"
case "$cmd" in
  plan|apply|verify|rollback|recover|backup|restore-check|storage) ;;
  *) echo "Unknown operation: $cmd" >&2; exit 2;;
esac
cd "$ROOT"
exec python3 "$ROOT/scripts/omnigent_rollout.py" "$cmd" "$@"
