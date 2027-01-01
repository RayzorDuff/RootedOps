#!/usr/bin/env python3
"""Activate, check and remove conversational chat on one worker account (RootedOps #368).

One nonsecret file describes the installation; every command can be repeated.

  sudo python3 scripts/agentworks_chat_host.py host apply|verify|rollback   --config /etc/agentworks/chat.json
  python3 scripts/agentworks_chat_host.py     server apply|verify|rollback --config /etc/agentworks/chat.json

``host`` gives the chat account its own copy of the gate code, so other accounts' running sessions are not touched,
and the search program, chat folder and settings. ``server`` (the operator) renders the agents and adds the Compose
override to the rollout configuration. Neither restarts a service or changes the enforcement mode.
"""

import argparse
import filecmp
import json
import os
import pwd
import re
import shutil
import subprocess
import sys
import zoneinfo
from pathlib import Path

GATES = "usr/local/lib/rootedops/chat-enforcement"
PUBLIC = "var/lib/agentworks/chat-host.json"
DROPIN = ".config/systemd/user/omnigent-host.service.d/zz-agentworks-chat.conf"
ACCOUNT_STATE = ".local/state/agentworks-chat/before.json"
ROLLOUT = ".config/rootedops/omnigent-rollout.json"
OVERRIDE = "docker/docker-compose.omnigent-chat.yml"
ENV_KEY = "AGENTWORKS_CHAT_AGENT_DIR"
VENV_PYTHON = ".local/opt/omnigent-v0.24.0/bin/python"
PROVIDER = "claude-subscription"


class ActivationError(Exception):
    pass


def load_config(path):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    wanted = {"account", "server", "workspace", "scope", "projects", "disclose_private_history", "checkout"}
    if set(data) - {"timezone", "web_workspace"} != wanted:
        raise ActivationError(f"{path} must have {', '.join(sorted(wanted))}, and may have timezone and web_workspace")
    if "web_workspace" in data and (not str(data["web_workspace"]).startswith("/")
                                    or os.path.normpath(data["web_workspace"]) in ("/", data["workspace"])
                                    or os.path.normpath(data["web_workspace"]) != data["web_workspace"]):
        raise ActivationError("web_workspace must be its own canonical absolute folder")
    if "timezone" in data and data["timezone"] not in zoneinfo.available_timezones():
        raise ActivationError("timezone must be an IANA name such as America/Denver")
    if not re.fullmatch(r"[a-z_][a-z0-9_-]*", data["account"]) or not re.fullmatch(r"[a-z][a-z0-9-]*", data["scope"]):
        raise ActivationError("account and scope must be plain lower-case names")
    if not isinstance(data["projects"], list) or not data["projects"] \
            or not all(isinstance(p, str) and p and "*" not in p for p in data["projects"]):
        raise ActivationError("projects must name each Omnigent project; there is no wildcard")
    if not isinstance(data["disclose_private_history"], bool):
        raise ActivationError("disclose_private_history must be true or false")
    return data


def write(path, text, mode):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".new")
    temporary.write_text(text, encoding="utf-8")
    temporary.chmod(mode)
    os.replace(temporary, path)


def read(path):
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None


def remember(state, paths):
    """Keep what each file held before the first change to it, so that rollback is exact."""
    before = json.loads(read(state) or "{}")
    for path in paths:
        before.setdefault(str(path), {"text": read(path), "mode": path.stat().st_mode & 0o777 if path.exists() else 0})
    write(state, json.dumps(before, indent=1), 0o600)


def restore(state):
    before = json.loads(read(state) or "{}")
    for name, entry in before.items():
        if entry["text"] is None:
            Path(name).unlink(missing_ok=True)
        else:
            write(Path(name), entry["text"], entry["mode"])
    state.unlink(missing_ok=True)
    return sorted(before)


def with_provider(text):
    """``config.yaml`` with the subscription provider, keeping everything already in it."""
    text = text or ""
    if re.search(rf"^\s+{PROVIDER}:", text, re.M):
        return text
    entry = ["{0}%s:" % PROVIDER, "{0}{0}kind: subscription", "{0}{0}cli: claude"]
    block = re.search(r"^providers:[ \t]*\n", text, re.M)
    if block is None:
        if re.search(r"^providers:", text, re.M):
            raise ActivationError("add claude-subscription to providers in config.yaml by hand: unexpected layout")
        indent = "  "
        return text + ("" if not text or text.endswith("\n") else "\n") + "providers:\n" + \
            "".join(line.format(indent) + "\n" for line in entry)
    child = re.match(r"( +)\S", text[block.end():])
    indent = child[1] if child else "  "
    return text[:block.end()] + "".join(line.format(indent) + "\n" for line in entry) + text[block.end():]


