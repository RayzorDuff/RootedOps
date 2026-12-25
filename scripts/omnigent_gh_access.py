#!/usr/bin/python3 -I
"""Bounded operator-issued GitHub App leases for Omnigent worker accounts."""
import argparse
import base64
import datetime as dt
import fcntl
import json
import os
from pathlib import Path
import pwd
import re
import signal
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

ROOT = Path("/run/rootedops-gh")
ACCOUNTS = ("ai-rooted", "ai-dank", "ai-edanks")
READ = dict.fromkeys(("metadata", "contents", "pull_requests", "checks", "actions", "issues"), "read")
STOP = False


class Refused(Exception):
    pass


def require(condition, message):
    if not condition:
        raise Refused(message)


def parse_repos(values):
    repos = {}
    for value in values:
        name, sep, number = value.partition("=")
        require(sep and re.fullmatch(r"RayzorDuff/[A-Za-z0-9_.-]+", name)
                and number.isdecimal() and int(number) > 0, "Invalid repository name or ID")
        require(name.lower() not in repos and int(number) not in repos.values(), "Duplicate repository")
        repos[name.lower()] = int(number)
    require(0 < len(repos) <= 100, "Specify 1 to 100 repositories")
    return repos


def b64(value):
    return base64.urlsafe_b64encode(value).rstrip(b"=")


def jwt(app_id, key):
    now = int(time.time())
    encode = lambda value: b64(json.dumps(value, separators=(",", ":")).encode())
    body = encode({"alg": "RS256", "typ": "JWT"}) + b"." + encode(
        {"iat": now - 60, "exp": now + 480, "iss": str(app_id)})
    sig = subprocess.run(["/usr/bin/openssl", "dgst", "-sha256", "-sign", str(key)],
                         input=body, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True)
    return (body + b"." + b64(sig.stdout)).decode()


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise Refused("Unexpected GitHub API redirect")


def api(path, token, method="GET", payload=None):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    req = urllib.request.Request("https://api.github.com" + path,
        data=None if payload is None else json.dumps(payload).encode(),
        headers={"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28", "Content-Type": "application/json",
                 "User-Agent": "RootedOps-worker-access"}, method=method)
    try:
        with opener.open(req, timeout=30) as response:
            body = response.read(4 * 1024 * 1024 + 1)
            require(len(body) <= 4 * 1024 * 1024, "GitHub response too large")
            return json.loads(body) if body else {}
    except urllib.error.HTTPError as e:
        raise Refused(f"GitHub API {method} failed: HTTP {e.code}") from None


def verify_scope(token, permissions, repos, response, request=None):
    require(response.get("permissions") == permissions, "Unexpected token permissions")
    actual = {}
    total = None
    for page in range(1, 1001):
        listing = (request or api)(f"/installation/repositories?per_page=100&page={page}", token)
        if total is None:
            total = listing["total_count"]
            require(0 < total <= 100000, "Invalid token repository count")
        require(listing["total_count"] == total, "Repository inventory changed during verification")
        for r in listing["repositories"]:
            name = r["full_name"].lower()
            require(name.startswith("rayzorduff/") and name not in actual
                    and r["id"] not in actual.values(), "Unexpected token repository identity")
            actual[name] = r["id"]
        if len(actual) >= total:
            break
        require(len(listing["repositories"]) == 100, "Incomplete token repository inventory")
    require(len(actual) == total, "Incomplete token repository inventory")
    if repos is not None:
        require(actual == repos, "Unexpected token repository scope")
    expires = dt.datetime.fromisoformat(response["expires_at"].replace("Z", "+00:00")).timestamp()
    require(time.time() + 300 < expires <= time.time() + 3700, "Unexpected token lifetime")
    return expires


def verify_installation(install, app_id, all_repositories):
    require(install["account"]["login"].lower() == "rayzorduff", "Unexpected GitHub App installation owner")
    require(int(install["app_id"]) == app_id, "Unexpected GitHub App ID")
    selection = install["repository_selection"]
    require(selection in ("all", "selected"), "Unknown installation repository selection")
    if all_repositories:
        require(selection == "all", "--all-repositories requires an all-repositories installation")


def permissions_for(args, account):
    permissions = dict(READ)
    if account in args.issues_write_account:
        permissions["issues"] = "write"
    if account in args.pr_checks_write_account:
        permissions.update(pull_requests="write", checks="write")
    if account in args.actions_write_account:
        permissions["actions"] = "write"
    return permissions


def trusted_key(path):
    path = path.absolute()
    require(path.exists(), "GitHub App private key missing at the configured path")
    for part in (path, *path.parents):
        info = part.lstat()
        require(info.st_uid == 0 and not info.st_mode & 0o022 and not stat.S_ISLNK(info.st_mode),
                "Private key path must be root-owned, non-symlink and not group/world writable")
    info = path.stat()
    require(stat.S_ISREG(info.st_mode) and not info.st_mode & 0o077, "Private key must be root-only")
    return path


def secure_root():
    try:
        ROOT.mkdir(mode=0o711)
        ROOT.chmod(0o711)
    except FileExistsError:
        pass
    info = ROOT.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == 0 and stat.S_IMODE(info.st_mode) == 0o711,
            "Unsafe lease directory (expected root:root 0711)")


def lease_path(uid):
    return ROOT / f"{uid}.json"


