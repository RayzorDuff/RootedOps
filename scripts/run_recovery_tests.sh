#!/usr/bin/env bash
# Run the recovery tests with sudo, systemctl and docker replaced by stubs that fail.
#
# Recovery code can fence or stop live services. A test that forgets to mock such a call must
# fail here instead of running it on the host, so use this entry point on any real machine.
set -euo pipefail

repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
guard=$(mktemp -d)
trap 'rm -rf "$guard"' EXIT
for name in sudo systemctl docker; do
  printf '#!/bin/sh\necho "%s $*" >> "%s/calls"\nexit 97\n' "$name" "$guard" > "$guard/$name"
  chmod +x "$guard/$name"
done

status=0
cd "$repo"
PYTHONDONTWRITEBYTECODE=1 PATH="$guard:$PATH" \
  python3 -m unittest discover -s tests -p 'test_*recovery*.py' "$@" || status=$?
if [[ -s "$guard/calls" ]]; then
  echo "Refused: a test tried to run a privileged host command:" >&2
  cat "$guard/calls" >&2
  status=1
fi
exit "$status"
