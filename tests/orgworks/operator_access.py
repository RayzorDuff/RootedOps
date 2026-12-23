"""Generate bounded operator access instructions and local Mac launcher."""

import base64
import hashlib
import json
import os
import shlex
import stat
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo


DEFAULT_HOST = "rootedops@appsmith-test3.dankmushrooms.net"


def mountain(value):
    return value.astimezone(ZoneInfo("America/Denver")).strftime("%B %d, %Y at %I:%M:%S %p %Z")


def spki_pin(cert_path):
    key = subprocess.check_output(["openssl", "x509", "-in", str(cert_path), "-pubkey", "-noout"])
    der = subprocess.check_output(["openssl", "pkey", "-pubin", "-outform", "DER"], input=key)
    return base64.b64encode(hashlib.sha256(der).digest()).decode()


def validate_sockets(forwards):
    for _, socket in forwards:
        try:
            mode = socket.stat().st_mode
        except FileNotFoundError:
            raise SystemExit("Evaluation socket missing. Check status and start a fresh evaluation.")
        if not stat.S_ISSOCK(mode) or mode & 0o077:
            raise SystemExit("Evaluation socket is not owner-only.")


def render_output(
    org,
    mf,
    org_end,
    mf_end,
    operation,
    checkout_dir,
    *,
    host=DEFAULT_HOST,
    now=None,
    pin_reader=spki_pin,
    check_sockets=True,
):
    org = Path(org)
    mf = Path(mf)
    checkout = str(Path(checkout_dir))
    current_time = now if now is not None else datetime.now(timezone.utc)
    expiration = min(org_end, mf_end)
    if current_time >= expiration:
        raise SystemExit("Evaluation expired. Stop the remaining services and start a fresh evaluation.")

    org_access = json.loads((org / "operator-access.json").read_text())
    native = org_access.get("native")
    command = "tests/orgworks/operator-evaluation.sh" + (" native" if native else "")
    cd_command = f"cd {shlex.quote(checkout)} && {command}"

    forwards = [
        (18444, org / "appsmith.sock"),
        (18443, org / "panel.sock"),
        (9443, org / "authentik.sock"),
        (18445, mf / "mailflow.sock"),
        (19443, mf / "identity.sock"),
    ]
    if native:
        forwards.append((18446, org / "viewer.sock"))
    if check_sockets:
        validate_sockets(forwards)

    pins = [pin_reader(cert) for cert in (org / "server.crt", org / "certificate.pem", mf / "tls.pem")]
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
    printf '%s\\n' 'Evaluation expired. Retrieve a fresh launcher after starting the evaluation.' >&2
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
printf '%s\\n' 'Keep this terminal open. Press Return to stop the local SSH tunnel.'
read -r reply
'''

    if operation == "launcher":
        return launcher

    access_urls = (
        f"Native published OrgWorks (Authentik SSO): {org_url}\n"
        f"Private Appsmith developer editor (local Appsmith login): {editor_url}"
        if native else
        f"Native published OrgWorks: available through the separate native evaluation.\n"
        f"Private Appsmith reference page (local Appsmith login): {editor_url}"
    )

    org_json = str(org / "operator-access.json")
    mf_json = str(mf / "mailflow-access.json")
    org_cred_cmd = (
        f"ssh {host} 'python3 -c \"import json,sys; d=json.load(open(sys.argv[1])); "
        "print(\\\"=== OrgWorks Synthetic Credentials ===\\\"); "
        "print(\\\"Private Appsmith developer (LOCAL Appsmith login):\\\", d[\\\"appsmith\\\"][\\\"username\\\"], \\\"/\\\", d[\\\"appsmith\\\"][\\\"password\\\"]); "
        "print(\\\"Global OrgWorks admin (AUTHENTIK SSO):\\\", d[\\\"authentik\\\"][\\\"global\\\"][0], \\\"/\\\", d[\\\"authentik\\\"][\\\"global\\\"][1]); "
        "print(\\\"Restricted Dank Mushrooms admin (AUTHENTIK SSO):\\\", d[\\\"authentik\\\"][\\\"restricted\\\"][0], \\\"/\\\", d[\\\"authentik\\\"][\\\"restricted\\\"][1])\" "
        f"{shlex.quote(org_json)}'"
    )
    mf_cred_cmd = (
        f"ssh {host} 'python3 -c \"import json,sys; d=json.load(open(sys.argv[1])); u=d[\\\"users\\\"]; la=d[\\\"local_admin\\\"]; "
        "print(\\\"=== MailFlow Synthetic Credentials ===\\\"); "
        "print(\\\"MailFlow local administrator (LOCAL MailFlow login — NOT Authentik):\\\", la[\\\"username\\\"], \\\"/\\\", la[\\\"password\\\"]); "
        "print(\\\"MailFlow provisioned recipient (AUTHENTIK SSO — machine):\\\", u[\\\"machine\\\"][\\\"username\\\"], \\\"/\\\", u[\\\"machine\\\"][\\\"password\\\"]); "
        "print(\\\"MailFlow existing identity (AUTHENTIK SSO — existing):\\\", u[\\\"existing\\\"][\\\"username\\\"], \\\"/\\\", u[\\\"existing\\\"][\\\"password\\\"]); "
        "print(\\\"MailFlow new identity (AUTHENTIK SSO — new):\\\", u[\\\"new\\\"][\\\"username\\\"], \\\"/\\\", u[\\\"new\\\"][\\\"password\\\"])\" "
        f"{shlex.quote(mf_json)}'"
    )

    org_instructions = (
        "1. Open Native published OrgWorks and sign in via Authentik SSO using either the global or restricted OrgWorks administrator.\n"
        "2. Use the Private Appsmith developer editor ONLY for developer authoring (sign in with the separate local Appsmith developer account).\n"
        "3. In editor preview, OrgWorks intentionally explains that gateway transport is disconnected; run operations on the published Authentik-protected URL."
        if native else
        "1. Sign in to the Private Appsmith reference page with the local Appsmith developer account, then follow its Authentik sign-in link.\n"
        "2. Open the standalone reference panel if the browser blocks embedded cookies."
    )

    guide = f'''OrgWorks and MailFlow Test3 operator evaluation
