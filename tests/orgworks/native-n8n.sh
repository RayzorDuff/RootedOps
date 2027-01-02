#!/bin/sh
set -eu
cd "$(dirname "$0")/../.."
image=${ORGWORKS_N8N_IMAGE:-n8nio/n8n@sha256:ad20607cdd24bac004ec44804b6b8ded9a2fbf92ed46c4496bf007762c883af2}
output=$(mktemp /tmp/orgworks-n8n.XXXXXXXX)
trap 'rm -f -- "$output"' EXIT
trap 'exit 1' HUP INT TERM
# On Test3 run this script with sudo to access the local Docker daemon.
if ! docker run --rm --pull never --network none --entrypoint sh \
    -v "$PWD/n8n:/fixtures:ro" "$image" -ec '
        export N8N_DIAGNOSTICS_ENABLED=false N8N_VERSION_NOTIFICATIONS_ENABLED=false
        export EXECUTIONS_DATA_SAVE_ON_ERROR=none EXECUTIONS_DATA_SAVE_ON_SUCCESS=none
        export EXECUTIONS_DATA_SAVE_MANUAL_EXECUTIONS=false
        n8n import:workflow --input=/fixtures/orgworks-synthetic-mailbox.json
        n8n import:workflow --input=/fixtures/orgworks-synthetic-provisioning.json
        n8n publish:workflow --id=OrgWorksMock0001
        n8n execute --id=OrgWorksMock0002 --rawOutput
    ' >"$output" 2>&1
then
    python3 - "$output" <<'PY'
from pathlib import Path
import sys
for line in Path(sys.argv[1]).read_text().splitlines():
    if line.startswith(("Error executing", "Error:", "No workflow", " ›")):
        print(line)
PY
    exit 1
fi
python3 - "$output" <<'PY'
import json
from pathlib import Path
import sys
import uuid

output = Path(sys.argv[1]).read_text()
for line_start in (index + 1 for index, char in enumerate(output) if char == "\n"):
    if output[line_start:line_start + 1] != "{":
        continue
    try:
        result, _ = json.JSONDecoder().raw_decode(output[line_start:])
        run_data = result["data"]["resultData"]["runData"]
    except (ValueError, KeyError):
        continue
    assert result["status"] == "success"
    rows = run_data["Run synthetic adapter"][0]["data"]["main"][0]
    receipts = [item["json"] for item in rows]
    assert sorted(row["provider"] for row in receipts) == ["google_workspace", "purelymail"]
    for row in receipts:
        assert set(row) == {"mode", "provider", "state", "reference"}
        assert row["mode"] == "synthetic" and row["state"] == "completed"
        uuid.UUID(row["reference"])
    print("OrgWorks n8n synthetic parent and mailbox adapter passed for both profiles")
    break
else:
    raise SystemExit("n8n execution result missing")
PY
