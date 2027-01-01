#!/usr/bin/env bash
# Update, preview, adopt or roll back a published BookWorks original-HTML page in place. Never creates a page.
set -Eeuo pipefail
mode="" previous=""
for argument in "$@"; do
  [[ "$previous" != --mode ]] || mode="$argument"
  [[ "$argument" != --mode=* ]] || mode="${argument#*=}"
  previous="$argument"
done
case "$mode" in
  check|preview|adopt|promote|rollback) ;;
  *) echo "Usage: bash scripts/promote_bookworks_original_html.sh --mode check|preview|adopt|promote|rollback --release DIR ..." >&2; exit 2 ;;
esac
exec python3 "$(dirname "${BASH_SOURCE[0]}")/bookworks_original_html.py" "$@"
