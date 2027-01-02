#!/usr/bin/env python3
"""Operator-supervised AgentWorks 0.1.2 CLI smoke and wave launcher (Omnigent 0.24.0).
Defaults to read-only discovery and broker grant preview. Run as Linode operator.
No existing session, GitHub policy, provider login or service is changed.
"""
import argparse
import base64
import contextlib
import fcntl
import getpass
import datetime
import hashlib
import importlib.util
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
WAVE_PERMISSION_MODES = ("acceptEdits", "auto")
JOB_FIELDS = {"id", "worker", "lease_hours", "description", "repositories", "handoff"}
OPTIONAL_JOB_FIELDS = {"workload", "priority", "after"}  # scheduling hints (#216)
PRIORITIES = ("low", "normal", "high", "urgent")
RESUMABLE = ("planned", "deferred", "waiting_dependency")  # nothing was created for these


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


# Manifest launcher deliberately reuses the same operator grant and native session API
# as the qualified smoke path. It is not the browser approval path.
PROFILES = {"read": {"read"}, "develop": {"read", "contents", "pulls"},
            "issues": {"read", "issues"}, "workflows": {"read", "contents", "workflows"}}
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,35}$")
REPOSITORY = re.compile(r"^RayzorDuff/[A-Za-z0-9._-]+$")


def manifest_load(path, max_hours, *, queued=False):
    raw = pathlib.Path(path).expanduser().read_bytes()
    require(len(raw) <= 512 * 1024, "Manifest too large")
    info = json.loads(raw)
    require(isinstance(info, dict) and set(info) == {"version", "wave_id", "sessions"}, "Expected version, wave_id, sessions")
    require(type(info["version"]) is int and info["version"] == 1 and isinstance(info["wave_id"], str) and NAME.fullmatch(info["wave_id"]), "Invalid manifest version or wave_id")
    sessions = info["sessions"]
    require(isinstance(sessions, list) and 1 <= len(sessions) <= 12, "Expected 1–12 sessions")
    seen = set()
    for job in sessions:
        require(isinstance(job, dict) and JOB_FIELDS <= set(job) <= JOB_FIELDS | OPTIONAL_JOB_FIELDS,
                "Invalid job fields")
        require(job.get("priority", "normal") in PRIORITIES, "Invalid priority")
        require("workload" not in job or isinstance(job["workload"], str) and NAME.fullmatch(job["workload"]),
                "Invalid workload class")
        require(isinstance(job["id"], str) and NAME.fullmatch(job["id"]) and job["id"] not in seen, "Invalid or duplicate job ID")
        seen.add(job["id"])
        require(job["worker"] == ACCOUNT, "Only ai-rooted is live-qualified for this launcher")
        require(type(job["lease_hours"]) is int and 1 <= job["lease_hours"] <= min(12, max_hours), "Lease hours outside configured limit")
        require(isinstance(job["description"], str) and 1 <= len(job["description"]) <= 120 and "\n" not in job["description"], "Invalid session description")
        require(isinstance(job["handoff"], str) and 1 <= len(job["handoff"]) <= 30000, "Invalid handoff")
        repos = job["repositories"]
        require(isinstance(repos, list) and 1 <= len(repos) <= 6, "Expected 1–6 repositories")
        names, basenames = set(), set()
        for r in repos:
            require(isinstance(r, dict) and {"name", "branch", "profiles"} <= set(r) <= {"name", "branch", "profiles", "sha"}, "Invalid repository fields")
            name, branch, profiles = r["name"], r["branch"], r["profiles"]
            require(isinstance(name, str) and REPOSITORY.fullmatch(name) and name not in names
                    and name.split("/")[1] not in (".", "..") and name.split("/")[1].lower() not in basenames, "Invalid or duplicate repository")
            names.add(name); basenames.add(name.split("/")[1].lower())
            require(isinstance(branch, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,100}", branch)
                    and ".." not in branch and "//" not in branch and not branch.endswith(("/", ".lock")), "Invalid branch")
            require(isinstance(profiles, list) and profiles and all(isinstance(p, str) and p in PROFILES for p in profiles)
                    and len(set(profiles)) == len(profiles), "Invalid capability profiles")
            require("sha" not in r or isinstance(r["sha"], str) and SHA.fullmatch(r["sha"]), "Invalid pinned SHA")
    after = {}
    for job in sessions:
        needs = job.get("after", [])
        # A queued manifest may also depend on an earlier submission, named wave/job.
        require(isinstance(needs, list) and all(isinstance(n, str) and n != job["id"] and (
            n in seen or queued and n.count("/") == 1 and all(NAME.fullmatch(p) for p in n.split("/")))
                for n in needs), "after must name other jobs of this wave")
        after[job["id"]] = set(needs) & seen
    while after:
        free = [k for k, needs in after.items() if not needs & set(after)]
        require(free, "Job dependencies form a cycle")
        for k in free:
            del after[k]
    return info


