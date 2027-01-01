#!/usr/bin/python3 -I
"""Worker side of the GitHub App broker: Git credential helper, ``gh`` shim,
managed session environment and workspace setup (RootedOps #317).

Installed root-owned under several names; the name selects the role. A
directory is *managed* when it is under ``omnigent-workspaces/managed/`` or its
Git directory carries the RootedOps marker, or the launch wrapper marked the
session. Outside managed directories ``gh`` behaves exactly as before. Inside them there is no fallback to personal logins or SSH keys: a
refusal stops the command.
"""
import hashlib
import json
import os
import pwd
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile

SOCKET = "/run/rootedops-github-broker/broker.sock"
LIBEXEC = "/usr/local/libexec/rootedops-github"
HELPER = LIBEXEC + "/git-credential-rootedops"
SHIMS = LIBEXEC + "/shims"
REAL_GH = "/usr/bin/gh"
HOST, SCHEME = "github.com", "https"
MARKER = "rootedops-github.json"
MANAGED_ENV = "ROOTEDOPS_GH_MANAGED"
WORKSPACE_ENV = "ROOTEDOPS_GH_WORKSPACE"
# Set by the host launcher; harnesses that filter their environment must keep these.
MANAGED_KEYS = (MANAGED_ENV, WORKSPACE_ENV, "GIT_CONFIG_GLOBAL", "GH_CONFIG_DIR", "GIT_TERMINAL_PROMPT",
                "GIT_SSH_COMMAND", "PATH", "ENABLE_CLAUDEAI_MCP_SERVERS",
                "CLAUDE_CODE_SKIP_PLUGIN_MCP_SERVERS", "ROOTEDOPS_GH_LAUNCHER")
# What a managed session must not inherit from its account.
CONNECTORS_OFF = {"ENABLE_CLAUDEAI_MCP_SERVERS": "false", "CLAUDE_CODE_SKIP_PLUGIN_MCP_SERVERS": "1"}
# Where a running host service records which launcher it loaded, under the worker's home.
HOST_STATE = ".cache/rootedops-github/host-launcher"


def code_id(directory=None):
    """Identity of the launcher code in a directory. A running host keeps what it loaded at start."""
    directory = Path(__file__).resolve().parent if directory is None else Path(directory)
    found = hashlib.sha256()
    try:
        for name in ("omnigent_github_client.py", "omnigent_github_host.py"):
            found.update((directory / name).read_bytes())
    except OSError:
        return None
    return found.hexdigest()[:16]


LOADED = code_id()


def host_current(home, installed, proc=Path("/proc")):
    """Whether the running host service loaded the installed launcher.

    The record outlives its process (a later restart into an older release writes none),
    so it counts only while the process that wrote it is still a running launcher.
    """
    try:
        running, pid = (Path(home) / HOST_STATE).read_text(encoding="utf-8").split()
        command = (Path(proc) / str(int(pid)) / "cmdline").read_bytes()
    except (OSError, ValueError):
        return False
    return bool(installed) and running == installed and b"omnigent_github_host.py" in command