def without_provider(text):
    """``config.yaml`` without the entry ``with_provider`` added; later changes by others stay."""
    return re.sub(rf"^([ \t]+){PROVIDER}:[ \t]*\n(?:\1[ \t]+(?:kind: subscription|cli: claude)[ \t]*\n)+", "", text,
                  flags=re.M)


def account_files(config, home, gates):
    scope = {"omnigent_projects": config["projects"],
             "disclose_to": ["claude"] if config["disclose_private_history"] else []}
    return {
        home / ".config/agentworks/chat-host.json": json.dumps(
            {k: config[k] for k in ("workspace", "web_workspace") if k in config}) + "\n",
        home / ".config/agentworks/memory.json": json.dumps(
            {"server": config["server"], "native_stores": [], "scopes": {config["scope"]: scope}}, indent=2) + "\n",
        home / ".omnigent/config.yaml": with_provider(read(home / ".omnigent/config.yaml")),
        home / DROPIN: f"[Service]\nEnvironment=PYTHONPATH={gates}\n"
                       + (f"Environment=TZ={config['timezone']}\n" if config.get("timezone") else ""),
    }


def account(config, action, gates, home):
    """Runs as the chat account: only it writes inside its home."""
    state = home / ACCOUNT_STATE
    if action == "rollback":
        settings = home / ".omnigent/config.yaml"
        before = json.loads(read(state) or "{}")
        added = str(settings) in before and PROVIDER not in (before[str(settings)]["text"] or "")
        if added and read(settings) != with_provider(before[str(settings)]["text"]):
            # Omnigent or an operator changed it since: remove only the entry that was added.
            write(settings, without_provider(read(settings) or ""), 0o600)
            before.pop(str(settings))
            write(state, json.dumps(before), 0o600)
        return {"ok": True, "restored": restore(state)}
    wanted = account_files(config, home, gates)
    if action == "apply":
        in_use = json.loads(read(home / ".config/agentworks/chat-host.json") or "{}").values()
        for folder in [Path(config[k]) for k in ("workspace", "web_workspace") if k in config]:
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            if str(folder) not in in_use and any(folder.iterdir()):
                raise ActivationError(f"the chat folder {folder} must be empty")
        remember(state, wanted)
        for path, text in wanted.items():
            write(path, text, 0o600)
    differ = [str(p) for p, text in wanted.items() if read(p) != text]
    host = re.search(r"host_id:\s*(\S+)", read(home / ".omnigent/config.yaml") or "")
    return {"ok": not differ and host is not None, "differ": differ, "host_id": host[1] if host else None}


def same_code(source, target):
    names = sorted(p.name for p in source.glob("*.py"))
    return target.is_dir() and sorted(p.name for p in target.glob("*.py")) == names \
        and not filecmp.cmpfiles(source, target, names, shallow=False)[1]