def caps(repo):
    return sorted(set().union(*(PROFILES[p] for p in repo["profiles"])))


def resolve_public_head(repo):
    # No operator/worker personal credentials. Private repos must supply their reviewed SHA.
    ref = "refs/heads/" + repo["branch"]
    result = run(["env", "-i", "PATH=" + PATH, "HOME=/nonexistent",
                  "GIT_CONFIG_GLOBAL=/dev/null", "GIT_CONFIG_NOSYSTEM=1",
                  "GIT_TERMINAL_PROMPT=0", "git", "ls-remote", "--exit-code",
                  "https://github.com/" + repo["name"] + ".git", ref])
    rows = result.splitlines()
    require(len(rows) == 1, "Expected one branch head")
    fields = rows[0].split()
    require(len(fields) == 2 and SHA.fullmatch(fields[0]) and fields[1] == ref, "Unexpected branch head")
    return fields[0]


def batch_grant(job):
    args = ["grant", job["assignment"], "--account", job["worker"], "--workspace", job["workspace"],
            "--hours", str(job["lease_hours"]), "--isolation", "shared-uid", "--task", job["description"]]
    for r in job["repositories"]:
        args.extend(["--repository", r["name"] + "=" + ",".join(r["profiles"])])
    return args


def maintenance_check():
    # Audit only supplements the operator's hold attestation; not a full hold registry.
    events = broker("audit").get("audit", [])
    events = [x for x in events if x.get("event") in ("launches_held", "launches_resumed")]
    require(not events or events[-1]["event"] != "launches_held", "Worker launches are held")


def plan_batch(info, inventory, home, host, agent, permission_mode="acceptEdits"):
    require(permission_mode in WAVE_PERMISSION_MODES, "Unsupported wave permission mode")
    missing = []
    for job in info["sessions"]:
        for r in job["repositories"]:
            entry = inventory.get("repositories", {}).get(r["name"], {})
            if ACCOUNT not in entry.get("accounts", []) or not set(caps(r)) <= set(entry.get("capabilities", [])):
                missing.append({"repository": r["name"], "account": ACCOUNT, "profiles": r["profiles"]})
    if missing:
        print("Missing standing repository eligibility (review separately; no grants made):", json.dumps(missing, indent=2))
        raise Stop("Batch preflight refused; no workspace or assignment created")
    jobs = []
    for job in info["sessions"]:
        item = dict(job, repositories=[dict(r) for r in job["repositories"]])
        # Deterministic IDs prevent accidentally relaunching the same wave/job under a fresh ID.
        item["assignment"] = job.get("assignment") or "cli-" + info["wave_id"] + "-" + job["id"]
        require(len(item["assignment"]) <= 80, "Combined assignment ID too long")
        item["workspace"] = f"{home}/omnigent-workspaces/managed/{item['assignment']}"
        for r in item["repositories"]:
            if "sha" not in r:
                r["sha"] = resolve_public_head(r)
            r["capabilities"] = caps(r)
            r["checkout"] = item["workspace"] + "/" + r["name"].split("/")[1]
        preview = broker(*batch_grant(item), "--pending-session")
        expected = {r["name"]: r["capabilities"] for r in item["repositories"]}
        require(preview.get("preview") is True and preview.get("action") == "create"
                and preview.get("repositories") == expected and preview.get("account") == ACCOUNT,
                "Broker did not preview exactly the new assignment")
        jobs.append(item)
    return {"wave_id": info["wave_id"], "host": host, "agent": agent,
            "permission_mode": permission_mode, "sessions": jobs}


def order_jobs(jobs, done):
    """Ready jobs by priority then manifest order, and those whose dependencies are not yet done."""
    waiting = {j["id"]: sorted(set(j.get("after", [])) - set(done)) for j in jobs}
    ready = sorted((j for j in jobs if not waiting[j["id"]]),
                   key=lambda j: -PRIORITIES.index(j.get("priority", "normal")))
    return ready, {k: v for k, v in waiting.items() if v}