def write_lease(account, token, expires, deadline):
    fd, name = tempfile.mkstemp(prefix=".lease-", dir=ROOT)
    try:
        with os.fdopen(fd, "w") as file:
            json.dump({"token": token, "expires": min(expires, deadline)}, file)
            file.flush()
            os.fsync(file.fileno())
            os.fchmod(file.fileno(), 0o400)
            os.fchown(file.fileno(), account.pw_uid, account.pw_gid)
        os.replace(name, lease_path(account.pw_uid))
    finally:
        Path(name).unlink(missing_ok=True)


def stop(*_):
    global STOP
    STOP = True


def grant(args):
    require(os.geteuid() == 0, "Grant must run as root")
    require(1 <= args.hours <= 12, "Lease must be 1 to 12 hours")
    repos = None if args.all_repositories else parse_repos(args.repo)
    accounts = [pwd.getpwnam(name) for name in ACCOUNTS]
    require(len({a.pw_uid for a in accounts}) == len(accounts) and all(a.pw_uid != 0 for a in accounts),
            "Workers must have distinct non-root UIDs")
    key = trusted_key(Path(args.private_key))
    require(Path("/usr/bin/gh").is_file(), "Install gh at /usr/bin/gh first")
    secure_root()
    lock = os.open(ROOT / "grant.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(lock, "w"):
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refused("A grant is already running") from None
        for a in accounts:
            lease_path(a.pw_uid).unlink(missing_ok=True)
        deadline = time.time() + args.hours * 3600
        issued = []
        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)
        try:
            while not STOP and time.time() < deadline:
                signed = jwt(args.app_id, key)
                install = api(f"/app/installations/{args.installation_id}", signed)
                verify_installation(install, args.app_id, args.all_repositories)
                batch = []
                for account in accounts:
                    permissions = permissions_for(args, account.pw_name)
                    payload = {"permissions": permissions}
                    if repos is not None:
                        payload["repository_ids"] = list(repos.values())
                    response = api(f"/app/installations/{args.installation_id}/access_tokens",
                        signed, "POST", payload)
                    token = response["token"]
                    issued.append(token)
                    expires = verify_scope(token, permissions, repos, response)
                    batch.append((account, token, expires))
                for account, token, expires in batch:
                    write_lease(account, token, expires, deadline)
                    permissions = permissions_for(args, account.pw_name)
                    print(f"{account.pw_name}: ready, " + ", ".join(
                        f"{p}={permissions[p]}" for p in ("issues", "pull_requests", "checks", "actions")),
                        flush=True)
                wake = min(deadline, time.time() + 2400)
                while not STOP and time.time() < wake:
                    time.sleep(min(2, max(0, wake - time.time())))
        finally:
            for account in accounts:
                lease_path(account.pw_uid).unlink(missing_ok=True)
            for token in issued:
                try:
                    api("/installation/token", token, "DELETE")
                except Exception:
                    print("Token revocation unconfirmed (expires at GitHub within one hour of issuance)", file=sys.stderr)
            print("Worker leases removed", flush=True)


def run_gh(args):
    require(os.geteuid() != 0 and pwd.getpwuid(os.geteuid()).pw_name in ACCOUNTS, "Worker account required")
    require(args and args[0] != "auth", "Use a GitHub command, not gh auth")
    try:
        with lease_path(os.geteuid()).open() as file:
            lease = json.load(file)
    except FileNotFoundError:
        raise Refused("No active GitHub lease for this worker; ask the operator to start the grant service") from None
    require(time.time() < lease["expires"], "GitHub lease expired")
    # A fresh config directory avoids cached logins and aliases. The token is
    # already readable by this worker; this wrapper is not a sandbox.
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GH_", "GITHUB_"))}
    with tempfile.TemporaryDirectory(prefix="rootedops-gh-") as config:
        env.update(GH_TOKEN=lease["token"], GH_HOST="github.com", GH_CONFIG_DIR=config,
                   GH_PROMPT_DISABLED="1", GH_NO_UPDATE_NOTIFIER="1", GH_NO_EXTENSION_UPDATE_NOTIFIER="1")
        return subprocess.call(["/usr/bin/gh", *args], env=env)


def main():
    try:
        if Path(sys.argv[0]).name == "rootedops-gh":
            return run_gh(sys.argv[1:])
        parser = argparse.ArgumentParser(description=__doc__)
        sub = parser.add_subparsers(dest="command", required=True)
        g = sub.add_parser("grant")
        g.add_argument("--app-id", type=int, required=True)
        g.add_argument("--installation-id", type=int, required=True)
        g.add_argument("--private-key", required=True)
        scope = g.add_mutually_exclusive_group(required=True)
        scope.add_argument("--repo", action="append")
        scope.add_argument("--all-repositories", action="store_true",
                           help="grant access to all current and future repositories of this installation")
        g.add_argument("--hours", type=int, default=8)
        g.add_argument("--issues-write-account", choices=ACCOUNTS, action="append", default=[])
        g.add_argument("--pr-checks-write-account", choices=ACCOUNTS, action="append", default=[],
                       help="permit pull request and check writes for the named worker")
        g.add_argument("--actions-write-account", choices=ACCOUNTS, action="append", default=[],
                       help="permit workflow-run actions for the named worker")
        args = parser.parse_args()
        grant(args)
        return 0
    except (Refused, OSError, ValueError, KeyError, subprocess.SubprocessError) as e:
        # Do not print raw API responses, credentials or arbitrary exception data.
        print(str(e) if isinstance(e, Refused) else f"Access refused: {type(e).__name__}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