Active development checkout: {checkout}

== Lifecycle commands (run from your Mac) ==
Start the isolated pair (validates prerequisites, shows progress, prints fresh access details):
ssh {host} '{cd_command} start'

Inspect evaluation state (starting / ready / failed / expired / inactive):
ssh {host} '{cd_command} status'

Stop and clean up early:
ssh {host} '{cd_command} stop'

== Launch local tunnel + isolated Chrome ==
One-line launcher (opens SSH tunnel and Chrome with both applications):
launch=$(mktemp /tmp/orgworks-operator.XXXXXX) && ssh {host} '{cd_command} launcher' > "$launch" && sh "$launch"

Or open the SSH tunnel manually in one Mac terminal:
ssh -o ExitOnForwardFailure=yes -N \\
{args} {host}

And launch isolated Chrome in another Mac terminal:
{chrome}

== Evaluation URLs ==
{access_urls}
Standalone OrgWorks reference panel (comparison only, Authentik SSO): https://panel.orgworks.test:18443/panel/
MailFlow evaluation: {mf_url}

== Operator testing accounts (Local login vs Authentik SSO) ==
1. Private Appsmith developer account [LOCAL Appsmith login]
   - Where: Private Appsmith developer editor ({editor_url})
   - Purpose: Inspect or edit native widgets in Appsmith CE. Do NOT use this account for Authentik SSO.
2. Global OrgWorks Authentik administrator [AUTHENTIK SSO login]
   - Where: Native published OrgWorks ({org_url})
   - Purpose: Authorized for both Dank Mushrooms, LLC (dank) and Rooted Psyche (psyche).