def admission_request(job):
    request = {"id": job["assignment"], "account": job["worker"], "harness": "claude-native",
               "workspace": job["workspace"]}
    if job.get("workload"):
        request["workload"] = job["workload"]
    return request


def quota_block(path, now=None):
    """Why the account's Claude allowance is known to be unavailable, from structured failure events only.

    Every job of a wave shares one subscription, so one block defers all of them. No record is not proof of
    remaining allowance; it stays unknown and the operator's approval covers a supervised launch.
    """
    if not path:
        return None
    spec = importlib.util.spec_from_file_location("ai_worker_routing",
                                                  pathlib.Path(__file__).resolve().parent / "ai_worker_routing.py")
    routing = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(routing)
    events = json.loads(pathlib.Path(path).expanduser().read_text())
    require(isinstance(events, list), "Failure events must be a list")
    now = now or datetime.datetime.now(datetime.timezone.utc)
    for event in events:
        require(isinstance(event, dict), "Each failure event is an object")
        if not str(event.get("worker_id", "")).startswith(ACCOUNT + "/claude"):
            continue
        found = routing.classify_failure(event, now=now)
        retry = routing.parse_time(found.get("retry_not_before"))
        if found["category"] == "quota_exhausted" and (retry is None or retry > now):
            return "Claude allowance exhausted" + (f" until {found['retry_not_before']}" if retry else
                                                   "; reset time unknown, remove the event once it has reset")
        if found["category"] == "rate_limited" and retry and retry > now:
            return "Claude is cooling down after a rate limit until " + found["retry_not_before"]
    return None


def schedule_wave(jobs, done, mode, *, apply, blocked=None):
    """Which jobs may launch now and why the rest may not.

    ``mode`` is the broker's admission setting: ``enforced`` reserves and gates; ``off`` and ``None`` (a broker
    older than 0.1.5) do not gate. With ``apply`` the admitted capacity is reserved before anything is created.
    """
    ready, waiting = order_jobs(jobs, done)
    launch, deferred, advice = [j["id"] for j in ready], {}, {}
    if blocked:
        launch, deferred = [], {j["id"]: [blocked] for j in ready}
    elif ready and mode in ("enforced", "off"):
        args = ["admit", "--requests", json.dumps([admission_request(j) for j in ready])]
        if apply and mode == "enforced":
            args.append("--apply")
        found = {d["id"]: d for d in broker(*args)["decisions"]}
        require(set(found) == {j["assignment"] for j in ready}, "Broker did not decide every job")
        for job in ready:
            decision = found[job["assignment"]]
            reasons = [f"{r['code']}: {r['detail']}" for r in decision["reasons"]]
            if decision["decision"] not in ("admit", "already_admitted"):
                (deferred if mode == "enforced" else advice)[job["id"]] = reasons
        launch = [i for i in launch if i not in deferred]
    return {"enforced": mode == "enforced", "launch": launch, "deferred": deferred, "waiting": waiting,
            "advisory_only": advice}


def describe_schedule(plan, schedule, mode):
    print(json.dumps({"schedule": schedule}, indent=2))
    print("Worker: ai-rooted with native Claude, the only combination qualified for this launcher. All accounts "
          "share one physical host, and all jobs share one Claude subscription whose remaining allowance is unknown.")
    if mode != "enforced":
        print("Host capacity admission is " + ("not available: the installed broker predates it." if mode is None
                                               else "off: the decisions above do not stop a launch."))


