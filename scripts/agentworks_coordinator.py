#!/usr/bin/env python3
"""The single operator command behind ``agentworks_deploy.py deploy`` (#344, #337).

Run as root. It runs each step under the identity that owns it (operator, root, each worker), so the
privilege boundaries stay while nobody switches shells. The approved commit is exported to a root-owned,
immutable release directory and everything root and the workers execute comes from there. Before anything is
changed, work is held and the state to return to is saved. A journal makes an interrupted run resumable by
running the same command again; ``rollback`` restores the saved files. It never restarts a worker host and
never reads a provider credential.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import pwd
import shutil
import signal
import sqlite3
import ssl
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agentworks_release as release
import omnigent_github_launch as launching  # noqa: E402

CONFIG = "etc/agentworks/deploy.json"
STATE = "var/lib/agentworks"
BROKER_STATE = "var/lib/rootedops-github-broker"
UNIT = "rootedops-github-broker.service"
DB_RELATIVE = ".local/state/rootedops/orchestration.sqlite3"
# Root-owned files a deployment may change; saved before, restored by rollback.
ROOT_FILES = ("usr/local/libexec/rootedops-github",
              "etc/systemd/system/rootedops-github-broker.service",
              "etc/systemd/system/nginx.service.d/rootedops-boot-readiness.conf",
              "usr/local/bin/rootedops-github", "usr/local/bin/rootedops-workspace",
              "etc/rootedops/github-broker/config.json", "etc/rootedops/github-broker/approval.pub.pem")
LAUNCH_SETTINGS = "etc/agentworks/launch.json"
LAUNCH_OVERRIDE = "docker-compose.omnigent-launch.yml"
ROLLOUT_CONFIG = ".config/rootedops/omnigent-rollout.json"
# Native sign-ins a deployment must leave in place. Only their presence, size and time are recorded.
LOGINS = (".claude/.credentials.json", ".codex/auth.json", ".local/share/opencode/auth.json",
          ".gemini/oauth_creds.json", ".omnigent/config.yaml")
ADMIN_GROUPS = {"docker", "sudo", "wheel", "lxd", "disk"}


class CoordinationError(Exception):
    pass


def now():
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".new")
    temporary.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.chmod(0o600)
    os.replace(temporary, path)


def read_json(path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def backup_database(source, destination):
    """A consistent copy of a live SQLite database, checked by opening the copy."""
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with contextlib.closing(sqlite3.connect(f"file:{source}?mode=ro", uri=True)) as live, \
            contextlib.closing(sqlite3.connect(str(destination))) as copy:
        live.backup(copy)
    destination.chmod(0o600)
    with contextlib.closing(sqlite3.connect(f"file:{destination}?mode=ro", uri=True)) as copy:
        if copy.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise CoordinationError(f"the backup of {source} is not intact")
    return {"path": str(destination), "sha256": hashlib.sha256(destination.read_bytes()).hexdigest()}


def rollout_receipt(output):
    try:
        receipt = json.loads(output)
        return {"id": receipt["id"], "outcome": receipt["outcome"]}
    except (ValueError, KeyError, TypeError):
        raise CoordinationError("the Omnigent rollout printed no receipt") from None


def check_scopes(output):
    """Fail when the App installation cannot serve a scope the broker has been told to grant."""
    try:
        health = json.loads(output)
        gaps, unreachable = health["permission_gaps"], health["unreachable_repositories"]
    except (ValueError, KeyError, TypeError):
        raise CoordinationError("broker health does not report permission gaps; is the new broker running?") from None
    problems = [f"{g['repository']} ({g.get('assignment') or 'repository policy'}) needs {', '.join(g['missing'])}"
                + (f" [{g['remedy']}]" if g.get("remedy") else "") for g in gaps] + [f"{name} is not reachable by the installation" for name in unreachable]
    if problems:
        raise CoordinationError("the GitHub App installation does not cover what is authorized: "
                                + "; ".join(problems) + ". Accept the permission or repository on the installation, "
                                "or withdraw the capability")


class Coordinator:
    def __init__(self, *, approved_sha=None, config=None, source=None, install_root=Path("/"),
                 runner=subprocess.run, accounts=pwd.getpwnam, fault=None, allow_active=False, sleep=time.sleep,
                 post=launching.post_form):
        self.sha, self.root = approved_sha, Path(install_root)
        self.config_path = Path(config) if config else self.root / CONFIG
        self.source_override = Path(source) if source else None
        self.run, self.accounts, self.sleep, self.post = runner, accounts, sleep, post
        self.fault, self.allow_active = fault, allow_active
        self.state = self.root / STATE
        self.journal_path = self.state / "journal.json"
        self.config = None

    # ------------------------------------------------------------ plumbing

    def load_config(self):
        config = read_json(self.config_path)
        if not isinstance(config, dict):
            raise CoordinationError(f"write {self.config_path} first; see the deployment guide")
        if not isinstance(config.get("operator"), str) or not isinstance(config.get("workers"), list) \
                or not config["workers"]:
            raise CoordinationError("the deployment configuration must name an operator and workers")
        if config["operator"] in config["workers"]:
            raise CoordinationError("the operator account cannot also be a worker")
        for name in [config["operator"], *config["workers"]]:
            try:
                entry = self.accounts(name)
            except KeyError:
                raise CoordinationError(f"no such account: {name}") from None
            if entry.pw_uid == 0:
                raise CoordinationError("neither the operator nor a worker may be root")
        self.config = config
        return config

    def as_user(self, name, argv, **kw):
        entry = self.accounts(name)
        environment = [f"HOME={entry.pw_dir}", f"USER={name}", f"LOGNAME={name}",
                       "PATH=/usr/local/bin:/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE=1",
                       f"XDG_RUNTIME_DIR=/run/user/{entry.pw_uid}",
                       f"DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/{entry.pw_uid}/bus"]
        return self.run(["runuser", "-u", name, "--", "env", "-i", *environment, *argv],
                        capture_output=True, text=kw.pop("text", True), check=False, cwd="/", **kw)

    def must(self, done, what):
        if done.returncode != 0:
            detail = done.stderr or done.stdout or ""
            if isinstance(detail, bytes):
                detail = detail.decode(errors="replace")
            raise CoordinationError(f"{what} failed: {detail.strip()[-600:]}")
        return done

    def system(self, *argv):
        return self.run(list(argv), capture_output=True, text=True, check=False)

    def script(self, user, release_dir, name, *args, **kw):
        argv = [sys.executable, "-B", str(release_dir / "scripts" / name), *args]
        return self.as_user(user, argv, **kw)

    def operator_db(self):
        return Path(self.accounts(self.config["operator"]).pw_dir) / DB_RELATIVE

    def checkpoint(self, journal, phase, **facts):
        journal.update(facts)
        journal.setdefault("phases", [])
        if phase not in journal["phases"]:
            journal["phases"].append(phase)
        write_json(self.journal_path, journal)
        if self.fault == f"kill:{phase}":  # an interruption nothing can catch or tidy up after
            os.kill(os.getpid(), signal.SIGKILL)
        if self.fault == phase:
            raise CoordinationError(f"injected interruption after {phase}")

    @contextlib.contextmanager
    def lock(self):
        self.state.mkdir(parents=True, exist_ok=True)
        self.state.chmod(0o755)  # release directories under it are read by the operator and workers
        with open(self.state / "deploy.lock", "w") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise CoordinationError("another deployment is running") from None
            yield

    # ------------------------------------------------------------ source

    def source(self):
        return self.source_override or Path(self.config.get("source", ""))

    def materialize(self):
        """Export the approved, clean commit into ``releases/<sha>`` owned by this process."""
        source = self.source()
        target = self.state / "releases" / self.sha
        if target.is_dir():
            return target
        owner = self.config["operator"]
        git = ["git", "-c", f"safe.directory={source}", "-C", str(source)]
        head = self.must(self.as_user(owner, [*git, "rev-parse", "HEAD"]), "reading the checkout").stdout.strip()
        dirty = self.must(self.as_user(owner, [*git, "status", "--porcelain", "--untracked-files=all"]),
                          "reading the checkout").stdout.strip()
        if head != self.sha or dirty:
            raise CoordinationError(f"{source} is {head}{' with local changes' if dirty else ''}, "
                                    f"not a clean {self.sha}")
        archive = self.must(self.as_user(owner, [*git, "archive", "--format=tar", self.sha], text=False),
                            "exporting the commit").stdout
        partial = target.with_name(target.name + ".partial")
        shutil.rmtree(partial, ignore_errors=True)
        partial.mkdir(parents=True)
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            tar.extractall(partial, filter="data")
        (partial / "REVISION").write_text(self.sha + "\n", encoding="utf-8")
        for path in [partial, *partial.rglob("*")]:
            if not path.is_symlink():
                path.chmod(0o755 if path.is_dir() or path.stat().st_mode & 0o100 else 0o644)
        target.parent.chmod(0o755)
        bad = release.problems(partial)
        if bad:
            raise CoordinationError("; ".join(bad))
        os.rename(partial, target)
        return target

    # ------------------------------------------------------------ preflight

    def preflight(self, release_dir):
        problems = []
        for command in ("runuser", "systemctl", "git", "bash"):
            if not shutil.which(command):
                problems.append(f"{command} is not installed")
        if sys.version_info < (3, 12):
            problems.append("Python 3.12 or newer is required")
        free = shutil.disk_usage(self.state).free
        needed = int(self.config.get("min_free_mb", 1024)) * 1024 * 1024
        if free < needed:
            problems.append(f"{free // 1048576} MiB free under {self.state}; {needed // 1048576} required")
        if not (self.root / "etc/rootedops/github-broker/config.json").is_file():
            problems.append("the credential broker has no config.json; see the GitHub App guide")
        else:
            problems += self.unactivated_admission()
        compatibility = json.loads((release_dir / release.COMPATIBILITY).read_text(encoding="utf-8"))
        db = self.operator_db()
        if db.exists():
            done = self.must(self.script(self.config["operator"], release_dir, "agentworks_deploy.py",
                                         "store-version", "--db", str(db)), "reading the orchestration store")
            found = json.loads(done.stdout)["version"]
            if found is not None and found > compatibility["schemas"]["orchestration"]:
                problems.append(f"the orchestration store has schema {found}, newer than this release")
        if (self.root / LAUNCH_SETTINGS).exists():
            problems += self.launch_problems(release_dir)
        if problems:
            raise CoordinationError("; ".join(problems))
        return {"omnigent": compatibility["omnigent"]["version"], "free_mb": free // 1048576}

    def unactivated_admission(self):
        """A restart applies what is on disk, so deploying must not be what turns admission on (#216)."""
        config = read_json(self.root / "etc/rootedops/github-broker/config.json")
        if not isinstance(config, dict) or config.get("admission") is None:
            return []
        try:
            running = json.loads(self.system("/usr/local/bin/rootedops-github", "health").stdout).get("admission")
        except (OSError, ValueError, AttributeError):
            running = None
        if running == "enforced":
            return []
        return ['the broker configuration has "admission" but the running broker does not enforce it: remove the key '
                "before deploying and enable it after acceptance (see Deploying 0.1.6)"]

    def launch_override_listed(self):
        """Whether the operator's rollout configuration adds the launch page to the server."""
        owner = self.config["operator"]
        path = Path(self.accounts(owner).pw_dir) / ROLLOUT_CONFIG
        done = self.as_user(owner, ["cat", str(path)])
        try:
            listed = json.loads(done.stdout).get("compose_override_files", []) if done.returncode == 0 else []
            return any(Path(name).name == LAUNCH_OVERRIDE for name in listed)
        except (ValueError, AttributeError, TypeError):
            return False

    def launch_problems(self, release_dir):
        """Refuse launch settings that would fail halfway, while nothing has changed yet."""
        steps = self.role(release_dir, None, "root", "status")["steps"]
        found = [s["detail"] for s in steps if s["step"] == "launch_config" and s["state"] == "blocked"]
        if self.config.get("control_plane", True) and not self.launch_override_listed():
            found.append(f"add docker/{LAUNCH_OVERRIDE} to compose_override_files in the operator's "
                         f"{ROLLOUT_CONFIG}, or remove /{LAUNCH_SETTINGS}")
        if not found:  # the token request with an invalid code, before anything is held or replaced
            checked = launching.probe(read_json(self.root / LAUNCH_SETTINGS), self.post)
            if not checked["ok"]:
                found.append("a real approval would fail at the token endpoint: " + checked["detail"])
        return found

    # ------------------------------------------------------------ hold and drain

    def orchestrate(self, release_dir, *args):
        return self.script(self.config["operator"], release_dir, "ai_worker_orchestration.py",
                           "--db", str(self.operator_db()), *args)

    def hold_and_drain(self, release_dir, journal):
        if not self.operator_db().exists():  # a first deployment: an empty store, so that work can be held
            self.must(self.script(self.config["operator"], release_dir, "agentworks_deploy.py", "migrate-store",
                                  "--db", str(self.operator_db())), "creating the orchestration store")
        state = json.loads(self.must(self.orchestrate(release_dir, "drain-status"), "drain-status").stdout)
        if state["hold"] is None:
            self.must(self.orchestrate(release_dir, "hold", "--reason", f"AgentWorks deployment {self.sha[:12]}"),
                      "holding new work")
            journal["held_by_deploy"] = True
            write_json(self.journal_path, journal)
        if state["active"] and not self.allow_active:
            ids = ", ".join(a["attempt_id"] for a in state["active"])
            raise CoordinationError(f"work is still active ({ids}); new work is held. Run again when it has "
                                    "finished, or with --allow-active if interrupting it is acceptable")
        if state["unpreserved"]:
            raise CoordinationError("active work without a verified checkpoint: " + ", ".join(state["unpreserved"]))

    def hold_launches(self, operator, *, timeout=30):
        """A restarted service is reported active before its socket exists, so wait for it to answer."""
        argv = ["/usr/local/bin/rootedops-github", "hold-launches", "--reason", f"AgentWorks deployment {self.sha[:12]}"]
        deadline = time.monotonic() + timeout
        done = self.as_user(operator, argv)
        while done.returncode != 0 and time.monotonic() < deadline:
            self.sleep(1)
            done = self.as_user(operator, argv)
        self.must(done, "holding new launches")

    # ------------------------------------------------------------ backup and restore

    def fingerprints(self, release_dir):
        found = {}
        for worker in self.config["workers"]:
            done = self.must(self.script(worker, release_dir, "agentworks_deploy.py", "logins"),
                             f"inspecting {worker}'s sign-ins")
            found[worker] = json.loads(done.stdout)
        return found

    def backup(self, release_dir, journal):
        directory = self.state / "backups" / f"{now().replace(':', '')}-{self.sha[:12]}"
        directory.parent.mkdir(parents=True, exist_ok=True)
        directory.parent.chmod(0o700)  # mkdir's mode applies only to the last directory it creates
        directory.mkdir(mode=0o700)
        record = {"directory": str(directory), "files": {}, "workers": {}}
        for relative in ROOT_FILES:
            path = self.root / relative
            record["files"][relative] = os.path.lexists(path)
            if path.is_dir() and not path.is_symlink():
                shutil.copytree(path, directory / "root" / relative, symlinks=True)
            elif os.path.lexists(path):
                (directory / "root" / relative).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, directory / "root" / relative, follow_symlinks=False)
        record["broker_active"] = self.system("systemctl", "is-active", UNIT).returncode == 0
        databases = self.root / BROKER_STATE / "broker.sqlite3"
        if databases.exists():
            record["broker_db"] = backup_database(databases, directory / "broker.sqlite3")
        db = self.operator_db()
        if db.exists():
            # Copied by its owner: root opening a WAL database can leave sidecar files the owner cannot write.
            entry = self.accounts(self.config["operator"])
            private = Path(entry.pw_dir) / ".local/state/rootedops/backups" / directory.name
            done = self.must(self.script(self.config["operator"], release_dir, "agentworks_deploy.py",
                                         "backup-db", "--db", str(db), "--out", str(private / db.name)),
                             "backing up the orchestration store")
            record["orchestration_db"] = json.loads(done.stdout)
        for worker in self.config["workers"]:
            done = self.must(self.script(worker, release_dir, "agentworks_deploy.py", "dropin"),
                             f"saving {worker}'s host settings")
            record["workers"][worker] = json.loads(done.stdout)["text"]
        record["logins"] = self.fingerprints(release_dir)
        if self.config.get("control_plane", True):
            record["omnigent_backup"] = self.backup_control_plane()
        write_json(directory / "manifest.json", record)
        return record

    def backup_control_plane(self):
        """Back up Omnigent without stopping it, and prove the database dump restores, before anything changes."""
        done = self.must(self.rollout("backup", "--online"), "backing up Omnigent")
        try:
            taken = json.loads(done.stdout)
            directory = taken["backup"]
        except (ValueError, KeyError, TypeError):
            raise CoordinationError("the Omnigent backup did not say where it is") from None
        self.must(self.rollout("restore-check", "--backup", directory),
                  f"restoring the Omnigent backup {directory} into a throwaway database")
        return taken

    def restore(self, release_dir, record):
        directory = Path(record["directory"])
        for relative, existed in record["files"].items():
            path, saved = self.root / relative, directory / "root" / relative
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
            elif os.path.lexists(path):
                path.unlink()
            if existed:
                path.parent.mkdir(parents=True, exist_ok=True)
                if saved.is_dir() and not saved.is_symlink():
                    shutil.copytree(saved, path, symlinks=True)
                else:
                    shutil.copy2(saved, path, follow_symlinks=False)
        self.must(self.system("systemctl", "daemon-reload"), "daemon-reload")
        if record["files"].get("etc/systemd/system/rootedops-github-broker.service"):
            action = "restart" if record["broker_active"] else "stop"
            self.must(self.system("systemctl", action, UNIT), f"{action} {UNIT}")
        else:
            self.system("systemctl", "disable", "--now", UNIT)  # it did not exist before; nothing to keep
        for worker, text in record["workers"].items():
            self.must(self.script(worker, release_dir, "agentworks_deploy.py", "dropin", "--restore",
                                  input=json.dumps({"text": text})), f"restoring {worker}'s host settings")

    # ------------------------------------------------------------ readiness and acceptance

    def readiness(self, timeout):
        waiting = list(self.config.get("readiness_urls", []))
        deadline = time.monotonic() + timeout
        failures = {}
        while waiting:
            for url in list(waiting):
                try:
                    with urllib.request.urlopen(url, timeout=10):
                        waiting.remove(url)
                except urllib.error.HTTPError as exc:
                    if exc.code < 500:  # an authentication challenge means the service is up
                        waiting.remove(url)
                    failures[url] = f"HTTP {exc.code}"
                except OSError as exc:
                    failures[url] = str(exc)
            if waiting and time.monotonic() > deadline:
                raise CoordinationError("not ready: " + "; ".join(f"{u}: {failures[u]}" for u in waiting))
            if waiting:
                self.sleep(3)
        return list(self.config.get("readiness_urls", []))

    def launch_page(self, url):
        """The public page, fetched as AgentWorks itself. Only the page's own content passes."""
        request = urllib.request.Request(url, headers={"User-Agent": launching.user_agent(), "Accept": "text/html"})
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                if b"Start a worker" in response.read(65536):
                    return
            problem = ("it answered HTTP 200 with a different page. " + (
                "The override is listed, so check that the server restarted and can read "
                "docker/omnigent/enforcement (omnigent_rollout.sh verify)" if self.launch_override_listed()
                else f"Add docker/{LAUNCH_OVERRIDE} to the rollout's compose_override_files"))
        except urllib.error.HTTPError as exc:
            problem = f"HTTP {exc.code}"
            if exc.code in (401, 403):
                problem += ": a proxy or firewall in front of Omnigent refused the probe"
        except OSError as exc:
            reason = getattr(exc, "reason", exc)
            problem = ("TLS verification failed" if isinstance(reason, ssl.SSLError) else
                       "it did not answer in time" if isinstance(reason, TimeoutError) else
                       "the connection failed")
        raise CoordinationError(f"the launch page is not served at {url}: {problem}")

    def rollout(self, *args):
        script = str(self.source() / "scripts/omnigent_rollout.sh")
        return self.as_user(self.config["operator"], ["bash", script, *args])

    def acceptance(self, release_dir, before_logins):
        checks = {}
        self.must(self.system("systemctl", "is-active", UNIT), "the credential broker is not active")
        checks["broker_active"] = True
        client = "/usr/local/bin/rootedops-github"
        self.must(self.as_user(self.config["operator"], [client, "list"]), "the operator cannot reach the broker")
        checks["operator_reaches_broker"] = True
        for worker in self.config["workers"]:
            if self.as_user(worker, [client, "list"]).returncode == 0:
                raise CoordinationError(f"{worker} can run an operator command on the broker")
            groups = set(self.must(self.as_user(worker, ["id", "-nG"]), "id").stdout.split())
            if groups & ADMIN_GROUPS:
                raise CoordinationError(f"{worker} is in {', '.join(sorted(groups & ADMIN_GROUPS))}")
            for private in (self.root / BROKER_STATE, self.operator_db(), self.state / "backups"):
                if self.as_user(worker, ["test", "-r", str(private)]).returncode == 0:
                    raise CoordinationError(f"{worker} can read {private}")
            checks[f"{worker}_confined"] = True
        if self.config.get("broker_health", True):
            done = self.must(self.as_user(self.config["operator"], [client, "health"]), "broker health")
            checks["github_app_health"] = True
            check_scopes(done.stdout)
            checks["github_app_permissions_cover_scopes"] = True
        after = self.fingerprints(release_dir)
        for worker, files in (before_logins or {}).items():
            gone = sorted(set(files) - set(after[worker]))
            if gone:
                raise CoordinationError(f"{worker} lost a native sign-in file: {', '.join(gone)}")
        checks["native_logins_present"] = True
        launch = read_json(self.root / LAUNCH_SETTINGS)
        if launch:  # through the installed broker, which makes the real exchange
            done = self.must(self.as_user(self.config["operator"], [client, "check-approval"]),
                             "testing the token endpoint")
            try:
                result = json.loads(done.stdout)
                passed, detail = result["ok"], result["detail"]
            except (ValueError, KeyError, TypeError):
                raise CoordinationError("the broker did not report the token endpoint test") from None
            if not passed:
                raise CoordinationError(f"the token endpoint test fails: {detail}")
            checks["token_endpoint_refuses_invalid_code"] = True
        if launch and self.config.get("control_plane", True):
            self.launch_page(str(launch.get("redirect_uri", "")))
            checks["launch_page_served"] = True
        return checks

    # ------------------------------------------------------------ deploy

    def role(self, release_dir, user, role, command="apply"):
        args = [command, "--approved-sha", self.sha, "--role", role]
        if self.config.get("server") and role == "worker":
            args += ["--server", self.config["server"]]
        if role == "operator":
            args += ["--db", str(self.operator_db())]
        if user is None:
            argv = [sys.executable, "-B", str(release_dir / "scripts/agentworks_deploy.py"), *args]
            if self.root != Path("/"):
                argv += ["--install-root", str(self.root)]
            done = self.system(*argv)
        else:
            done = self.script(user, release_dir, "agentworks_deploy.py", *args)
        try:
            out = json.loads(done.stdout)
        except ValueError:
            out = None
        if done.returncode not in (0, 3) or not out:
            raise CoordinationError(f"{role} step {command} failed for {user or 'root'}: "
                                    f"{(out or {}).get('error') or (done.stderr or done.stdout).strip()[-600:]}")
        return out

    def pending(self, release_dir):
        """Every step that still differs from the approved release, judged from the system."""
        found = []
        for user, role in [(None, "root")] + [(w, "worker") for w in self.config["workers"]]:
            for step in self.role(release_dir, user, role, "status")["steps"]:
                if step["run_as"] == role and step["state"] not in ("done", "not_applicable"):
                    found.append(f"{user or role}:{step['step']}")
        if self.config.get("control_plane", True):
            if self.rollout("verify").returncode != 0:
                found.append("operator:control_plane")
        if not self.operator_db().exists():
            found.append("operator:orchestration_store")
        return found

    def preflight_only(self):
        """Everything ``deploy`` checks before changing anything. Only the release export is written."""
        if not self.sha:
            raise CoordinationError("name the approved commit with --approved-sha")
        self.load_config()
        with self.lock():
            journal = read_json(self.journal_path) or {}
            unfinished = journal.get("sha") if journal.get("status") in ("running", "failed") else None
            if unfinished and unfinished != self.sha:
                raise CoordinationError(f"the deployment of {unfinished} did not finish: run it again, "
                                        "or roll it back, before deploying something else")
            release_dir = self.materialize()
            facts = self.preflight(release_dir)
            work = None
            if self.operator_db().exists():
                work = json.loads(self.must(self.orchestrate(release_dir, "drain-status"), "drain-status").stdout)
            return {"ok": True, "revision": self.sha, "version": release.version(release_dir), **facts,
                    "would_change": self.pending(release_dir), "unfinished_deployment": unfinished,
                    "active_work": [a["attempt_id"] for a in work["active"]] if work else [],
                    "hold": work["hold"] if work else None}

    def deploy(self, *, readiness_timeout=180):
        if not self.sha:
            raise CoordinationError("name the approved commit with --approved-sha")
        self.load_config()
        with self.lock():
            journal = read_json(self.journal_path) or {}
            unfinished = journal.get("status") in ("running", "failed")
            if unfinished and journal.get("sha") != self.sha:
                raise CoordinationError(f"the deployment of {journal['sha']} did not finish: run it again, "
                                        "or roll it back, before deploying something else")
            release_dir = self.materialize()
            self.preflight(release_dir)
            pending = self.pending(release_dir)
            if not pending and journal.get("status") == "complete" and journal.get("sha") == self.sha:
                checks = self.acceptance(release_dir, None)
                return {"ok": True, "revision": self.sha, "changed": [], "checks": checks,
                        "restart_when_idle": self.restart_advice(release_dir, set())}
            if not unfinished:
                previous = journal.get("sha") if journal.get("status") == "complete" else journal.get("previous")
                journal = {"sha": self.sha, "previous": previous, "started_at": now(), "status": "running",
                           "phases": [], "held_by_deploy": False, "backup": None}
            journal.update(status="running", error=None)
            write_json(self.journal_path, journal)
            try:
                return self.perform(release_dir, journal, pending, readiness_timeout)
            except (CoordinationError, OSError, sqlite3.Error, release.ReleaseError, ValueError) as exc:
                journal.update(status="failed", error=str(exc))
                write_json(self.journal_path, journal)
                raise CoordinationError(
                    f"{exc}\nNew work stays held. Fix the cause and run the same command again, or run "
                    "'agentworks_deploy.py rollback'.") from exc

    def perform(self, release_dir, journal, pending, readiness_timeout):
        operator = self.config["operator"]
        self.hold_and_drain(release_dir, journal)
        self.checkpoint(journal, "held")
        if journal["backup"] is None:  # never re-saved from a half-installed system
            record = self.backup(release_dir, journal)
            self.checkpoint(journal, "backed_up", backup=record["directory"])
        record = read_json(Path(journal["backup"]) / "manifest.json")

        if self.config.get("control_plane", True):
            if self.rollout("verify").returncode != 0:
                self.checkpoint(journal, "control_plane_started", control_plane_applied=True)
                self.rollout("recover")  # an interrupted apply must be undone first; harmless otherwise
                done = self.must(self.rollout("apply", "--approved-sha", self.sha), "the Omnigent rollout")
                applied = rollout_receipt(done.stdout)
                if applied["outcome"] == "applied":  # "no_change" leaves nothing to undo
                    self.checkpoint(journal, "control_plane_applied", control_plane_receipt=applied["id"])
                else:
                    journal["control_plane_applied"] = False
        self.checkpoint(journal, "control_plane")

        self.role(release_dir, None, "root")
        # The broker replaced here may have been too old to take the hold, so tell the new one.
        self.hold_launches(operator)
        self.checkpoint(journal, "broker")

        self.must(self.script(operator, release_dir, "agentworks_deploy.py", "migrate-store",
                              "--db", str(self.operator_db())), "preparing the orchestration store")
        self.checkpoint(journal, "store")

        replaced = set()
        for worker in self.config["workers"]:
            out = self.role(release_dir, worker, "worker")
            if "worker_host" in out.get("applied", []):
                replaced.add(worker)
            self.checkpoint(journal, f"worker:{worker}")

        ready = self.readiness(readiness_timeout)
        self.checkpoint(journal, "ready")
        checks = self.acceptance(release_dir, record["logins"])
        self.checkpoint(journal, "accepted")

        if journal["held_by_deploy"]:
            self.must(self.orchestrate(release_dir, "resume-work"), "resuming work")
        journal.update(status="complete", completed_at=now(), held_by_deploy=False)
        write_json(self.journal_path, journal)
        self.point_current(self.sha)
        return {"ok": True, "revision": self.sha, "changed": pending, "checks": checks, "ready": ready,
                "backup": journal["backup"],
                "restart_when_idle": self.restart_advice(release_dir, replaced)}

    def restart_advice(self, release_dir, replaced):
        """Workers whose running host service is not the installed launcher.

        A host loads the launcher once, so replacing the files alone changes nothing for new sessions.
        """
        advice = []
        for worker in self.config["workers"]:
            args = ["host-launcher"]
            if self.root != Path("/"):
                args += ["--install-root", str(self.root)]
            done = self.script(worker, release_dir, "agentworks_deploy.py", *args)
            try:
                current = json.loads(done.stdout)["current"] is True
            except (ValueError, KeyError, TypeError):
                current = False
            if worker in replaced or not current:
                advice.append(f"{worker}: systemctl --user restart omnigent-host")
        return advice

    def point_current(self, sha):
        """``current`` names the deployed release's scripts, readable by the operator and workers."""
        current = self.state / "current"
        if not sha or not (self.state / "releases" / sha).is_dir():
            current.unlink(missing_ok=True)
            return
        temporary = self.state / "current.new"
        temporary.unlink(missing_ok=True)
        temporary.symlink_to(self.state / "releases" / sha)
        os.replace(temporary, current)

    def rollback(self):
        """Return the files this command manages to what they were before the last deployment."""
        self.load_config()
        with self.lock():
            journal = read_json(self.journal_path) or {}
            if not journal.get("backup"):
                if journal.get("status") in ("running", "failed"):  # nothing was changed yet
                    release_dir = self.state / "releases" / journal["sha"]
                    if journal.get("held_by_deploy"):
                        self.must(self.orchestrate(release_dir, "resume-work"), "resuming work")
                    write_json(self.journal_path, dict(journal, status="rolled_back", held_by_deploy=False))
                    return {"ok": True, "restored": []}
                raise CoordinationError("there is no saved state to roll back to")
            self.sha = journal["sha"]
            release_dir = self.state / "releases" / self.sha
            record = read_json(Path(journal["backup"]) / "manifest.json")
            if journal.get("status") == "complete":
                self.hold_and_drain(release_dir, journal)
            notes = []
            if journal.get("control_plane_applied"):
                receipt = journal.get("control_plane_receipt")
                # Without a receipt the apply did not finish, and recover returns to what was recorded before it.
                done = self.rollout("rollback", "--receipt", receipt) if receipt else self.rollout("recover")
                if done.returncode != 0:
                    notes.append("the Omnigent configuration was not rolled back; run omnigent_rollout.sh "
                                 f"rollback --receipt {receipt or 'ID'}: "
                                 + (done.stderr or done.stdout).strip()[-300:])
            self.restore(release_dir, record)
            saved = read_json(Path(journal["backup"]) / "root/etc/rootedops/github-broker/config.json") or {}
            if journal.get("control_plane_applied") and "launch" not in saved and self.launch_override_listed():
                notes.append(f"the server still has the launch page: remove docker/{LAUNCH_OVERRIDE} from "
                             "compose_override_files, then apply the previous revision with omnigent_rollout.sh")
            self.point_current(journal.get("previous"))
            journal.update(status="rolled_back", rolled_back_at=now())
            write_json(self.journal_path, journal)
            if journal.get("held_by_deploy"):
                self.must(self.orchestrate(release_dir, "resume-work"), "resuming work")
                journal["held_by_deploy"] = False
                write_json(self.journal_path, journal)
            ok = not notes
            if journal.get("previous"):
                # Said even when the server was not recreated: it reads mounted files from the checkout as they are.
                notes.append("the server reads the launch page and policy code from the deployment checkout: "
                             f"run (umask 022 && git checkout --detach {journal['previous']}) there")
                if journal.get("control_plane_applied"):
                    notes.append("then apply that revision with omnigent_rollout.sh to restore its Compose "
                                 "definitions")
            return {"ok": ok, "restored": [f for f, existed in record["files"].items()],
                    "workers": sorted(record["workers"]), "notes": notes,
                    "data": "databases were kept as they are now; the copies taken before are in the backup",
                    "backup": journal["backup"]}