3. Restricted Dank Mushrooms OrgWorks administrator [AUTHENTIK SSO login]
   - Where: Native published OrgWorks ({org_url})
   - Purpose: Authorized for Dank Mushrooms, LLC (dank) only; Rooted Psyche is denied (403).
4. MailFlow existing and new identities [AUTHENTIK SSO login — click "Sign in with Authentik"]
   - Where: MailFlow ({mf_url})
   - Purpose: Verify unrelated existing and newly admitted regular MailFlow accounts remain isolated.
5. MailFlow provisioned recipient identity [AUTHENTIK SSO login — click "Sign in with Authentik"]
   - Where: MailFlow ({mf_url}) (key: users.machine)
   - Purpose: Inspect the startup-provisioned OrgWorks synthetic mailbox attached by the private broker.
6. MailFlow local administrator [LOCAL MailFlow login — email/password form, NOT Authentik]
   - Where: MailFlow ({mf_url}) (key: local_admin)
   - Purpose: Inspect Settings -> Administration -> Managed Mailboxes and Machine Credentials.

== Retrieve private synthetic credentials in your terminal (never published) ==
Formatted OrgWorks credentials:
{org_cred_cmd}

Formatted MailFlow credentials:
{mf_cred_cmd}

Raw private JSON files (optional):
ssh {host} 'cat {org}/operator-access.json'
ssh {host} 'cat {mf}/mailflow-access.json'

== Operator testing workflow ==
{org_instructions}
- In OrgWorks, verify all 10 sections: Organization & authenticated operator, Person & organizational account, Service selection, Provisioning preview, Request inventory, Provisioning status & required actions, Entitlements, Credential management, Request history, and Offboarding.
- Try a fresh synthetic address in the active organization domain (dankmushrooms.net or rootedpsyche.org), run Dry run, submit, approve, inspect Request inventory, and review offboarding confirmation details before revoking.
- User activation steps wait for user-side evidence and are not attested by OrgWorks.
- Startup acceptance already created a synthetic Dank Mushrooms request, processed it through n8n, dispatched its approved credential to MailFlow via the private broker, and attached it on first login of the MailFlow provisioned recipient (machine). The startup machine credential is invalidated afterward; new sandbox requests can be planned and approved in OrgWorks without live external provider mutations.
- MailFlow includes four pre-configured synthetic Google OAuth applications under Settings -> Administration -> Email providers (use MailFlow local administrator): (1) Default (`synthetic-personal.apps.googleusercontent.com`, enabled, unused), (2) Synthetic organizational OAuth (`synthetic-organization.apps.googleusercontent.com`, enabled, associated with 1 disabled synthetic mailbox for delete-protection and replacement testing), (3) Synthetic replacement Workspace (`synthetic-replacement.apps.googleusercontent.com`, enabled, unused, eligible replacement target), and (4) Synthetic legacy disabled (`synthetic-legacy.apps.googleusercontent.com`, disabled, unused).
- Sign out between accounts when testing different Authentik or local identities. Keep live providers and Google consent outside this isolated evaluation.

== Scheduled automatic cleanup (Mountain Time) ==
  MailFlow: {mountain(mf_end)}
  OrgWorks: {mountain(org_end)}

Close Chrome and stop the local SSH tunnel when done.
'''
    return guide


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if len(args) not in (5, 6):
        raise SystemExit("Usage: operator_access.py <org_dir> <mf_dir> <org_end_iso> <mf_end_iso> <access|launcher> [checkout_dir]")
    org, mf = Path(args[0]), Path(args[1])
    org_end, mf_end = datetime.fromisoformat(args[2]), datetime.fromisoformat(args[3])
    operation = args[4]
    checkout_dir = Path(args[5]) if len(args) == 6 else Path(__file__).resolve().parents[2]
    host = os.environ.get("ORGWORKS_OPERATOR_HOST", DEFAULT_HOST)
    output = render_output(org, mf, org_end, mf_end, operation, checkout_dir, host=host)
    print(output, end="")


if __name__ == "__main__":
    main()