@contextlib.contextmanager
def wave_lock(path):
    """One launcher at a time per wave, so a repeated command cannot dispatch a job twice."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path.with_suffix(".lock"), os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Stop("Another launcher is working on this wave") from None
        yield
    finally:
        os.close(fd)


def manifest_digest(info):
    return hashlib.sha256(json.dumps(info, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def load_receipt(path):
    require(path.is_file() and not path.is_symlink() and path.stat().st_uid == os.geteuid(),
            "No private receipt for this wave")
    return json.loads(path.read_text())


def wave_status(receipt):
    """What the receipt proves about each job. An interrupted step is uncertain, never retried."""
    out = {}
    for name, state in receipt["jobs"].items():
        stage = state["stage"]
        action = ("none" if stage == "dispatched" else
                  "resume when capacity and dependencies allow" if stage in RESUMABLE else
                  "inspect the session, assignment and workspace; this job is not retried automatically")
        out[name] = dict({k: state[k] for k in ("stage", "session", "reasons", "error", "revocation") if k in state},
                         next=action)
    return {"wave_id": receipt["plan"]["wave_id"], "done": receipt.get("done", []), "jobs": out}


def receipt_path(wave_id):
    directory = pathlib.Path.home() / ".local/state/rootedops/omnigent-cli"
    return directory / (wave_id + ".json")


def save_receipt(path, data, initial=False):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory = path.parent.stat()
    require(not path.parent.is_symlink() and directory.st_uid == os.geteuid()
            and not stat.S_IMODE(directory.st_mode) & 0o077, "Receipt directory must be private")
    if initial:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=2); f.write("\n"); f.flush(); os.fsync(f.fileno())
    else:
        require(path.exists() and not path.is_symlink() and path.stat().st_uid == os.geteuid(), "Unsafe receipt")
        fd, tmp = tempfile.mkstemp(prefix=".wave-", dir=path.parent)
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(data, f, indent=2); f.write("\n"); f.flush(); os.fsync(f.fileno())
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
    dfd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)


def verify_job(api, job, session):
    primary = job["repositories"][0]["checkout"]
    info = api.get(f"/v1/sessions/{session}?include_items=false&include_live_status=false")
    require(info.get("workspace") == primary, "Session workspace mismatch")
    require(api.shell(session, "id -un") == ACCOUNT, "Runner account mismatch")
    expected = {r["name"]: r["capabilities"] for r in job["repositories"]}
    all_reports = []
    for r in job["repositories"]:
        q = shlex.quote(r["checkout"])
        require(api.shell(session, f"cd {q} && git rev-parse HEAD") == r["sha"], "Checkout differs from approved SHA")
        held = json.loads(api.shell(session, f"cd {q} && rootedops-workspace status"))
        a = held.get("assignment") or {}
        require(held.get("managed") and a.get("id") == job["assignment"] and a.get("session_id") == session
                and a.get("account") == ACCOUNT and a.get("state") == "active"
                and a.get("repositories") == expected, "Unexpected session assignment or scope")
        report = json.loads(api.shell(session, f"cd {q} && (rootedops-workspace check --json || true)"))
        require(report.get("verdict") in ("READY", "UNVERIFIED"), "Degraded readiness")
        checks = report.get("checks", [])
        other = set(expected) - {r["name"]}
        for c in checks:
            require(c.get("state") in ("ok", "note", "unknown"), "Failed or warned readiness item")
            if c["state"] == "unknown":
                require(c.get("check") in other | {"approval"}, "Unexpected unknown: " + str(c.get("check")))
        basename = r["name"].split("/")[1]
        keys = ["managed routing", "host launcher", "connector settings", "assignment", "session binding", "harness process",
                *[basename + " " + s for s in ("origin", "git credential", "git fetch", "gh read", "tree", "commit identity")]]
        for key in keys:
            require(any(c.get("check") == key and c.get("state") == "ok" for c in checks), "Missing pass: " + key)
        if "contents" in r["capabilities"]:
            # Only an authentication/transport check; never writes the ref.
            target = shlex.quote("HEAD:refs/heads/agentworks-preflight-" + job["assignment"])
            api.shell(session, f"cd {q} && git push --dry-run --no-verify origin {target}", timeout=90)
        all_reports.append({"repository": r["name"], "verdict": report["verdict"]})
    leases = [l for l in broker("leases").get("leases", []) if l.get("assignment") == job["assignment"]]
    require(set(expected) <= {l.get("repository") for l in leases}, "Missing broker lease")
    return {"checks": all_reports, "leases": leases}


def batch_prompt(job):
    lines = [job["handoff"], "", "Operator-authorized workspace and starting revisions:"]
    for r in job["repositories"]:
        lines.append(f"- {r['name']}: {r['checkout']} ({r['branch']} @ {r['sha']}; {', '.join(r['capabilities'])})")
    lines += ["", "Read AGENTS.md. Use only these broker-managed checkouts and credentials. No standing permission changes, production deployments, merges, live transactions, real communications or private data acquisition. Use a topic branch, synthetic tests and draft PRs. If a required capability, dependency or active-branch conflict blocks work, stop and report rather than bypassing it. Never use other sessions' files or credentials. Report exact commits, tests, PRs and outstanding acceptance."]
    return "\n".join(lines)


def batch_apply(api, plan, path, home, schedule=None, receipt=None):
    permission_mode = plan.get("permission_mode")
    require(permission_mode in WAVE_PERMISSION_MODES, "Unsupported wave permission mode")
    new = receipt is None or receipt.pop("created", False)
    if receipt is None:
        receipt = {"version": 1, "plan": plan, "jobs": {j["id"]: {"stage": "planned"} for j in plan["sessions"]}}
    jobs = {j["id"]: j for j in plan["sessions"]}
    order = list(jobs) if schedule is None else schedule["launch"]
    if schedule is not None:
        for name in order:
            receipt["jobs"][name] = {"stage": "planned"}
        for name, reasons in schedule["deferred"].items():
            receipt["jobs"][name] = {"stage": "deferred", "reasons": reasons}
        for name, needs in schedule["waiting"].items():
            receipt["jobs"][name] = {"stage": "waiting_dependency", "reasons": ["after " + ", ".join(needs)]}
    save_receipt(path, receipt, initial=new)
    print("Private receipt:", path, flush=True)
    for position, name in enumerate(order):
        job = jobs[name]
        state = receipt["jobs"][name]
        def stage(name, **kwargs):
            state.update(stage=name, **kwargs)
            save_receipt(path, receipt)
        assignment, workspace = job["assignment"], job["workspace"]
        grant = batch_grant(job)
        session, granted, sent = None, False, False
        try:
            maintenance_check()
            stage("creating_workspace")
            worker(home, 'set -eu; umask 077; mkdir -p "$1/omnigent-workspaces/managed"; test "$(realpath "$1/omnigent-workspaces/managed")" = "$1/omnigent-workspaces/managed"; mkdir -m 700 "$2"', home, workspace)
            stage("grant_pending")
            fresh = broker(*grant, "--pending-session")
            require(fresh.get("preview") is True and fresh.get("action") == "create", "Assignment no longer new; inspect")
            granted = True  # outcome may be uncertain
            broker(*grant, "--pending-session", "--apply")
            stage("checking_out")
            for r in job["repositories"]:
                commit = worker(home, """set -eu
