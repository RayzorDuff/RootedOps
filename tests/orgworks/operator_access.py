import base64
import hashlib
import json
import stat
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

org, mf = map(Path, sys.argv[1:3])
org_end, mf_end = (datetime.fromisoformat(item) for item in sys.argv[3:5])
operation = sys.argv[5]
expiration = min(org_end, mf_end)
if datetime.now(timezone.utc) >= expiration:
    sys.exit("Evaluation expired. Stop the remaining services and start a fresh evaluation.")
host = "rootedops@172.234.222.160"
org_access = json.loads((org / "operator-access.json").read_text())
native = org_access.get("native")
command = "tests/orgworks/operator-evaluation.sh" + (" native" if native else "")
forwards = [
    (18444, org / "appsmith.sock"), (18443, org / "panel.sock"),
    (9443, org / "authentik.sock"), (18445, mf / "mailflow.sock"),
    (19443, mf / "identity.sock"),
]
if native:
    forwards.append((18446, org / "viewer.sock"))
for _, socket in forwards:
    try:
        mode = socket.stat().st_mode
    except FileNotFoundError:
        sys.exit("Evaluation socket missing. Check status and start a fresh evaluation.")
    if not stat.S_ISSOCK(mode) or mode & 0o077:
        sys.exit("Evaluation socket is not owner-only.")
pins = []
for cert in (org / "server.crt", org / "certificate.pem", mf / "tls.pem"):
    key = subprocess.check_output(["openssl", "x509", "-in", cert, "-pubkey", "-noout"])
    der = subprocess.check_output(["openssl", "pkey", "-pubin", "-outform", "DER"], input=key)
    pins.append(base64.b64encode(hashlib.sha256(der).digest()).decode())
args = " \\\n".join(f'  -L "127.0.0.1:{port}:{socket}"' for port, socket in forwards)
editor_url = org_access["appsmith"]["url"]
org_url = native["url"] if native else editor_url
mf_url = json.loads((mf / "mailflow-access.json").read_text())["url"]
chrome = f"""open -na 'Google Chrome' --args \\
  --user-data-dir="$(mktemp -d /tmp/orgworks-chrome.XXXXXX)" \\
  --host-resolver-rules='MAP appsmith.orgworks.test 127.0.0.1, MAP panel.orgworks.test 127.0.0.1, MAP mailflow.orgworks.test 127.0.0.1, MAP auth-mailflow.orgworks.test 127.0.0.1, MAP accounts.google.com ~NOTFOUND' \\
  --ignore-certificate-errors-spki-list='{",".join(pins)}'"""
launcher = f'''#!/bin/sh
set -eu
if [ "$(date +%s)" -ge {int(expiration.timestamp())} ]; then
    printf '%s\n' 'Evaluation expired. Retrieve a fresh launcher after starting the evaluation.' >&2
    exit 1
fi
socket_dir=$(mktemp -d /tmp/orgworks-ssh.XXXXXX)
close_tunnel() {{
    ssh -S "$socket_dir/tunnel" -O exit {host} >/dev/null 2>&1 || true
    rmdir "$socket_dir" 2>/dev/null || true
}}
trap close_tunnel EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
ssh -o ExitOnForwardFailure=yes -o ControlMaster=yes -S "$socket_dir/tunnel" -fN \\
{args} {host}
{chrome} '{org_url}' '{mf_url}'
printf '%s\n' 'Keep this terminal open. Press Return to stop the local SSH tunnel.'
read -r reply
'''
def mountain(value):
    return value.astimezone(ZoneInfo("America/Denver")).strftime("%B %d, %Y at %I:%M:%S %p %Z")
access_urls = (
    f"Native published OrgWorks: {org_url}\nPrivate Appsmith developer editor: {editor_url}"
    if native else
    f"Native published OrgWorks: available through the separate native evaluation.\n"
    f"Private Appsmith reference page: {editor_url}"
)
org_instructions = (
    "Open Native published OrgWorks and sign in with either synthetic Authentik identity. "
    "Use the private Appsmith developer editor only for authoring. "
    "The standalone reference panel is available for comparison."
    if native else
    "Sign in to the private Appsmith reference page, then follow its Authentik sign-in link. "
    "Open the standalone reference panel if the browser blocks embedded cookies."
)
guide = f'''OrgWorks and MailFlow Test3 operator evaluation

Start the isolated pair from your Mac when ready. This command waits for both applications and writes fresh forwarding details:
ssh {host} 'cd /home/rootedops/RootedOps-OrgWorks && {command} start'

Check status or stop the pair with the same command and the status or stop argument.

Run this one-line launcher on your Mac to open both applications:
launch=$(mktemp /tmp/orgworks-operator.XXXXXX) && ssh {host} 'cd /home/rootedops/RootedOps-OrgWorks && {command} launcher' > "$launch" && sh "$launch"

Or open the tunnel in one Mac terminal:
ssh -o ExitOnForwardFailure=yes -N \\
{args} {host}

Launch Chrome in another Mac terminal:
{chrome}

{access_urls}
Standalone OrgWorks reference panel: https://panel.orgworks.test:18443/panel/
MailFlow: {mf_url}

Read the synthetic credentials privately in your terminal:
ssh {host} 'cat {org}/operator-access.json'
ssh {host} 'cat {mf}/mailflow-access.json'

{org_instructions}
Choose an organization and select services. Try a fresh synthetic address in its domain.
Run Dry run, then submit and approve. Use Request inventory to review status,
checkpoints and entitlements. User activation waits for user-side evidence.

The startup acceptance creates a synthetic Dank Mushrooms request through the selected OrgWorks interface, processes it with the worker, and hands its planned credential to the private broker. The broker creates a pending MailFlow assignment for a dedicated exact Authentik identity, then the fixture signs in as that identity and verifies attachment. The machine credential is disabled after startup checks. New sandbox requests can be planned and approved in OrgWorks, but their provider-side broker dispatch still needs an approved private binding and scoped credential.

MailFlow: Select Authentik and use the machine synthetic login to inspect the startup assignment. Use the existing or new synthetic credentials to inspect the unrelated accounts. Sign out to switch accounts. Use local_admin for native managed mailbox and machine credential administration. Keep external providers and Google consent outside this isolated evaluation.

Scheduled automatic cleanup in Mountain Time:
  MailFlow: {mountain(mf_end)}
  OrgWorks: {mountain(org_end)}

Close Chrome and end the local SSH tunnel when done. To stop and clean up the isolated evaluation early:
ssh {host} 'cd /home/rootedops/RootedOps-OrgWorks && {command} stop'
'''
print(launcher if operation == "launcher" else guide, end="")
