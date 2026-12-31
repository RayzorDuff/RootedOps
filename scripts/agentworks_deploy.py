#!/usr/bin/env python3
"""One view of an AgentWorks deployment: deploy, plan, apply, verify, status, recover, rollback.

It composes the existing tools (the Omnigent rollout, the broker installer and the host drop-in renderer) and
keeps no state of its own: every step is judged by looking at the system, so an interrupted run is resumed by
running it again. A deployment crosses three identities: ``deploy`` (as root) drives all of them, and
``apply --role`` changes only what one identity owns. It never restarts a worker host, because that ends the sessions on it.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import types

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agentworks_coordinator as coordinator  # noqa: E402
import agentworks_release as release  # noqa: E402
import ai_worker_orchestration as orch  # noqa: E402
import github_broker_recovery as gbr  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
ROLES = ("operator", "root", "worker")
UNIT = "rootedops-github-broker.service"
BOOT_SOURCE = "config/agentworks/nginx-boot-readiness.conf"
BOOT_TARGET = "etc/systemd/system/nginx.service.d/rootedops-boot-readiness.conf"
LIBEXEC = "usr/local/libexec/rootedops-github"
BROKER_CONFIG = "etc/rootedops/github-broker/config.json"
# Operator-written, root-owned: the broker's "launch" section. Absent means this host has no launch page.
LAUNCH_SOURCE = "etc/agentworks/launch.json"
LAUNCH_KEYS = ("issuer", "client_id", "authorization_endpoint", "token_endpoint", "redirect_uri", "public_key",
               "approvers", "hosts")
EXIT = {"ok": 0, "failed": 1, "pending": 3}


class DeployError(Exception):
    pass


class Deployment:
    def __init__(self, *, approved_sha=None, role=None, repo=ROOT, install_root=Path("/"), home=None,
                 db=None, server=None, runner=subprocess.run):
        self.sha, self.role, self.repo = approved_sha, role, Path(repo)
        self.root, self.home = Path(install_root), Path(home or Path.home())
        self.db = Path(db) if db else orch.DEFAULT_DB
        self.server, self.run = server, runner

    def command(self, *argv, **kw):
        return self.run(list(argv), capture_output=True, text=True, check=False, **kw)

    def must(self, *argv, **kw):
        done = self.command(*argv, **kw)
        if done.returncode != 0:
            raise DeployError(f"{' '.join(argv[:3])} failed: {(done.stderr or done.stdout).strip()[-400:]}")

    # ---- each step: (state, detail). state is done, pending, blocked, unknown or not_applicable.

    def check_source(self):
        who = release.identity(self.repo)
        if not self.sha:
            return "unknown", f"checkout is {who['revision']}; name the approved commit with --approved-sha"
        if who["revision"] != self.sha or not who["clean"]:
            return "blocked", f"checkout is {who['revision']} (clean: {who['clean']}), not a clean {self.sha}"
        bad = release.problems(self.repo)
        return ("blocked", "; ".join(bad)) if bad else ("done", f"AgentWorks {who['version']} at {self.sha}")

    def check_control_plane(self):
        if self.role != "operator":
            return "unknown", "only the operator can verify the Omnigent rollout"
        done = self.command("bash", str(self.repo / "scripts/omnigent_rollout.sh"), "verify")
        return ("done", "rollout verify passed") if done.returncode == 0 else \
            ("pending", "rollout verify did not pass: " + (done.stdout or done.stderr).strip()[-300:])

    def check_broker_files(self):
        found = gbr.verify_installed(self.repo, self.root)
        stamp = release.installed(self.root / LIBEXEC) or {}
        if found["ok"] and self.sha and stamp.get("revision") == self.sha:
            return "done", f"installed from {self.sha}"
        return "pending", "; ".join(found["problems"]) or f"installed from {stamp.get('revision', 'unstamped')}"

    def check_broker_service(self):
        if not (self.root / BROKER_CONFIG).exists() and self.role == "root":
            return "blocked", "the broker has no config.json; see the GitHub App guide"
        done = self.command("systemctl", "is-active", UNIT)
        return ("done", "active") if done.returncode == 0 else ("pending", (done.stdout or "").strip() or "inactive")

    def _launch_config(self):
        """(desired section, broker configuration, problem)."""
        try:
            wanted = json.loads((self.root / LAUNCH_SOURCE).read_text(encoding="utf-8"))
            current = json.loads((self.root / BROKER_CONFIG).read_text(encoding="utf-8"))
        except ValueError as exc:
            return None, None, f"not valid JSON: {exc}"
        missing = [k for k in LAUNCH_KEYS if not isinstance(wanted, dict) or not wanted.get(k)]
        if missing:
            return None, None, f"{LAUNCH_SOURCE} lacks " + ", ".join(missing)
        key = self.root / str(wanted["public_key"]).lstrip("/")
        if (not key.is_file() or key.is_symlink() or key.stat().st_mode & 0o022
                or (self.root == Path("/") and key.stat().st_uid != 0)):
            return None, None, f"{wanted['public_key']} must be a root-owned file that only root can write"
        if subprocess.run(["openssl", "rsa", "-pubin", "-in", str(key), "-noout"],
                          capture_output=True, check=False).returncode != 0:
            return None, None, f"{wanted['public_key']} is not an RSA public key"
        problem = self._launch_refusal(wanted, current)
        return (None, None, problem) if problem else (wanted, current, None)

    @staticmethod
    def _launch_refusal(wanted, current):
        """What the broker itself would refuse at start, found before anything is changed."""
        import omnigent_github_broker as broker

        try:
            if not str(wanted["redirect_uri"]).endswith("/agentworks/launch"):
                return "redirect_uri must be the address of the launch page, ending in /agentworks/launch"
            workers = dict(enumerate(current.get("worker_accounts", [])))
            broker.launching.Launch(types.SimpleNamespace(workers=workers), broker, wanted)
        except broker.Refused as exc:
            return str(exc)
        except (AttributeError, KeyError, TypeError, ValueError):
            return f"{LAUNCH_SOURCE} has a value of the wrong type"
        return None

    def check_launch_config(self):
        if not (self.root / LAUNCH_SOURCE).exists():
            return "not_applicable", f"no /{LAUNCH_SOURCE}"
        if self.role != "root":
            return "unknown", "root checks the broker's launch settings"
        wanted, current, problem = self._launch_config()
        if problem:
            return "blocked", problem
        return ("done", "configured") if current.get("launch") == wanted else \
            ("pending", "the broker's launch section differs")

    def apply_launch_config(self):
        wanted, current, problem = self._launch_config()
        if problem:
            raise DeployError(problem)
        target = self.root / BROKER_CONFIG
        temporary = target.with_name(target.name + ".new")
        temporary.write_text(json.dumps(dict(current, launch=wanted), indent=2) + "\n", encoding="utf-8")
        temporary.chmod(target.stat().st_mode & 0o777)
        os.replace(temporary, target)

    def check_boot_readiness(self):
        if not (self.root / "etc/nginx").is_dir():
            return "not_applicable", "no nginx on this host"
        try:
            same = (self.root / BOOT_TARGET).read_bytes() == (self.repo / BOOT_SOURCE).read_bytes()
        except OSError:
            same = False
        return ("done", "installed") if same else ("pending", "nginx has no bounded boot retry")

    def check_worker_host(self):
        if self.role != "worker":
            return "unknown", "each worker checks its own host service"
        found = gbr.verify_worker_host(self.home)
        return ("done", f"host {found['host'].get('name')}") if found["ok"] else \
            ("pending", "; ".join(found["problems"]))

    def apply_control_plane(self):
        if not self.db.exists():
            held = True  # no orchestration store yet, so nothing was started through it
        else:
            held = orch.maintenance_hold(orch.Store(self.db, create=False)) is not None
        if not held:
            raise DeployError("hold new work first: ai_worker_orchestration.py hold --reason upgrade")
        self.must("bash", str(self.repo / "scripts/omnigent_rollout.sh"), "apply", "--approved-sha", self.sha)

    def apply_broker_files(self):
        argv = ["bash", str(self.repo / "scripts/install_omnigent_github_broker.sh")]
        if self.root != Path("/"):
            argv = ["env", f"DESTDIR={self.root}", *argv]
        self.must(*argv)

    def apply_broker_service(self):
        self.must("systemctl", "daemon-reload")
        self.must("systemctl", "enable", UNIT)
        self.must("systemctl", "restart", UNIT)

    def apply_boot_readiness(self):
        self._replace(self.root / BOOT_TARGET, (self.repo / BOOT_SOURCE).read_text(encoding="utf-8"))
        self.must("systemctl", "daemon-reload")

    def apply_worker_host(self):
        # Rendered and validated in full before the live file is touched (#337).
        text = gbr.render_host_dropin(self.home, self.server)
        self._replace(self.home / gbr.DROPIN, text)
        # Without a user manager there is nothing to reload; the file is read when one starts.
        if self.root != Path("/") or os.path.exists(f"/run/user/{os.getuid()}/bus"):
            self.must("systemctl", "--user", "daemon-reload")

    @staticmethod
    def _replace(target, text):
        target.parent.mkdir(parents=True, exist_ok=True)
        previous = target.with_name(target.name + ".previous")
        if target.exists() and target.read_text(encoding="utf-8") != text:
            shutil.copy2(target, previous)
        temporary = target.with_name(target.name + ".new")
        temporary.write_text(text, encoding="utf-8")
        temporary.chmod(0o644)
        os.replace(temporary, target)

    STEPS = (("source", None, "check out the approved commit"),
             ("control_plane", "operator", "omnigent_rollout.sh apply"),
             ("broker_files", "root", "install_omnigent_github_broker.sh"),
             ("launch_config", "root", "write the broker's launch section"),
             ("broker_service", "root", "restart " + UNIT),
             ("boot_readiness", "root", "install the nginx boot retry"),
             ("worker_host", "worker", "render the host drop-in"))

    def status(self):
        steps = []
        for name, role, action in self.STEPS:
            try:
                state, detail = getattr(self, f"check_{name}")()
            except (OSError, release.ReleaseError, gbr.BrokerRecoveryError, orch.OrchestrationError) as exc:
                state, detail = "blocked", str(exc)
            steps.append({"step": name, "run_as": role, "state": state, "action": action, "detail": detail})
        work = None
        if self.role == "operator" and self.db.exists():
            work = orch.drain_status(orch.Store(self.db, create=False))
        return {"ok": all(s["state"] in ("done", "not_applicable") for s in steps), "role": self.role,
                "approved_sha": self.sha, "steps": steps, "work": work}

    def apply(self):
        if not self.sha or self.role not in ROLES:
            raise DeployError("apply needs --approved-sha and --role")
        if (os.geteuid() == 0) != (self.role == "root") and self.root == Path("/"):
            raise DeployError("run --role root as root, and the other roles not as root")
        state, detail = self.check_source()
        if state != "done":
            raise DeployError(detail)
        applied = []
        for name, role, _ in self.STEPS:
            if role != self.role:
                continue
            state, detail = getattr(self, f"check_{name}")()
            # Files that changed under a running broker need the restart even though it is active.
            if state == "pending" or (name == "broker_service" and {"broker_files", "launch_config"} & set(applied) and state == "done"):
                getattr(self, f"apply_{name}")()
                applied.append(name)
                after, detail = getattr(self, f"check_{name}")()
                if after != "done":
                    raise DeployError(f"{name} did not verify after applying: {detail}")
            elif state == "blocked":
                raise DeployError(f"{name}: {detail}")
        out = self.status()
        out["applied"] = applied
        if "worker_host" in applied:
            out["next"] = ("when no session is active on this host: systemctl --user restart omnigent-host; "
                           "it was not restarted")
        return out

    def recover(self):
        """Finish or undo an interrupted control-plane rollout; other steps are simply applied again."""
        if self.role == "operator":
            self.must("bash", str(self.repo / "scripts/omnigent_rollout.sh"), "recover")
        return self.apply()

    def rollback(self):
        if self.role == "operator":
            self.must("bash", str(self.repo / "scripts/omnigent_rollout.sh"), "rollback")
            return {"ok": True, "restored": ["control_plane"]}
        target = {"root": self.root / BOOT_TARGET, "worker": self.home / gbr.DROPIN}.get(self.role)
        if target is None:
            raise DeployError("rollback needs --role")
        previous = target.with_name(target.name + ".previous")
        restored = []
        if previous.exists():
            os.replace(previous, target)
            self.must("systemctl", *(["--user"] if self.role == "worker" else []), "daemon-reload")
            restored.append(str(target))
        note = None
        if self.role == "root":
            note = ("broker files: check out the previously deployed commit and run apply with it; "
                    "the installed stamp names the current one")
        return {"ok": True, "restored": restored, "note": note}


def helper(args):
    """Small operations the coordinator runs under the identity that owns the data."""
    home = Path.home()
    if args.command == "logins":
        out = {}
        for name in coordinator.LOGINS:
            try:
                info = (home / name).stat()
            except OSError:
                continue
            out[name] = [info.st_size, info.st_mtime_ns]
    elif args.command == "dropin":
        target = home / gbr.DROPIN
        if args.restore:
            text = json.load(sys.stdin)["text"]
            if text is None:
                target.unlink(missing_ok=True)
            else:
                Deployment._replace(target, text)
            if os.path.exists(f"/run/user/{os.getuid()}/bus"):
                subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True, check=False)
        out = {"text": target.read_text(encoding="utf-8") if target.exists() else None}
    elif args.command == "host-launcher":
        import omnigent_github_client as client
        try:
            running = (home / client.HOST_STATE).read_text(encoding="utf-8").strip()
        except OSError:
            running = None
        out = {"running": running, "installed": client.code_id((args.install_root or Path("/")) / LIBEXEC)}
        out["current"] = bool(out["installed"]) and running == out["installed"]
    elif args.command == "store-version":
        out = {"version": orch.stored_schema_version(args.db)}
    elif args.command == "migrate-store":
        out = orch.migrate_store(args.db)
    else:
        out = coordinator.backup_database(args.db, args.out)
    print(json.dumps(out, sort_keys=True))
    return EXIT["ok"]


HELPERS = ("logins", "dropin", "host-launcher", "store-version", "migrate-store", "backup-db")


def main(argv=None, **overrides):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("command", choices=("deploy", "preflight", "plan", "apply", "verify", "status", "recover", "rollback",
                                            *HELPERS))
    parser.add_argument("--approved-sha")
    parser.add_argument("--role", choices=ROLES)
    parser.add_argument("--server", help="Omnigent server URL for a worker host that does not record one")
    parser.add_argument("--db", help="operator's orchestration database")
    parser.add_argument("--config", help="deploy and rollback: configuration (default /etc/agentworks/deploy.json)")
    parser.add_argument("--source", help="deploy: the clean checkout to export, instead of the configured one")
    parser.add_argument("--allow-active", action="store_true",
                        help="deploy: continue although checkpointed work is still active")
    parser.add_argument("--install-root", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--out", help=argparse.SUPPRESS)
    parser.add_argument("--restore", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.install_root:
        overrides.setdefault("install_root", args.install_root)
    try:
        if args.command in HELPERS:
            return helper(args)
        if args.command in ("deploy", "preflight") or (args.command == "rollback" and not args.role):
            if os.geteuid() != 0 and "install_root" not in overrides:
                raise DeployError(f"run {args.command} as root; it switches to the operator and workers itself")
            joint = coordinator.Coordinator(
                approved_sha=args.approved_sha, config=args.config, source=args.source,
                allow_active=args.allow_active, fault=os.environ.get("AGENTWORKS_DEPLOY_FAULT"),
                **({"install_root": overrides["install_root"]} if "install_root" in overrides else {}))
            out = joint.preflight_only() if args.command == "preflight" else getattr(joint, args.command)()
            print(json.dumps(out, indent=2, sort_keys=True))
            return EXIT["ok"] if out["ok"] else EXIT["failed"]
    except (DeployError, coordinator.CoordinationError, OSError, ValueError, release.ReleaseError,
            orch.OrchestrationError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return EXIT["failed"]
    deployment = Deployment(approved_sha=args.approved_sha, role=args.role, server=args.server, db=args.db,
                            **overrides)
    try:
        if args.command in ("plan", "status", "verify"):
            out = deployment.status()
            if args.command == "plan":
                out["steps"] = [s for s in out["steps"] if s["state"] not in ("done", "not_applicable")]
        else:
            out = getattr(deployment, args.command)()
    except (DeployError, OSError, release.ReleaseError, gbr.BrokerRecoveryError, orch.OrchestrationError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return EXIT["failed"]
    print(json.dumps(out, indent=2, sort_keys=True))
    if args.command == "verify":
        return EXIT["ok"] if out["ok"] else EXIT["pending"]
    return EXIT["ok"]


if __name__ == "__main__":
    sys.exit(main())
