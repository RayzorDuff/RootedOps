#!/usr/bin/env bash
# Check or stage an approved BookWorks original-HTML release as a WordPress draft. Never changes a published page.
set -Eeuo pipefail
mode=check previous=""
for argument in "$@"; do
  [[ "$previous" != --mode ]] || mode="$argument"
  [[ "$argument" != --mode=* ]] || mode="${argument#*=}"
  previous="$argument"
done
if [[ "$mode" != check && "$mode" != stage ]]; then
  echo "This command only checks and stages drafts; use promote_bookworks_original_html.sh for published pages." >&2
  exit 2
fi
exec python3 "$(dirname "${BASH_SOURCE[0]}")/bookworks_original_html.py" "$@"