class Host:
    def __init__(self, config, root, run=subprocess.run):
        self.config, self.root, self.run = config, Path(root), run
        self.source = Path(__file__).resolve().parent.parent
        self.gates = self.root / GATES
        name = config["account"]
        if self.root == Path("/"):
            entry = pwd.getpwnam(name)
            self.home, self.uid = Path(entry.pw_dir), entry.pw_uid
        else:  # tests: a home below the root, no user switch
            self.home, self.uid = self.root / "home" / name, None

    def call(self, argv, **kw):
        done = self.run(argv, capture_output=True, text=True, **kw)
        if done.returncode != 0:
            raise ActivationError(f"{' '.join(map(str, argv[:6]))}: {(done.stderr or done.stdout).strip()[-400:]}")
        return done.stdout

    def as_account(self, argv, extra=(), **kw):
        if self.uid is None:
            return self.call(argv, env=dict(os.environ, HOME=str(self.home)), **kw)
        return self.call(["runuser", "-u", self.config["account"], "--", "env", "-i", f"HOME={self.home}",
                          f"PATH={self.home}/.local/bin:/usr/local/bin:/usr/bin:/bin", f"XDG_RUNTIME_DIR=/run/user/{self.uid}", *extra, *argv],
                         **kw)

    def account_step(self, action):
        python = sys.executable if self.uid is None else str(self.home / VENV_PYTHON)
        # The script goes through standard input: the account need not be able to read the operator's checkout.
        return json.loads(self.as_account([python, "-I", "-", "account", action, "--gates", str(self.gates),
                                           "--home", str(self.home), "--config-json", json.dumps(self.config)],
                                          input=Path(__file__).read_text(encoding="utf-8")))

    def apply(self, memory=True):
        gate_source = self.source / "docker/omnigent/enforcement"
        if not same_code(gate_source, self.gates):
            staged = self.gates.with_name(self.gates.name + ".new")
            shutil.rmtree(staged, ignore_errors=True)
            staged.mkdir(parents=True)
            for path in gate_source.glob("*.py"):
                shutil.copyfile(path, staged / path.name)
                (staged / path.name).chmod(0o644)
            staged.chmod(0o755)
            shutil.rmtree(self.gates, ignore_errors=True)
            staged.rename(self.gates)
        public = json.loads(read(self.root / PUBLIC) or "{}")
        installed = public.get("memory_installed_here",
                               memory and not (self.root / "usr/local/bin/agentworks-memory").exists())
        if memory:
            self.call(["bash", str(self.source / "scripts/install_agentworks_memory.sh")])
        done = self.account_step("apply")
        write(self.root / PUBLIC, json.dumps({"host_id": done["host_id"], "memory_installed_here": installed}) + "\n",
              0o644)
        if self.uid is not None:
            self.as_account(["systemctl", "--user", "daemon-reload"])
        return {"ok": done["ok"], "host_id": done["host_id"], "differ": done["differ"],
                "next": f"when {self.config['account']} has no active session: "
                        f"systemctl --user -M {self.config['account']}@ restart omnigent-host"}

    def verify(self):
        checks = {"gate_code": same_code(self.source / "docker/omnigent/enforcement", self.gates),
                  "account_files": self.account_step("verify")["ok"]}
        python = str(self.home / VENV_PYTHON)
        gates = [f"PYTHONPATH={self.gates}"]
        checks["claude_restricted"] = self.config["workspace"] in self.as_account(
            [python, "-P", "-c", "import rootedops_chat_claude as c; print(c.chat_folder())"], extra=gates)
        checks["claude_signed_in"] = '"loggedIn": true' in self.as_account(["claude", "auth", "status"])
        self.as_account(["agentworks-memory", "sync"])
        checks["recall_limited_to_projects"] = self.index_within_projects()
        return {"ok": all(checks.values()), "checks": checks}

    def index_within_projects(self):
        """Every indexed conversation belongs to a named project, and no other scope or store is indexed."""
        code = ("import json,pathlib,sys; s=pathlib.Path.home()/'.local/state/agentworks-memory'; "
                "print(json.dumps({str(p.parent.name): json.loads(p.read_text()) for p in s.rglob('built.json')}))")
        built = json.loads(self.as_account(["python3", "-I", "-c", code]))
        return set(built) == {self.config["scope"]} and all(
            row[0] in self.config["projects"] for row in built[self.config["scope"]].get("omnigent", []))

    def rollback(self):
        done = self.account_step("rollback")
        public = json.loads(read(self.root / PUBLIC) or "{}")
        if public.get("memory_installed_here"):
            self.call(["bash", str(self.source / "scripts/install_agentworks_memory.sh"), "--uninstall"])
        shutil.rmtree(self.gates, ignore_errors=True)
        (self.root / PUBLIC).unlink(missing_ok=True)
        if self.uid is not None:
            self.as_account(["systemctl", "--user", "daemon-reload"])
        return {"ok": True, "restored": done["restored"],
                "next": f"systemctl --user -M {self.config['account']}@ restart omnigent-host"}


def env_value(text, key):
    found = re.findall(rf"^{key}=(.*)$", text or "", re.M)
    return found[-1].strip().strip("\"'") if found else ""


