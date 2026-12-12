#!/bin/bash
set -euo pipefail
exec python3 "$(dirname "${BASH_SOURCE[0]}")/mac_ai_handoff.py" "$@"
