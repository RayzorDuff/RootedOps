#!/usr/bin/env python3
"""Operator-supervised AgentWorks 0.1.2 CLI smoke test (Omnigent 0.24.0).
Defaults to read-only discovery and broker grant preview. Run as Linode operator.
No existing session, GitHub policy, provider login or service is changed.
"""
import argparse
import base64
import getpass
import datetime
import json
import os
import pathlib
import pwd
import re
import secrets
import shlex
import stat
import subprocess
import sys
import time
import tempfile
import urllib.error
import urllib.parse
import urllib.request

ACCOUNT = "ai-rooted"
REPO = "RayzorDuff/RootedOps"
BASE = "https://omnigent.dankmushrooms.net"
HELPER = "/usr/local/libexec/rootedops-github/git-credential-rootedops"
PATH = "/usr/local/bin:/usr/bin:/bin"
ID = re.compile(r"^[A-Za-z0-9_-]{4,128}$")
SHA = re.compile(r"^[0-9a-f]{40}$")


class Stop(RuntimeError):
    pass


def require(ok, msg):
    if not ok:
        raise Stop(msg)


def run(argv, timeout=90):
    try:
        r = subprocess.run(argv, text=True, capture_output=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise Stop(f"{argv[0]} failed or timed out ({type(e).__name__})") from None
    require(r.returncode == 0, f"{argv[0]} failed (exit {r.returncode}); inspect locally, do not paste credentials")
    return r.stdout.strip()


def broker(*args):
    return json.loads(run(["rootedops-github", *args]))


def private_token(path):
    p = pathlib.Path(path).expanduser()
    require(not p.is_symlink(), "Token file must not be a symlink")
    p = p.resolve()
    require(".omnigent" not in p.parts, "Use a dedicated operator device-grant token, not Omnigent's internal store")
    try:
        s = p.stat()
    except FileNotFoundError:
        raise Stop(f"Operator token file missing: {p}. Obtain a device-grant token through your approved procedure.") from None
    require(stat.S_ISREG(s.st_mode) and s.st_uid == os.geteuid() and stat.S_IMODE(s.st_mode) == 0o600,
            "Token must be an operator-owned regular mode-0600 file")
    t = p.read_text().strip()
    require(bool(t) and len(t) <= 8192 and not any(x.isspace() for x in t), "Invalid token file")
    # An unverified JWT expiry is only a diagnostic. The server still authenticates.
    if token_expired(t):
        raise Stop("Operator access token appears expired. Run --authorize to obtain a fresh browser-approved token.")
    return t


def token_expired(token, now=None):
    try:
        payload = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        exp = claims.get("exp")
        return isinstance(exp, (int, float)) and exp <= (time.time() if now is None else now)
    except (ValueError, IndexError, TypeError, AttributeError):
        return False


def store_token(path, token):
    """Atomic mode-0600 replacement, never write into an app credential store."""
    p = pathlib.Path(path).expanduser()
    require(not p.is_symlink(), "Refusing token symlink")
    p = p.resolve()
    require(".omnigent" not in p.parts, "Refusing app credential store")
    p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    parent = p.parent.stat()
    require(parent.st_uid == os.geteuid() and not stat.S_IMODE(parent.st_mode) & 0o022,
            "Token directory must be operator-owned and not group/world writable")
    if p.exists():
        st = p.stat()
        require(stat.S_ISREG(st.st_mode) and st.st_uid == os.geteuid()
                and stat.S_IMODE(st.st_mode) == 0o600, "Existing token file is unsafe")
    fd, tmp = tempfile.mkstemp(prefix=".omnigent-token-", dir=p.parent)
    try:
        with os.fdopen(fd, "w") as f:
            f.write(token + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kw):
        return None


class API:
    def __init__(self, token):
        self.token = token
        self.opener = urllib.request.build_opener(NoRedirect())

    def call(self, method, path, data=None, timeout=30, public=False):
        headers = {"Accept": "application/json", "User-Agent": "RootedOps-CLI-smoke/0.1"}
        if not public:
            headers["Authorization"] = "Bearer " + self.token
        if data is not None:
            headers["Content-Type"] = "application/json"
        r = urllib.request.Request(BASE + path, headers=headers, method=method,
                                   data=None if data is None else json.dumps(data).encode())
        try:
            with self.opener.open(r, timeout=timeout) as response:
                b = response.read(8 * 1024 * 1024 + 1)
                require(len(b) <= 8 * 1024 * 1024, "API response too large")
                if not b:
                    return {}
                return json.loads(b)
        except urllib.error.HTTPError as e:
            hint = "; obtain a fresh browser-approved operator token with --authorize" if e.code == 401 else ""
            raise Stop(f"{method} {path}: HTTP {e.code}{hint}; no fallback or retry of writes") from None
        except (OSError, ValueError) as e:
            raise Stop(f"{method} {path}: {type(e).__name__}; outcome may be uncertain") from None

    def get(self, path):
        return self.call("GET", path)

    def post(self, path, payload, timeout=30):
        return self.call("POST", path, payload, timeout=timeout)

    def shell(self, session, command, timeout=90):
        r = self.post(f"/v1/sessions/{session}/resources/environments/default/shell",
                      {"command": command, "timeout": timeout}, timeout=timeout + 30)
        require(r.get("exit_code") == 0, "Runner shell failed; inspect the session in Omnigent")
        return r.get("stdout", "").strip()


def oauth_request(path, secret, payload, form=False):
    require(path in ("/oauth/device/authorize", "/oauth/token"), "Unsupported OAuth endpoint")
    headers = {"Accept": "application/json", "User-Agent": "RootedOps-CLI-smoke/0.2",
               "X-Omnigent-Client-Secret": secret,
               "Content-Type": "application/x-www-form-urlencoded" if form else "application/json"}
    encoded = urllib.parse.urlencode(payload) if form else json.dumps(payload)
    req = urllib.request.Request(BASE + path, method="POST", headers=headers, data=encoded.encode())
    opener = urllib.request.build_opener(NoRedirect())
    try:
        with opener.open(req, timeout=30) as response:
            return json.loads(response.read(65536))
    except urllib.error.HTTPError as e:
        try:
            code = json.loads(e.read(4096)).get("error")
        except (ValueError, AttributeError):
            code = None
        if code in {"authorization_pending", "slow_down"}:
            return {"error": code}
        # Never emit server response bodies or secrets.
        raise Stop(f"{path}: HTTP {e.code} ({code if code in {'invalid_client', 'invalid_grant', 'access_denied', 'expired_token', 'unsupported_grant_type'} else 'request refused'})") from None
    except (OSError, ValueError) as e:
        raise Stop(f"{path}: {type(e).__name__}; no automatic retry") from None


def authorize_token(path, secret):
    """One explicitly requested browser consent; no grant or session launch."""
    require(len(secret) >= 32 and not any(x.isspace() for x in secret),
            "Expected configured device client secret (at least 32 characters)")
    result = oauth_request("/oauth/device/authorize", secret, {"client_id": "rootedops-operator-cli-smoke"})
    device = result.get("device_code")
    code = result.get("user_code")
    uri = result.get("verification_uri")
    require(isinstance(device, str) and device and isinstance(code, str)
            and re.fullmatch(r"[A-Z0-9-]{4,20}", code)
            and uri == BASE + "/oauth/device", "Unexpected device authorization response")
    interval = max(5, int(result.get("interval", 5)))
    expires = min(600, int(result.get("expires_in", 600)))
    require(0 < expires and interval <= expires, "Invalid device authorization lifetime")
    print(f"Open {uri} in your own browser and enter code: {code}", flush=True)
    print("Approve only rootedops-operator-cli-smoke from this terminal. Waiting for consent...", flush=True)
    deadline = time.monotonic() + expires
    while time.monotonic() + interval < deadline:
        time.sleep(interval)
        issued = oauth_request("/oauth/token", secret,
                              {"grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                               "device_code": device}, form=True)
        if issued.get("error") == "authorization_pending":
            continue
        if issued.get("error") == "slow_down":
            interval += 5
            continue
        token = issued.get("access_token")
        require(issued.get("token_type") == "Bearer" and isinstance(token, str)
                and 0 < len(token) <= 8192 and not any(c.isspace() for c in token),
                "Unexpected token response")
        # Confirm the new token actually authorizes native discovery before replacing the file.
        API(token).get("/v1/hosts")
        store_token(path, token)
        print("Fresh access token saved privately. The pinned server issues one-hour access tokens.")
        print("No refresh token retained; repeat consent when the access token expires.")
        return
    raise Stop("Device consent timed out; initiate a new request")


def worker(home, command, *args, timeout=90):
    # No personal tokens, inherited Git credentials, or operator environment forwarded.
    return run(["sudo", "-n", "-u", ACCOUNT, "-H", "--", "env", "-i",
                f"HOME={home}", f"USER={ACCOUNT}", f"LOGNAME={ACCOUNT}", f"PATH={PATH}",
                "GIT_CONFIG_GLOBAL=/dev/null", "GIT_CONFIG_NOSYSTEM=1",
                "GIT_TERMINAL_PROMPT=0", "GIT_SSH_COMMAND=/bin/false",
                "bash", "-c", command, "worker", *args], timeout=timeout)


def choose_host(api, mapping):
    ids = [k for k, v in mapping.items() if v == ACCOUNT]
    require(len(ids) == 1 and ID.fullmatch(ids[0]), "Expected exactly one configured ai-rooted host")
    host = next((h for h in api.get("/v1/hosts").get("hosts", [])
                 if h.get("host_id", h.get("id")) == ids[0]), None)
    require(host and host.get("status") == "online", "Configured ai-rooted host is not online")
    require((host.get("configured_harnesses") or {}).get("claude-native") is True,
            "Host does not report configured claude-native; inspect discovery")
    return ids[0]


def choose_agent(api):
    agents, after = [], None
    for _ in range(50):
        path = "/v1/agents?limit=100" + ("&after=" + urllib.parse.quote(after, safe="") if after else "")
        page = api.get(path)
        require(isinstance(page.get("data"), list), "Unexpected agent listing")
        agents.extend(page["data"])
        if not page.get("has_more"):
            break
        after = page.get("last_id")
        require(isinstance(after, str) and after, "Agent listing incomplete")
    else:
        raise Stop("Agent listing too large")
    candidates = [a for a in agents if a.get("builtin") and a.get("harness") == "claude-native"
                  and not str(a.get("name", "")).startswith("ro-")]
    wrappers = [a for a in candidates if str(a.get("name", "")).endswith("-native-ui")]
    candidates = wrappers or candidates
    require(len(candidates) == 1 and ID.fullmatch(str(candidates[0].get("id", ""))),
            "Cannot identify one native Claude wrapper; inspect discovery")
    return candidates[0]["id"]


def verify_report(report, allow_missing_harness):
    require(report.get("verdict") in ("READY", "UNVERIFIED"), "DEGRADED or invalid readiness verdict")
    checks = report.get("checks")
    require(isinstance(checks, list) and checks, "Readiness check missing")
    allowed = {"approval"} | ({"harness process"} if allow_missing_harness else set())
    for check in checks:
        require(check.get("state") in {"ok", "note", "unknown"}, "Failed, warned, or invalid readiness item")
        if check["state"] == "unknown":
            require(check.get("check") in allowed, f"Unexpected unknown check: {check.get('check')}")
    for key in ("managed routing", "host launcher", "connector settings", "assignment", "session binding"):
        require(any(c.get("check") == key and c.get("state") == "ok" for c in checks), f"Missing pass: {key}")
    for key in ("RootedOps origin", "RootedOps git credential", "RootedOps git fetch", "RootedOps gh read"):
        require(any(c.get("check") == key and c.get("state") == "ok" for c in checks), f"Missing pass: {key}")
    if not allow_missing_harness:
        require(any(c.get("check") == "harness process" and c.get("state") == "ok" for c in checks),
                "Claude process not verified")


def verify_binding(api, session, checkout, assignment, commit):
    info = api.get(f"/v1/sessions/{session}?include_items=false&include_live_status=false")
    require(info.get("workspace") == checkout, "Session workspace mismatch")
    plain = api.shell(session, "id -un")
    require(plain == ACCOUNT, "Runner account mismatch")
    q = shlex.quote(checkout)
    head = api.shell(session, f"cd {q} && git rev-parse HEAD")
    require(head == commit, "Session revision differs from approved checkout")
    held = json.loads(api.shell(session, f"cd {q} && rootedops-workspace status"))
    a = held.get("assignment") or {}
    require(held.get("managed") and a.get("id") == assignment and a.get("session_id") == session
            and a.get("account") == ACCOUNT and a.get("state") == "active"
            and a.get("repositories") == {REPO: ["read"]}, "Unexpected session assignment or scope")
    report = json.loads(api.shell(session, f"cd {q} && (rootedops-workspace check --json || true)"))
    return report


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--token-file", default="~/.config/rootedops/omnigent-client.token")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="Create one read-only smoke session; interactive confirmations required")
    mode.add_argument("--authorize", action="store_true", help="Obtain a fresh operator device-grant access token only")
    p.add_argument("--client-secret-stdin", action="store_true", help="Read the device client secret from stdin with --authorize; never pass it in argv")
    args = p.parse_args()
    require(os.getuid() != 0 and pwd.getpwuid(os.getuid()).pw_name != ACCOUNT, "Run as the authorized Linode operator, not root or ai-rooted")
    require(not args.client_secret_stdin or args.authorize, "--client-secret-stdin requires --authorize")
    if args.authorize:
        require(API("").call("GET", "/api/version", public=True).get("version") == "0.24.0", "Unsupported Omnigent version")
        if args.client_secret_stdin:
            secret = sys.stdin.read(8193).strip()
            require(len(secret) <= 8192, "Device client secret too long")
        else:
            secret = getpass.getpass("Omnigent device client secret (not echoed): ")
        authorize_token(args.token_file, secret)
        return
    home = pwd.getpwnam(ACCOUNT).pw_dir
    api = API(private_token(args.token_file))
    require(api.call("GET", "/api/version", public=True).get("version") == "0.24.0", "Unsupported Omnigent version")
    cfg = json.loads(run(["sudo", "-n", "cat", "/etc/agentworks/launch.json"]))
    host = choose_host(api, cfg.get("hosts") or {})
    agent = choose_agent(api)
    require(broker("health").get("ok") is True, "GitHub broker health check failed")
    inventory = broker("list")
    elig = inventory.get("repositories", {}).get(REPO, {})
    require(ACCOUNT in elig.get("accounts", []) and "read" in elig.get("capabilities", []),
            "Existing policy does not authorize read access; no automatic policy change")
    # This is only a supplementary check. Manual grant does not enforce the browser hold.
    events = broker("audit").get("audit", [])
    maintenance = [x for x in events if x.get("event") in ("launches_held", "launches_resumed")]
    require(not maintenance or maintenance[-1]["event"] != "launches_held", "Worker launches are held")
    assignment = "cli-smoke-" + datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + secrets.token_hex(3)
    workspace = f"{home}/omnigent-workspaces/managed/{assignment}"
    checkout = workspace + "/RootedOps"
    grant = ["grant", assignment, "--account", ACCOUNT, "--workspace", workspace,
             "--repository", REPO + "=read", "--hours", "1", "--isolation", "shared-uid",
             "--task", "Operator CLI read-only smoke test"]
    preview = broker(*grant, "--pending-session")
    print(json.dumps({"host": host, "agent": agent, "grant_preview": preview}, indent=2), flush=True)
    if not args.apply:
        print("PREVIEW ONLY: no workspace, token lease, or session created.")
        return
    require(sys.stdin.isatty(), "Interactive operator terminal required")
    require(input("Confirm no maintenance/launch hold and approve this one-hour read-only grant (LAUNCH): ") == "LAUNCH", "Cancelled")
    touched = False
    success = False
    session = None
    try:
        # Exclusive mkdir: never reuse or overwrite a previous workspace.
        worker(home, 'umask 077; set -eu; mkdir -p "$1/omnigent-workspaces/managed"; test "$(realpath "$1/omnigent-workspaces/managed")" = "$1/omnigent-workspaces/managed"; mkdir -m 700 "$2"; mkdir -m 700 "$3"',
               home, workspace, checkout)
        touched = True
        broker(*grant, "--pending-session", "--apply")
        commit = worker(home, '''set -eu
cd "$1"
git init -q -b main
git remote add origin "https://x-access-token@github.com/$2.git"
rootedops-workspace setup . "$2" >/dev/null
test "$(git config --local --get-all credential.helper | tail -n 1)" = "$3"
git fetch -q --no-tags origin refs/heads/main:refs/remotes/origin/main
git switch -q -c smoke-check --track origin/main
git rev-parse HEAD
''', checkout, REPO, HELPER, timeout=420)
        require(SHA.fullmatch(commit), "Unexpected checkout revision")
        print("Checkout SHA:", commit, flush=True)
        require(input("Approve this commit and create the native session (SESSION): ") == "SESSION", "Cancelled")
        # No project creation for smoke test: scoped device tokens may not access /v1/projects.
        created = api.post("/v1/sessions", {"agent_id": agent, "host_id": host,
                          "workspace": checkout, "title": assignment,
                          "terminal_launch_args": ["--permission-mode", "default"]})
        session = created.get("id")
        require(isinstance(session, str) and ID.fullmatch(session), "Session creation outcome uncertain; inspect Omnigent")
        print("Session:", BASE + "/c/" + session, flush=True)
        broker(*grant, "--session-id", session, "--apply")
        # Wait only for read-only runner readiness, never retry session creation.
        for n in range(20):
            try:
                api.shell(session, "true", timeout=5)
                break
            except Stop:
                if n == 19:
                    raise
                time.sleep(2)
        report = verify_binding(api, session, checkout, assignment, commit)
        print(json.dumps(report, indent=2), flush=True)
        verify_report(report, allow_missing_harness=True)
        leases = [l for l in broker("leases").get("leases", []) if l.get("assignment") == assignment]
        require(any(l.get("repository") == REPO for l in leases), "No broker lease observed")
        print("Verified lease metadata:", json.dumps(leases), flush=True)
        require(input("Manual approval remains UNVERIFIED by design. Send one no-tool Claude smoke prompt (SEND): ") == "SEND", "Cancelled")
        api.post(f"/v1/sessions/{session}/events", {"type": "message", "data": {"role": "user",
            "content": [{"type": "input_text", "text": "CLI launch smoke test only. Reply AGENTWORKS_CLI_SMOKE_OK. Do not use tools, edit files, run commands, or access other repositories."}]}})
        # Allow Claude to start. No automatic resends; no development task.
        last = None
        for _ in range(8):
            last = verify_binding(api, session, checkout, assignment, commit)
            verify_report(last, allow_missing_harness=True)
            if any(c.get("check") == "harness process" and c.get("state") == "ok" for c in last["checks"]):
                verify_report(last, allow_missing_harness=False)
                success = True
                break
            time.sleep(3)
        print(json.dumps(last, indent=2), flush=True)
        require(success, "Prompt sent once, but Claude process could not be verified")
        print("SMOKE CHECKS PASSED (operator-created assignment remains UNVERIFIED).")
        print("Inspect Claude's reply in", BASE + "/c/" + session)
        print("Revoke after inspection: rootedops-github revoke", assignment)
        print("The one-hour grant expires automatically; no work has been assigned.")
    finally:
        if touched and not success:
            print("Smoke test incomplete; preserving workspace and session for inspection.", file=sys.stderr)
            try:
                broker("revoke", assignment)
                print("Revoked smoke assignment:", assignment, file=sys.stderr)
            except Exception:
                print("Revocation not confirmed. Inspect and revoke:", assignment, file=sys.stderr)
            if session:
                print("Preserved session:", BASE + "/c/" + session, file=sys.stderr)


if __name__ == "__main__":
    try:
        main()
    except (Stop, KeyboardInterrupt, ValueError, OSError, KeyError) as exc:
        print("STOP:", str(exc) if isinstance(exc, Stop) else type(exc).__name__, file=sys.stderr)
        sys.exit(1)