umask 077
mkdir -m 700 "$1"
cd "$1"
git init -q -b "$4"
git remote add origin "https://x-access-token@github.com/$2.git"
rootedops-workspace setup . "$2" >/dev/null
test "$(git config --local --get-all credential.helper | tail -n 1)" = "$3"
git fetch -q --no-tags origin "refs/heads/$4:refs/remotes/origin/$4"
test "$(git rev-parse "refs/remotes/origin/$4")" = "$5"
git checkout -q -B "$4" "refs/remotes/origin/$4"
git branch --set-upstream-to="origin/$4" "$4" >/dev/null
git rev-parse HEAD
""", r["checkout"], r["name"], HELPER, r["branch"], r["sha"], timeout=420)
                require(commit == r["sha"], "Branch changed after preview or checkout mismatch")
            stage("creating_session")  # do not retry if response is lost
            made = api.post("/v1/sessions", {"agent_id": plan["agent"], "host_id": plan["host"],
                       "workspace": job["repositories"][0]["checkout"], "title": job["description"],
                       "terminal_launch_args": ["--permission-mode", permission_mode]})
            session = made.get("id")
            require(isinstance(session, str) and ID.fullmatch(session), "Session creation outcome uncertain")
            stage("binding", session=session)
            broker(*grant, "--session-id", session, "--apply")
            stage("verifying")
            for attempt in range(20):
                try:
                    api.shell(session, "true", timeout=5)
                    break
                except Stop:
                    if attempt == 19:
                        raise
                    time.sleep(2)
            verification = verify_job(api, job, session)
            maintenance_check()
            stage("sending", verification=verification)
            # Never repeat an ambiguous prompt POST. Save 'sending' before the call.
            sent = True
            api.post(f"/v1/sessions/{session}/events", {"type": "message", "data": {"role": "user",
                "content": [{"type": "input_text", "text": batch_prompt(job)}]}})
            stage("dispatched")
            print(job["id"], BASE + "/c/" + session, "assignment", assignment, "\n  readiness:", json.dumps(verification), flush=True)
        except BaseException as exc:
            # Keep already launched jobs alone. Revoke only the current incomplete grant,
            # including uncertain send, to prevent further access; preserve work/session.
            revocation = "not_granted"
            if granted:
                try:
                    broker("revoke", assignment)
                    revocation = "confirmed"
                except Exception:
                    revocation = "unconfirmed"
            stage("dispatch_uncertain" if sent else "blocked",
                  revocation=revocation, error=type(exc).__name__)
            if schedule is not None and schedule["enforced"]:
                for other in order[position:]:  # give back what will not run
                    if other != name:
                        receipt["jobs"][other] = {"stage": "deferred", "reasons": ["the batch stopped earlier"]}
                    if other != name or not session:
                        with contextlib.suppress(Exception):  # it also expires by itself
                            broker("release-admission", jobs[other]["assignment"], "--reason", "batch stopped")
                save_receipt(path, receipt)
            print("Batch stopped; inspect receipt before any retry:", path, flush=True)
            raise
    held = [n for n, s in receipt["jobs"].items() if s["stage"] in ("deferred", "waiting_dependency")]
    if held:
        print("Dispatched once:", ", ".join(order) or "nothing", "\nHeld, not lost:", ", ".join(held),
              "\nRun again with --resume when capacity or dependencies allow; receipt", path)
    else:
        print("All tasks dispatched once; review sessions/leases in", path)


def manifest_main(args, inventory, home, host, agent, cfg, api):
    info = manifest_load(args.manifest, int(cfg.get("max_hours", 12)))
    path = receipt_path(info["wave_id"])
    resume, done_now = getattr(args, "resume", False), getattr(args, "done", None) or []
    mode = cfg.get("_admission")
    receipt, done, selected = None, [], info
    if resume:
        receipt = load_receipt(path)
        require(receipt.get("manifest_digest") == manifest_digest(info),
                "The manifest differs from the one this wave was approved with")
        require(all(receipt["jobs"].get(n, {}).get("stage") == "dispatched" for n in done_now),
                "--done names only dispatched jobs")
        done = sorted(set(receipt.get("done", [])) | set(done_now))
        selected = dict(info, sessions=[j for j in info["sessions"]
                                        if receipt["jobs"][j["id"]]["stage"] in RESUMABLE])
        require(selected["sessions"], "Nothing in this wave is waiting")
    else:
        require(not done_now, "--done requires --resume")
        require(not path.exists(), f"Wave receipt already exists; use --status or --resume, do not rerun: {path}")
    permission_mode = args.permission_mode or (receipt["plan"]["permission_mode"] if resume else "acceptEdits")
    plan = plan_batch(selected, inventory, home, host, agent, permission_mode)
    print(json.dumps(plan, indent=2), flush=True)
    print(f"Requested native Claude permission mode for all jobs: {plan['permission_mode']}")
    if plan["permission_mode"] == "auto":
        print("Auto uses Claude\'s native approval policy; it is not an isolation boundary and may still block or ask. Verify the session mode in Omnigent.")
    print("All sessions share ai-rooted's Linux UID; separate workspaces and grants do not provide security isolation.")
    print("Manual operator grants remain UNVERIFIED for absent browser approval. Projects are not created by this scoped token.")
    blocked = quota_block(getattr(args, "failures", None))
    schedule = schedule_wave(plan["sessions"], done, mode, apply=False, blocked=blocked)
    describe_schedule(plan, schedule, mode)
    if not args.apply:
        print("PREVIEW ONLY: no workspace, assignment, session, reservation or prompt created.")
        return
    require(schedule["launch"] or not resume, "No waiting job can be launched now")
    require(sys.stdin.isatty(), "Interactive operator approval required")
    confirmation = ("RESUME " if resume else "LAUNCH ") + info["wave_id"]
    require(input(f"Confirm exact plan, requested permission mode, no maintenance hold and shared-UID exposure ({confirmation}): ") == confirmation, "Cancelled")
    with wave_lock(path):
        if resume:
            require(load_receipt(path) == receipt, "The wave receipt changed meanwhile; review it again")
        else:
            require(not path.exists(), f"Wave receipt already exists: {path}")
        # Reserve before provisioning; the answer may differ from the preview, and only it is acted on.
        final = schedule_wave(plan["sessions"], done, mode, apply=True, blocked=blocked)
        require(set(final["launch"]) <= set(schedule["launch"]), "More jobs became eligible; preview again")
        if resume:
            kept = {j["id"]: j for j in receipt["plan"]["sessions"]}
            kept.update({j["id"]: j for j in plan["sessions"]})
            stored = dict(receipt["plan"], permission_mode=permission_mode, host=host, agent=agent,
                          sessions=[kept[j["id"]] for j in receipt["plan"]["sessions"]])
            receipt = dict(receipt, plan=stored, done=done)
            batch_apply(api, stored, path, home, final, receipt)
        else:
            batch_apply(api, plan, path, home, final,
                        {"version": 1, "plan": plan, "manifest_digest": manifest_digest(info),
                         "jobs": {j["id"]: {"stage": "planned"} for j in plan["sessions"]}, "created": True})


# ------------------------------------------------- work queued across waves (#216)

def _module(name):
    spec = importlib.util.spec_from_file_location(name, pathlib.Path(__file__).resolve().parent / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def open_queue():
    orchestration = _module("ai_worker_orchestration")
    return _module("agentworks_queue"), orchestration.Store(orchestration.DEFAULT_DB)


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc)


def receipt_jobs(path):
    """Stages of a queue run's receipt, by queue key (``WAVE/JOB``)."""
    path = pathlib.Path(path)
    if not path.exists():
        return {}
    receipt = load_receipt(path)
    keys = {j["id"]: j.get("queue_key", j["id"]) for j in receipt["plan"]["sessions"]}
    return {keys[name]: state for name, state in receipt["jobs"].items()}