MANAGED_PATH = re.compile(r"/omnigent-workspaces/managed/[^/]+")
REPOSITORY = re.compile(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+")
STRIP = ("SSH_AUTH_SOCK", "SSH_AGENT_PID", "GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GH_HOST",
         "GIT_ASKPASS", "SSH_ASKPASS", "GIT_TOKEN", "GIT_USERNAME", "GIT_CONFIG_COUNT", "GIT_CONFIG_PARAMETERS")


class Denied(Exception):
    pass


def broker(op, args=None):
    try:
        with socket.socket(socket.AF_UNIX) as conn:
            conn.settimeout(90)
            conn.connect(SOCKET)
            conn.sendall(json.dumps({"op": op, "args": args or {}}).encode() + b"\n")
            reply = json.loads(conn.makefile("rb").readline())
    except (OSError, ValueError):
        raise Denied("The RootedOps GitHub broker is unavailable; ask the operator to check it") from None
    if not reply.get("ok"):
        raise Denied(reply.get("error") or "Refused")
    return reply["result"]


def repository_of(url):
    """OWNER/NAME for a GitHub remote URL in HTTPS or SSH form."""
    match = re.match(rf"^(?:(?:https?|ssh)://(?:[^/@]+@)?{re.escape(HOST)}/|[\w.-]+@{re.escape(HOST)}:)"
                     r"([\w.-]+/[\w.-]+?)(?:\.git)?/?$", url or "")
    return match.group(1) if match else None


def git_dir(directory):
    for current in (directory, *directory.parents):
        dot = current / ".git"
        if dot.is_dir():
            return dot
        if dot.is_file():
            text = dot.read_text(errors="replace").strip()
            if text.startswith("gitdir:"):
                return (current / text[7:].strip()).resolve()
            return None
    return None


def is_managed(directory, env=None):
    if (os.environ if env is None else env).get(MANAGED_ENV) == "1":
        return True
    directory = Path(directory).resolve()
    if MANAGED_PATH.search(str(directory)):
        return True
    found = git_dir(directory)
    if found is None:
        return False
    if (found / MARKER).is_file():
        return True
    # A worktree added from a managed clone shares its Git configuration.
    common = found / "commondir"
    return common.is_file() and (found / common.read_text().strip() / MARKER).resolve().is_file()


# ---------------------------------------------------------- git credentials

def credential(action, stdin=None, stdout=None):
    stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
    fields = dict(line.rstrip("\n").split("=", 1) for line in stdin if "=" in line)
    if action == "store" or fields.get("protocol") != SCHEME or fields.get("host") != HOST:
        return 0
    name = fields.get("path", "").strip("/")
    name = name[:-4] if name.endswith(".git") else name
    try:
        if not REPOSITORY.fullmatch(name):
            raise Denied("No repository path was given; credential.useHttpPath must be true")
        if action == "erase":
            broker("erase", {"repository": name})
            return 0
        result = broker("credential", {"repository": name})
    except Denied as exc:
        print(f"rootedops: {exc}", file=sys.stderr)
        if action == "get":
            stdout.write("quit=1\n")  # stop Git trying other helpers or prompting
        return 0
    stdout.write(f"username=x-access-token\npassword={result['token']}\n")
    return 0


# ----------------------------------------------------------------------- gh

def gh_repository(args, env):
    """Which repository's token a command needs; None means the assignment's primary."""
    for i, arg in enumerate(args):
        value = None
        if arg in ("-R", "--repo") and i + 1 < len(args):
            value = args[i + 1]
        elif arg.startswith("--repo="):
            value = arg[7:]
        elif arg.startswith("-R") and len(arg) > 2:
            value = arg[2:].lstrip("=")
        if value:
            return "/".join(value.rstrip("/").split("/")[-2:])
    for arg in args[1:]:
        match = re.match(rf"https://(?:{re.escape(HOST)}|api\.{re.escape(HOST)}/repos)/([\w.-]+/[\w.-]+)", arg)
        if match:
            return match.group(1)
    if args[:1] == ["api"]:
        for arg in args[1:]:
            match = re.match(r"/?repos/([\w.-]+/[\w.-]+)", arg)
            if match:
                return match.group(1)
    if env.get("GH_REPO"):
        return "/".join(env["GH_REPO"].split("/")[-2:])
    try:
        url = subprocess.run(["git", "config", "--get", "remote.origin.url"], capture_output=True, text=True,
                             timeout=20, check=False).stdout.strip()
    except OSError:
        return None
    return repository_of(url)


def subcommand(args):
    """The command words, skipping the repository flag that may precede them."""
    words, skip = [], False
    for arg in args:
        if skip:
            skip = False
        elif arg in ("-R", "--repo"):
            skip = True
        elif not arg.startswith("-"):
            words.append(arg)
    return words[:2]


def gh(args, env=None):
    env = dict(os.environ if env is None else env)
    if not is_managed(os.getcwd(), env):
        os.execve(REAL_GH, ["gh", *args], env)
    clean = {k: v for k, v in env.items() if k not in STRIP and not k.startswith("GITHUB_")}
    words = subcommand(args)
    local = not words or words[0] in ("version", "help", "completion") or "--help" in args
    try:
        if words[:1] == ["auth"]:
            raise Denied("This session is authenticated by RootedOps; gh auth is not used here")
        if words == ["pr", "merge"]:
            raise Denied("Merging is the operator's step for managed assignments")
        result = None if local else broker("credential", {"repository": gh_repository(args, env)})
    except Denied as exc:
        print(f"rootedops: {exc}", file=sys.stderr)
        return 4
    # An empty private config directory: no cached personal login, no aliases, no extensions.
    with tempfile.TemporaryDirectory(prefix="rootedops-gh-") as config:
        clean.update(GH_HOST=HOST, GH_CONFIG_DIR=config, GH_PROMPT_DISABLED="1",
                     GH_NO_UPDATE_NOTIFIER="1", GH_NO_EXTENSION_UPDATE_NOTIFIER="1")
        if result:
            clean["GH_TOKEN"] = result["token"]
        return subprocess.call([REAL_GH, *args], env=clean)


# ------------------------------------------------------- launch environment

def session_gitconfig(identity):
    def quote(value):
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'

    lines = ["# Generated by RootedOps for one managed session. No credentials are stored here."]
    if identity:
        lines += ["[user]"] + [f"\t{k} = {quote(v)}" for k, v in sorted(identity.items())]
    lines += ["[credential]", "\thelper =", f"\thelper = {quote(HELPER)}", "\tuseHttpPath = true",
              f'[url "{SCHEME}://{HOST}/"]', f"\tinsteadOf = git@{HOST}:", f"\tinsteadOf = ssh://git@{HOST}/"]
    return "\n".join(lines) + "\n"


def managed_environment(directory, env, state):
    """Environment for a harness launched into a managed directory."""
    state = Path(state)
    (state / "gh").mkdir(parents=True, exist_ok=True, mode=0o700)
    identity = {}
    for key in ("name", "email"):
        found = subprocess.run(["git", "config", "--get", f"user.{key}"], cwd=directory, env=env,
                               capture_output=True, text=True, check=False).stdout.strip()
        if found:
            identity[key] = found
    identity = {**default_identity(), **identity}
    config = state / "gitconfig"
    config.write_text(session_gitconfig(identity))
    config.chmod(0o600)
    clean = {k: v for k, v in env.items() if k not in STRIP and not k.startswith("GITHUB_")}
    clean.update({MANAGED_ENV: "1", "GIT_CONFIG_GLOBAL": str(config), "GH_CONFIG_DIR": str(state / "gh"),
                  "GIT_TERMINAL_PROMPT": "0", "GIT_SSH_COMMAND": "/bin/false",
                  # A development worker does not inherit the account's claude.ai mail, calendar or file
                  # connectors, nor the MCP servers of plugins synced from that account.
                  **CONNECTORS_OFF,
                  "ROOTEDOPS_GH_LAUNCHER": LOADED or "",
                  "PATH": SHIMS + os.pathsep + env.get("PATH", "/usr/bin:/bin")})
    return clean


# --------------------------------------------------------------- workspaces

def default_identity(account=None):
    """The non-personal commit identity of a worker account, for when it has configured none."""
    account = account or pwd.getpwuid(os.getuid()).pw_name
    return {"name": account, "email": f"{account}@users.noreply.{HOST}"}


def ensure_identity(git, path, account=None):
    """Write a commit identity into the repository itself, keeping the one already in effect."""
    for key, value in default_identity(account).items():
        def get(*scope):
            return git("-C", str(path), "config", *scope, "--get", f"user.{key}", check=False).strip()

        if not get("--local"):
            git("-C", str(path), "config", "--local", f"user.{key}", get() or value)


def setup(path, repository, *, undo=False):
    """Point one standalone clone at the broker, or remove that configuration."""
    path = Path(path).resolve()
    if not REPOSITORY.fullmatch(repository or ""):
        raise Denied("Repository must be OWNER/NAME")
    found = git_dir(path)
    if found is None:
        raise Denied("Not a Git checkout")

    def git(*args, check=True):
        return subprocess.run(["git", "-C", str(path), *args], capture_output=True, text=True, check=check).stdout

    marker = found / MARKER
    linked = found != path / ".git"
    if undo:
        if not marker.is_file():
            raise Denied("This checkout was not set up for the broker")
        previous = json.loads(marker.read_text())
        if not previous.get("linked_worktree"):
            git("remote", "set-url", "origin", previous["previous_url"])
            for key in ("credential.helper", "credential.useHttpPath", "core.sshCommand"):
                git("config", "--local", "--unset-all", key, check=False)
        marker.unlink()
        return {"path": str(path), "restored": True}
    url = git("config", "--get", "remote.origin.url").strip()
    if (repository_of(url) or "").lower() != repository.lower():
        # A deploy-key alias remote (git@github-...:OWNER/NAME) names the same repository.
        alias = re.match(r"^git@github-[\w.-]+:([\w.-]+/[\w.-]+?)(?:\.git)?$", url)
        if not alias or alias.group(1).lower() != repository.lower():
            raise Denied("origin is not that repository")
    if not marker.is_file():
        marker.write_text(json.dumps({"repository": repository, "previous_url": url,
                                      "linked_worktree": linked}) + "\n")
    # A linked worktree shares its config with the base clone and sibling worktrees,
    # so only the marker is written there; its session gets the launch environment.
    if not linked:
        # The user name in the URL keeps a user-level insteadOf rule from rerouting to an SSH key.
        git("remote", "set-url", "origin", f"{SCHEME}://x-access-token@{HOST}/{repository}.git")
        git("config", "--local", "--unset-all", "credential.helper", check=False)
        git("config", "--local", "--add", "credential.helper", "")
        git("config", "--local", "--add", "credential.helper", HELPER)
        git("config", "--local", "credential.useHttpPath", "true")
        git("config", "--local", "core.sshCommand", "/bin/false")
        ensure_identity(lambda *a, check=True: git(*a[2:], check=check), path)
    return {"path": str(path), "repository": repository, "linked_worktree": linked}


def checkout_problems(destination, entry, git_runner=subprocess.run):
    """Why a checkout is not ready for its worker: identity, owner, commit and credential setup."""
    destination = Path(destination)

    def read(*args):
        done = git_runner(["git", "-C", str(destination), *args], capture_output=True, text=True, check=False,
                          timeout=60)
        return done.stdout.strip() if done.returncode == 0 else ""

    problems = []
    if destination.is_symlink() or not (destination / ".git").is_dir():
        return ["it is not a standalone checkout"]
    if any(p.stat().st_uid != os.getuid() for p in (destination, destination / ".git")):
        problems.append("another account owns it")
    if (repository_of(read("config", "--get", "remote.origin.url")) or "").lower() != entry["repository"].lower():
        problems.append("origin is another repository")
    if read("rev-parse", "HEAD") != entry["sha"]:
        problems.append("HEAD is not the approved commit")
    if read("config", "--local", "--get-all", "credential.helper").splitlines()[-1:] != [HELPER]:
        problems.append("the managed credential helper is not configured")
    if not (destination / ".git" / MARKER).is_file():
        problems.append("it was not set up for the broker")
    return problems


def clone(url, destination, context=None, git_runner=subprocess.run):
    """Clone one approved checkout of the current assignment at its approved commit."""
    destination = Path(destination)
    context = context or broker("context")
    found = [c for c in context.get("checkouts") or [] if c["path"] == str(destination)]
    if not found:
        raise Denied("The approved assignment does not include a checkout at that path")
    entry = found[0]
    if (repository_of(url) or "").lower() != entry["repository"].lower():
        raise Denied("That is not the repository approved for this path")
    try:
        destination.mkdir()  # never touches existing work
    except FileExistsError:
        # A retry after a lost reply: accept a finished, unchanged clone and change nothing else.
        if checkout_problems(destination, entry, git_runner):
            raise Denied("The checkout folder already exists and is not the approved clone; "
                         "it was left unchanged") from None
        return {"path": str(destination), "sha": entry["sha"], "existing": True}

    def git(*args):
        git_runner(["git", *args], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=360)

    remote = f"{SCHEME}://x-access-token@{HOST}/{entry['repository']}.git"
    step = "clone"
    try:
        git("clone", "--no-checkout", "--", remote, str(destination))
        step = "checkout of the approved commit"
        git("-C", str(destination), "checkout", "-B", entry["branch"], entry["sha"])
        git("-C", str(destination), "branch", f"--set-upstream-to=origin/{entry['branch']}")
        step = "credential setup"
        setup(destination, entry["repository"])
        # A new worker account usually has no commit identity. One already configured is kept.
        ensure_identity(lambda *a, check=True: (git_runner(["git", *a], check=check, stdout=subprocess.PIPE,
                                                            stderr=subprocess.PIPE, text=True,
                                                            timeout=30).stdout or ""),
                        destination, context["account"])
        step = "readiness check"
        problems = checkout_problems(destination, entry, git_runner)
        if problems:
            raise Denied("The clone is not ready: " + "; ".join(problems))
    except (Denied, OSError, subprocess.SubprocessError) as exc:
        # This call created the folder and nothing else has used it, so a retry can start clean.
        shutil.rmtree(destination, ignore_errors=True)
        raise Denied(f"The {step} failed: {failure_detail(exc)}. Nothing was left behind; retry.") from None
    return {"path": str(destination), "sha": entry["sha"]}


def failure_detail(exc):
    """The last line Git or the broker gave, without anything that could be a credential."""
    if isinstance(exc, Denied):
        return str(exc)
    if isinstance(exc, subprocess.TimeoutExpired):
        return "it did not finish in time"
    text = getattr(exc, "stderr", None) or str(type(exc).__name__)
    if isinstance(text, bytes):
        text = text.decode(errors="replace")
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    text = lines[-1] if lines else type(exc).__name__
    text = re.sub(r"(?i)\b(?:gh[a-z]_|github_pat_)[A-Za-z0-9_]+", "[redacted]", text)
    return re.sub(r"(?<=://)[^/@\s]+@", "", text)[:200]


# ------------------------------------------------------------ readiness

SESSION_ENV = ("OMNIGENT_TERMINAL_LAUNCH_SESSION_ID", "OMNIGENT_RUNNER_PRIMARY_SESSION_ID", "OMNIGENT_SESSION_ID")
HARNESSES = ("claude", "codex", "agy", "opencode")
NOT_COVERED = ("not checked: the live connector list (/mcp), other MCP servers, plugin skills and write access. "
               "These results are reported from inside the session and are not a security boundary")


def harness_processes(session, proc=Path("/proc")):
    """(pid, name, environment) of this account's agent processes that name this Omnigent session."""
    found = []
    for entry in Path(proc).glob("[0-9]*"):
        try:
            argv = (entry / "cmdline").read_bytes().split(b"\0")
            name = os.path.basename(argv[0].decode(errors="replace"))
            if name not in HARNESSES:
                continue
            env = dict(item.split("=", 1) for item in
                       (entry / "environ").read_bytes().decode(errors="replace").split("\0") if "=" in item)
        except (OSError, IndexError):
            continue
        if session and session in [env.get(k) for k in SESSION_ENV]:
            found.append((int(entry.name), name, env))
    return found


def readiness(env=None, *, run=subprocess.run, processes=harness_processes):
    """(verdict, [(state, check, detail)]) for this session; no credentials are reported.

    States: ok (verified), unknown (could not be verified), fail, warn and note.
    Any fail is DEGRADED; otherwise any unknown is UNVERIFIED; only then READY.
    """
    env = dict(os.environ if env is None else env)
    results = []

    def add(state, check, detail):
        results.append((state, check, detail))

    def verify(passed, check, good, bad):
        add("ok" if passed else "fail", check, good if passed else bad)
        return passed

    def command(*argv, cwd=None, stdin=None):
        try:
            done = run(list(argv), capture_output=True, text=True, check=False, timeout=60, cwd=cwd, env=env,
                       input=stdin)
        except (OSError, subprocess.TimeoutExpired):
            return None
        return done.stdout.strip() if done.returncode == 0 else None

    def finish():
        add("note", "not covered", NOT_COVERED)
        states = {state for state, _, _ in results}
        return ("DEGRADED" if "fail" in states else "UNVERIFIED" if "unknown" in states else "READY"), results

    add("note", "account", pwd.getpwuid(os.getuid()).pw_name)
    routed = (env.get(MANAGED_ENV) == "1" and bool(env.get(WORKSPACE_ENV)) and bool(env.get("GIT_CONFIG_GLOBAL"))
              and env.get("GIT_SSH_COMMAND") == "/bin/false")
    verify(routed, "managed routing", "this shell has the managed launch environment",
           "this session was not started as managed (setting ROOTEDOPS_GH_MANAGED by hand does not make it so); "
           "git and gh may use the account's own logins")
    loaded = env.get("ROOTEDOPS_GH_LAUNCHER")
    verify(bool(loaded) and loaded == code_id(), "host launcher", "current",
           "the session was not started by the installed launcher; restart omnigent-host when the account is "
           "idle, then start a new session")
    missing = [k for k, v in CONNECTORS_OFF.items() if env.get(k) != v]
    verify(not missing, "connector settings", "set in this shell for claude.ai and synced-plugin connectors",
           "not set in this shell: " + ", ".join(missing))

    try:
        held = broker("context")
    except Denied as exc:
        add("fail", "assignment", str(exc))
        return finish()
    verify(held.get("state") == "active", "assignment",
           f"{held.get('id')} active, access ends {held.get('expires_at')} (tokens are renewed until then)",
           f"{held.get('id')} is {held.get('state')}")
    session, named = held.get("session_id"), [env.get(k) for k in SESSION_ENV if env.get(k)]
    if not session:
        add("fail", "session binding", "the assignment is not bound to a session")
    elif not named:
        add("unknown", "session binding", "bound, but this shell does not name its session")
    else:
        verify(session in named, "session binding", "bound to the session this shell belongs to",
               "bound to another session")
    add("ok" if held.get("task") else "warn", "task", held.get("task") or "none recorded")
    add("note", "isolation", f"{held.get('isolation')}: other sessions under this Linux account can read these "
        "files and use this access")

    found = processes(session) if session in named else []
    for pid, name, process_env in found:
        if name != "claude":
            add("unknown", "harness process", f"{name} {pid}: its connectors are not restricted or checked")
            continue
        verify(all(process_env.get(k) == v for k, v in CONNECTORS_OFF.items()), "harness process",
               f"claude {pid} of this session started with the connector settings",
               f"claude {pid} of this session started without the connector settings")
    if not found:
        add("unknown", "harness process", "no agent process of this session was found, so what it started "
            "with is unverified")

    checkouts = {c["path"]: c for c in held.get("checkouts") or []}
    if not checkouts:
        add("unknown", "approval", "assigned by the operator, not a browser launch: there is no "
            "identity-provider approval or approved starting commit to compare with")
        here = command("git", "rev-parse", "--show-toplevel")
        if verify(bool(here), "checkout", here or "", "run this inside the checkout"):
            checkouts = {here: {"path": here}}

    shim = shutil.which("gh", path=env.get("PATH"))
    shimmed = bool(shim) and (shim == SHIMS + "/gh" or os.path.realpath(shim).endswith("omnigent_github_client.py"))
    checked = set()
    for path, entry in checkouts.items():
        label = os.path.basename(path)

        def git(*args, stdin=None):
            return command("git", "-C", path, *args, stdin=stdin)

        name = entry.get("repository") or repository_of(git("config", "--get", "remote.origin.url"))
        allowed = held.get("repositories", {}).get(name)
        if not verify(allowed is not None, f"{label} origin", f"{name}: {', '.join(allowed or [])}",
                      "origin is not a repository of this assignment"):
            continue
        checked.add(name)
        head, base = git("rev-parse", "HEAD"), entry.get("sha")
        add("fail" if not head else "ok" if head == base else "note" if not base else "warn", f"{label} revision",
            f"{head}" + ("" if not base else " (the approved start)" if head == base
                         else f"; approved start was {base}"))
        # Omnigent 0.24.0 probes Git's untracked cache in new session workspaces; that folder is not the worker's.
        changed = git("status", "--porcelain", "--", ".", ":(exclude)mtime-test-*")
        add("ok" if changed == "" else "warn", f"{label} tree", "clean" if changed == "" else "has local changes")
        identity = (git("config", "--get", "user.name"), git("config", "--get", "user.email"))
        verify(all(identity), f"{label} commit identity", f"{identity[0]} <{identity[1]}>", "not configured")
        # A public repository answers a fetch anonymously, so the broker's credential is checked by itself.
        filled = git("credential", "fill", stdin=f"protocol={SCHEME}\nhost={HOST}\npath={name}.git\n\n") or ""
        helper = (git("config", "--get-all", "credential.helper") or "").splitlines()[-1:] == [HELPER]
        verify(helper and "username=x-access-token" in filled.splitlines()
               and (git("ls-remote", "--get-url", "origin") or "").startswith(f"{SCHEME}://"),
               f"{label} git credential", "issued by the broker", "Git would not use the broker for origin")
        verify(git("ls-remote", "origin", "HEAD") is not None, f"{label} git fetch", "works", "failed")
        verify(shimmed and command("gh", "api", f"repos/{name}", "--jq", ".full_name") == name,
               f"{label} gh read", "through the RootedOps gh",
               "failed" if shimmed else "gh here is not the RootedOps one and may use a personal login")
    for name in sorted(set(held.get("repositories", {})) - checked):
        add("unknown", f"{name}", "assigned, but no checkout of it was checked")
    return finish()


def main(argv=None, program=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    program = program or Path(sys.argv[0]).name
    if program == "gh":
        return gh(argv)
    if program == "git-credential-rootedops":
        return credential(argv[0] if argv else "get")
    try:
        if argv[:1] in (["setup"], ["restore"]) and len(argv) == 3:
            print(json.dumps(setup(argv[1], argv[2], undo=argv[0] == "restore")))
            return 0
        if argv[:1] == ["clone"] and len(argv) == 3:
            print(json.dumps(clone(argv[1], argv[2])))
            return 0
        if argv in (["check"], ["check", "--json"]):
            verdict, results = readiness()
            if "--json" in argv:
                print(json.dumps({"verdict": verdict, "checks": [dict(zip(("state", "check", "detail"), r))
                                                                 for r in results]}, indent=2))
            else:
                for state, check, detail in results:
                    print(f"{state.upper()} {check}: {detail}")
                print({"READY": "READY", "UNVERIFIED": "UNVERIFIED: see the UNKNOWN lines",
                       "DEGRADED": "DEGRADED: do not treat this session as managed"}[verdict])
            return {"READY": 0, "UNVERIFIED": 4, "DEGRADED": 3}[verdict]
        if argv == ["status"]:
            managed = is_managed(os.getcwd())
            print(json.dumps({"managed": managed, "assignment": broker("context") if managed else None}, indent=2))
            return 0
    except (Denied, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        print(f"rootedops: {exc if isinstance(exc, Denied) else 'git failed'}", file=sys.stderr)
        return 4
    print("usage: setup|restore PATH OWNER/NAME, check [--json], or status", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