class Server:
    def __init__(self, config, root, home=None):
        self.config, self.root, self.home = config, Path(root), Path(home or Path.home())
        self.checkout = Path(config["checkout"])
        self.out = self.home / "agentworks-chat-agents"
        self.rollout = self.home / ROLLOUT

    def env_file(self):
        rollout = json.loads(self.rollout.read_text(encoding="utf-8"))
        return Path(rollout.get("env_file") or self.checkout / ".env")

    def apply(self):
        public = json.loads(read(self.root / PUBLIC) or "{}")
        if not public.get("host_id"):
            raise ActivationError("run 'host apply' first")
        env_file = self.env_file()
        pinned = env_value(read(env_file), "OMNIGENT_AGENT_SPEC_DIR")
        argv = [sys.executable, str(Path(__file__).with_name("agentworks_chat.py")), "render", "--out", str(self.out),
                "--provider", "claude", "--workspace", self.config["workspace"], "--claude-host", public["host_id"]]
        if "web_workspace" in self.config:
            argv += ["--web-search", "claude", "--web-workspace", self.config["web_workspace"]]
        if self.config["disclose_private_history"]:
            argv += ["--scope", self.config["scope"], "--approve-context", f"claude:{self.config['scope']}"]
        if pinned:
            argv += ["--server-env", str(Path(pinned) / "server.env")]  # missing file fails: pinned agents are kept
        done = subprocess.run(argv, capture_output=True, text=True)
        if done.returncode != 0:
            raise ActivationError(done.stderr.strip())
        for path in (env_file, self.rollout):  # a copy of each as it was before the first activation
            copy = path.with_name(path.name + ".before-chat")
            if not copy.exists():
                shutil.copy2(path, copy)
        lines = [line for line in (read(env_file) or "").splitlines() if not line.startswith(ENV_KEY + "=")]
        write(env_file, "\n".join([*lines, f"{ENV_KEY}={self.out}"]) + "\n", env_file.stat().st_mode & 0o777)
        rollout = json.loads(self.rollout.read_text(encoding="utf-8"))
        override = str(self.checkout / OVERRIDE)
        if override not in rollout.setdefault("compose_override_files", []):
            rollout["compose_override_files"].append(override)
            write(self.rollout, json.dumps(rollout, indent=1) + "\n", self.rollout.stat().st_mode & 0o777)
        return {"ok": True, "agents": json.loads(done.stdout)["agents"], "next": "omnigent_rollout.sh plan, apply"}

    def verify(self):
        rollout = json.loads(self.rollout.read_text(encoding="utf-8"))
        checks = {"override_listed": str(self.checkout / OVERRIDE) in rollout.get("compose_override_files", []),
                  "env_set": env_value(read(self.env_file()), ENV_KEY) == str(self.out),
                  "agents_rendered": (self.out / "chat-manifest.json").is_file()}
        return {"ok": all(checks.values()), "checks": checks}

    def rollback(self):
        """Remove only what ``apply`` added, so that later changes to these files stay."""
        env_file = self.env_file()
        text = read(env_file) or ""
        lines = [line for line in text.splitlines() if not line.startswith(ENV_KEY + "=")]
        if len(lines) != len(text.splitlines()):
            write(env_file, "".join(line + "\n" for line in lines), env_file.stat().st_mode & 0o777)
        rollout = json.loads(self.rollout.read_text(encoding="utf-8"))
        override = str(self.checkout / OVERRIDE)
        if override in rollout.get("compose_override_files", []):
            rollout["compose_override_files"].remove(override)
            write(self.rollout, json.dumps(rollout, indent=1) + "\n", self.rollout.stat().st_mode & 0o777)
        if (self.out / "chat-manifest.json").is_file():
            shutil.rmtree(self.out)
        return {"ok": True, "next": "omnigent_rollout.sh plan, apply"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("side", choices=("host", "server", "account"))
    parser.add_argument("action", choices=("apply", "verify", "rollback"))
    parser.add_argument("--config", default="/etc/agentworks/chat.json")
    parser.add_argument("--root", default="/", help="tests only")
    parser.add_argument("--config-json", help=argparse.SUPPRESS)
    parser.add_argument("--gates", help=argparse.SUPPRESS)
    parser.add_argument("--home", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        if args.side == "account":
            out = account(json.loads(args.config_json), args.action, args.gates, Path(args.home))
        elif args.side == "host":
            if args.root == "/" and os.geteuid() != 0:
                raise ActivationError("run 'host' as root")
            out = getattr(Host(load_config(args.config), args.root), args.action)()
        else:
            out = getattr(Server(load_config(args.config), args.root), args.action)()
    except (ActivationError, OSError, ValueError, KeyError) as exc:
        print(f"agentworks-chat-host: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(out, indent=2))
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