def public_wave(name):
    """The label rule of omnigent_wave_reports, which imports this module and so cannot be imported here."""
    parts = name.lower().split("-")
    return "public" in parts and "private" not in parts


def queue_group(item):
    return "public" if public_wave(item["wave"]) else item["wave"]


def queue_manifest(queued):
    """Eligible queued jobs as one launchable set. Each keeps the assignment ID of the wave that submitted it.

    One receipt is one report export: the first job decides, and only public-labelled waves are ever combined.
    """
    sessions, names = [], set()
    for item in queued:
        name = item["key"].replace("/", "-")  # receipt job IDs may not contain "/"
        if queue_group(item) != queue_group(queued[0]) or name in names or len(sessions) == 12:
            continue  # it goes in a later run
        names.add(name)
        job = dict(item["job"], id=name, queue_key=item["key"], assignment="cli-" + name)
        job.pop("after", None)  # only jobs whose dependencies are confirmed done are eligible
        sessions.append(job)
    label = "public-" if queue_group(queued[0]) == "public" else ""
    return {"wave_id": "queue-" + label + utc_now().strftime("%Y%m%dT%H%M%SZ") + "-" + secrets.token_hex(2),
            "sessions": sessions}


def queue_main(args, inventory, home, host, agent, cfg, api):
    """Launch what is eligible now, after one approval. Deferred jobs stay queued."""
    queue, store = open_queue()
    mode = cfg.get("_admission")
    with wave_lock(receipt_path("queue")):
        queue.recover(store, receipt_jobs)
        queue.expire(store, utc_now())
        queued = queue.eligible(store, utc_now())
        require(queued, "Nothing queued is eligible now; see --queue")
        info = queue_manifest(queued)
        plan = plan_batch(info, inventory, home, host, agent, args.permission_mode or "acceptEdits")
        print(json.dumps(plan, indent=2), flush=True)
        blocked = quota_block(args.failures)
        schedule = schedule_wave(plan["sessions"], [], mode, apply=False, blocked=blocked)
        describe_schedule(plan, schedule, mode)
        if not args.apply:
            print("PREVIEW ONLY: nothing was claimed, reserved or created.")
            return
        require(schedule["launch"], "No eligible job can be launched now")
        require(sys.stdin.isatty(), "Interactive operator approval required")
        confirmation = "LAUNCH " + info["wave_id"]
        require(input(f"Confirm exact plan, permission mode, no maintenance hold and shared-UID exposure "
                      f"({confirmation}): ") == confirmation, "Cancelled")
        path = receipt_path(info["wave_id"])
        queue.claim(store, {j["queue_key"]: j["assignment"] for j in plan["sessions"]}, path)
        try:
            final = schedule_wave(plan["sessions"], [], mode, apply=True, blocked=blocked)
            require(set(final["launch"]) <= set(schedule["launch"]), "More jobs became eligible; preview again")
            batch_apply(api, plan, path, home, final)
        finally:
            stages = receipt_jobs(path)
            queue.settle(store, {j["queue_key"]: stages.get(j["queue_key"], {}) for j in plan["sessions"]})


def queue_offline(args):
    """Queue changes that need no server, broker or approval: they grant and launch nothing."""
    queue, store = open_queue()
    if args.enqueue:
        require(args.manifest, "--enqueue requires --manifest")
        info = manifest_load(args.manifest, 12, queued=True)
        return queue.enqueue(store, info, utc_now())
    if args.queue_done or args.queue_cancel:
        return queue.finish(store, args.queue_done or args.queue_cancel,
                            "done" if args.queue_done else "cancelled")
    return queue.status(store, utc_now())


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--token-file", default="~/.config/rootedops/omnigent-client.token")
    p.add_argument("--manifest", help="JSON wave manifest; default preview, --apply launches one approved batch")
    p.add_argument("--resume", action="store_true",
                   help="with --manifest: preview or, with --apply, launch only the wave's deferred and waiting jobs")
    p.add_argument("--done", action="append", metavar="JOB",
                   help="with --resume: you confirm this dispatched job is finished, so dependants may start")
    p.add_argument("--failures", metavar="FILE",
                   help="with --manifest: structured Claude quota or rate-limit failure events that defer jobs")
    p.add_argument("--status", action="store_true", help="with --manifest: report the wave receipt and stop")
    queued = p.add_mutually_exclusive_group()
    queued.add_argument("--enqueue", action="store_true", help="with --manifest: queue its jobs; launches nothing")
    queued.add_argument("--queue", action="store_true", help="report queued jobs across waves")
    queued.add_argument("--queue-run", action="store_true",
                        help="preview or, with --apply, launch the queued jobs that are eligible now")
    queued.add_argument("--queue-done", metavar="WAVE/JOB", help="confirm a dispatched job is finished")
    queued.add_argument("--queue-cancel", metavar="WAVE/JOB", help="drop a pending, uncertain or expired job")
    p.add_argument("--permission-mode", choices=WAVE_PERMISSION_MODES,
                   help="Requested initial Claude mode for every manifest job (default: acceptEdits); auto is explicit opt-in")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="Apply the reviewed smoke or manifest launch plan; interactive approval required")
    mode.add_argument("--authorize", action="store_true", help="Obtain a fresh operator device-grant access token only")
    p.add_argument("--client-secret-stdin", action="store_true", help="Read the device client secret from stdin with --authorize; never pass it in argv")
    args = p.parse_args()
    require(os.getuid() != 0 and pwd.getpwuid(os.getuid()).pw_name != ACCOUNT, "Run as the authorized Linode operator, not root or ai-rooted")
    require(not args.client_secret_stdin or args.authorize, "--client-secret-stdin requires --authorize")
    require(args.permission_mode is None or ((args.manifest or args.queue_run) and not args.authorize),
            "--permission-mode requires --manifest (not the smoke or authorization path)")
    offline = args.enqueue or args.queue or args.queue_done or args.queue_cancel
    if offline or args.queue_run:
        require(not (args.resume or args.done or args.status or args.authorize), "Use one operation at a time")
        require(args.queue_run or not args.apply, "--apply launches only with --queue-run")
        require(args.enqueue or not args.manifest, "--manifest is only read by --enqueue here")
    if offline:
        print(json.dumps(queue_offline(args), indent=2))
        return
    require(args.manifest or args.queue_run or not (args.resume or args.done or args.failures or args.status),
            "--resume, --done, --failures and --status require --manifest")
    if args.status:
        require(not (args.apply or args.authorize or args.resume), "--status only reads")
        info = manifest_load(args.manifest, 12)
        print(json.dumps(wave_status(load_receipt(receipt_path(info["wave_id"]))), indent=2))
        return
    if args.authorize:
        require(not args.manifest, "--authorize does not launch a manifest")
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
    health = broker("health")
    require(health.get("ok") is True, "GitHub broker health check failed")
    cfg = dict(cfg, _admission=health.get("admission"))
    inventory = broker("list")
    maintenance_check()
    if args.queue_run:
        queue_main(args, inventory, home, host, agent, cfg, api)
        return
    if args.manifest:
        manifest_main(args, inventory, home, host, agent, cfg, api)
        return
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
