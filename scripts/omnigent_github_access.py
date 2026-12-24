#!/usr/bin/env python3
"""Prepare or verify one approved native worker's GitHub SSH deploy key.

No GitHub API calls are made by prepare; the operator registers the public key.
This is an interim SSH transport utility, not GitHub CLI authentication.
"""

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import os
from pathlib import Path
import pwd
import re
import stat
import subprocess
import sys
import tempfile


WORKERS = ("ai-edanks", "ai-dank", "ai-rooted")
TIMEOUT = 90


class AccessError(RuntimeError):
    pass


def repository_name(value):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}", value):
        raise AccessError("Specify an explicit GitHub OWNER/REPOSITORY, not a URL")
    if value.lower().endswith(".git") or value.split("/")[1] in (".", ".."):
        raise AccessError("Specify the repository name without the .git suffix")
    return value


class Access:
    def __init__(self, repository, account, home, *, normal_ssh=True):
        self.repository = repository_name(repository)
        self.account = account
        self.home = Path(home)
        self.uid = os.getuid()
        self.normal_ssh = normal_ssh  # production checks normal SSH config as well as explicit candidate
        owner, repo = repository.lower().split("/")
        # Both owner and repository participate, and the digest disambiguates
        # separator/case normalization collisions. Never reuse a key across repos.
        self.digest = hashlib.sha256(repository.lower().encode()).hexdigest()[:12]
        stem = re.sub(r"[^a-z0-9-]", "-", f"{owner}-{repo}")[:70] + "-" + self.digest
        self.alias = "github-" + stem
        self.ssh = self.home / ".ssh"
        self.key = self.ssh / ("id_ed25519_" + stem)
        self.pub = Path(str(self.key) + ".pub")
        self.config = self.ssh / "config"
        self.title = f"omnigent-{account}-{owner}-{repo}"
        self.target = f"git@{self.alias}:{repository}.git"
        self.urls = (f"git@github.com:{repository}.git", f"https://github.com/{repository}.git",
                     f"ssh://git@github.com/{repository}.git")
        self.setting = f"url.{self.target}.insteadOf"
        self.settings_url = f"https://github.com/{repository}/settings/keys"
        # Avoid the operator's Git environment or checkout leaking into an
        # account-scoped operation. Leave unrelated persistent config intact.
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")
                    and k not in ("XDG_CONFIG_HOME", "SSH_AUTH_SOCK", "SSH_AGENT_PID", "GH_TOKEN", "GITHUB_TOKEN")}
        self.env.update(HOME=str(self.home), GIT_TERMINAL_PROMPT="0", LC_ALL="C")
        self.ssh_command = "ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -o IdentitiesOnly=yes -o IdentityAgent=none -o ForwardAgent=no"

    def run(self, *args, allowed=(0,), network=False, cwd=None):
        env = dict(self.env)
        if network:
            env["GIT_SSH_COMMAND"] = self.ssh_command
        try:
            p = subprocess.run(args, cwd=cwd or self.home, env=env, text=True,
                               capture_output=True, stdin=subprocess.DEVNULL, timeout=TIMEOUT)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise AccessError(f"{args[0]} unavailable or timed out") from exc
        if p.returncode not in allowed:
            # Git/SSH config and remote errors can contain credential-bearing
            # strings. Do not echo subprocess stdout, stderr or command args.
            raise AccessError(f"{args[0]} operation failed (exit {p.returncode}); review locally")
        return p

    def inspect_path(self, path, *, directory=False, optional=False):
        try:
            info = path.lstat()
        except FileNotFoundError:
            if optional:
                return None
            raise AccessError(f"Required path missing: {path.name}")
        kind = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)
        if not kind or info.st_uid != self.uid or (not directory and info.st_nlink != 1):
            raise AccessError(f"Unsafe or non-owned path: {path.name}; review manually")
        return info

    def check_home(self):
        self.inspect_path(self.home, directory=True)
        if self.home.resolve() != self.home:
            raise AccessError("Worker home must be an absolute, non-symlink path")

    @contextmanager
    def locked(self):
        self.check_home()
        self.ssh.mkdir(mode=0o700, exist_ok=True)
        self.inspect_path(self.ssh, directory=True)
        self.ssh.chmod(0o700)
        path = self.ssh / ".omnigent-github-access.lock"
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != self.uid or info.st_nlink != 1:
                raise AccessError("Unsafe provisioning lock")
            os.fchmod(fd, 0o600)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield
        except BlockingIOError as exc:
            raise AccessError("Another preparation is in progress; retry later") from exc
        finally:
            os.close(fd)

    def block(self):
        # The path is known to belong to this worker. OpenSSH accepts a quoted
        # absolute IdentityFile; use the literal path rather than $HOME.
        key = str(self.key).replace("\\", "\\\\").replace('"', '\\"')
        if "\n" in key or "\r" in key or "%" in key:
            raise AccessError("Unsupported worker home path")
        return (f"# Omnigent repository {self.repository.lower()}\n"
                f"Host {self.alias}\n    HostName github.com\n    User git\n"
                f'    IdentityFile "{key}"\n'
                "    IdentitiesOnly yes\n    IdentityAgent none\n    ForwardAgent no\n"
                "    StrictHostKeyChecking yes\n    BatchMode yes\n"
                "    ProxyCommand none\n    ProxyJump none\n    CanonicalizeHostname no\n")

    def read_config(self):
        info = self.inspect_path(self.config, optional=True)
        if info is None:
            return None
        return self.config.read_bytes()

    def candidate_config(self, old):
        block = self.block().encode()
        existing = old or b""
        try:
            decoded = existing.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise AccessError("Existing SSH config is not UTF-8; review manually") from exc
        host_lines = re.findall(r"(?im)^\s*Host\s+([^\n#]+)", decoded)
        occurrences = sum(self.alias.lower() in line.lower().split() for line in host_lines)
        if occurrences:
            # A later prepare for another repository prepends its own block,
            # so this exact block can also legitimately be farther down.
            if occurrences != 1 or existing.count(block) != 1 or not re.search(
                    rb"(?m)^" + re.escape(block), existing):
                raise AccessError("Existing SSH alias conflicts; review manually")
            return existing
        return block + b"\n" + existing

    def write_config(self, data):
        if data is None:
            self.inspect_path(self.config)
            self.config.unlink()
            return
        with tempfile.NamedTemporaryFile(dir=self.ssh, prefix=".omnigent-config-", delete=False) as tmp:
            path = Path(tmp.name)
            try:
                os.fchmod(tmp.fileno(), 0o600)
                tmp.write(data)
                tmp.flush()
                os.fsync(tmp.fileno())
                self.inspect_path(self.config, optional=True)
                os.replace(path, self.config)
            finally:
                path.unlink(missing_ok=True)

    def check_ssh(self, config=None):
        args = ["ssh", "-G"]
        if config is not None:
            args += ["-F", str(config)]
        out = self.run(*args, self.alias).stdout
        fields = {}
        for line in out.splitlines():
            name, sep, value = line.partition(" ")
            if sep:
                fields.setdefault(name.lower(), []).append(value.strip())
        expected = {"hostname": ("github.com",), "user": ("git",),
                    "identitiesonly": ("yes",), "identityagent": ("none",),
                    "forwardagent": ("no",), "stricthostkeychecking": ("yes", "true"),
                    "batchmode": ("yes",)}
        for field, values in expected.items():
            if len(fields.get(field, [])) != 1 or fields[field][0].lower() not in values:
                raise AccessError(f"Conflicting effective SSH option: {field}")
        identities = [Path(x) for x in fields.get("identityfile", [])]
        if identities != [self.key]:
            raise AccessError("Conflicting effective SSH identities; review wildcard Host/Include rules")
        for field in ("proxycommand", "proxyjump", "certificatefile"):
            if any(x.lower() != "none" for x in fields.get(field, [])):
                raise AccessError(f"Conflicting effective SSH option: {field}")

    def check_candidate(self, data):
        with tempfile.NamedTemporaryFile(dir=self.ssh, prefix=".omnigent-preview-") as preview:
            preview.write(data)
            preview.flush()
            self.check_ssh(Path(preview.name))

    def git_mappings(self):
        p = self.run("git", "config", "--includes", "--null", "--get-regexp",
                     r"^url\..*\.(insteadof|pushinsteadof)$", allowed=(0, 1))
        mappings = []
        for record in p.stdout.split("\0"):
            if not record:
                continue
            key, sep, value = record.partition("\n")
            if not sep:
                raise AccessError("Cannot parse Git URL rewrite configuration")
            target, _, kind = key[4:].rpartition(".")
            if not value.strip():
                raise AccessError("Empty Git URL rewrite prefix detected; review existing insteadOf/pushInsteadOf entries before provisioning")
            mappings.append((target, kind.lower(), value))
        return mappings

    def check_mappings(self):
        mappings = self.git_mappings()
        for target, kind, value in mappings:
            if kind == "insteadof" and value in self.urls and target != self.target:
                raise AccessError("An existing exact Git repository URL rewrite points elsewhere; preserve it and review manually")
            if kind == "pushinsteadof" and any(url.startswith(value) for url in (*self.urls, self.target)):
                raise AccessError("Existing pushInsteadOf may redirect this repository; review manually")
        return mappings

    def global_values(self):
        p = self.run("git", "config", "--global", "--get-all", self.setting, allowed=(0, 1))
        return p.stdout.splitlines()

    def verify_routes(self):
        self.check_mappings()
        for url in self.urls:
            actual = self.run("git", "ls-remote", "--get-url", url).stdout.strip()
            if actual != self.target:
                raise AccessError("Effective Git URL rewrite does not match this repository's SSH alias")
        # An existing rewrite can also match a noncanonical URL starting with
        # the same prefix; the documented contract is only these .git URLs.

    def public_key(self):
        key_info = self.inspect_path(self.key, optional=True)
        pub_info = self.inspect_path(self.pub, optional=True)
        if key_info is None and pub_info is None:
            return None
        if key_info is None or pub_info is None:
            raise AccessError("Incomplete key pair; review manually (never overwrite an existing key)")
        if key_info.st_mode & 0o077:
            raise AccessError("Existing private key has unsafe permissions; review manually")
        try:
            public = self.pub.read_text(encoding="utf-8").strip()
        except UnicodeDecodeError as exc:
            raise AccessError("Invalid public key file") from exc
        derived = self.run("ssh-keygen", "-y", "-P", "", "-f", str(self.key)).stdout.strip()
        parts = public.split()
        if (len(parts) < 2 or parts[0] != "ssh-ed25519" or parts[:2] != derived.split()[:2]
                or "\n" in public or "\r" in public):
            raise AccessError("Public key does not match the existing private Ed25519 key")
        # Print only the verified public key payload with a deterministic title,
        # never arbitrary comments read from an existing file.
        return " ".join(parts[:2]) + " " + self.title

    def ensure_key(self):
        public = self.public_key()
        if public is not None:
            return public
        # Generate under a temporary, worker-owned directory and install with
        # non-overwriting hard links; neither target is ever replaced.
        with tempfile.TemporaryDirectory(dir=self.ssh, prefix=".omnigent-key-") as tmp:
            path = Path(tmp) / "key"
            self.run("ssh-keygen", "-q", "-t", "ed25519", "-f", str(path), "-N", "", "-C", self.title)
            public_path = Path(str(path) + ".pub")
            path.chmod(0o600)
            public_path.chmod(0o600)
            os.link(path, self.key)
            try:
                os.link(public_path, self.pub)
            except OSError:
                self.key.unlink()
                raise
        return self.public_key()

    def prepare(self):
        self.check_home()
        self.check_mappings()  # before any local change
        with self.locked():
            self.check_mappings()
            old = self.read_config()
            new = self.candidate_config(old)
            self.check_candidate(new)
            public = self.ensure_key()
            changed = new != old
            added = []
            try:
                if changed:
                    if self.read_config() != old:
                        raise AccessError("SSH config changed concurrently; retry after review")
                    self.write_config(new)
                else:
                    self.config.chmod(0o600)
                self.check_ssh(None if self.normal_ssh else self.config)
                existing = self.global_values()
                for url in self.urls:
                    if url not in existing:
                        self.run("git", "config", "--global", "--add", self.setting, url)
                        added.append(url)
                self.verify_routes()
            except (OSError, AccessError):
                # Retain a generated key pair for retry. Undo only this run's
                # exact additions and candidate config, never an existing mapping.
                for url in added:
                    self.run("git", "config", "--global", "--fixed-value", "--unset-all", self.setting, url, allowed=(0, 5))
                if changed and self.read_config() == new:
                    self.write_config(old)
                raise
            return public

    def verify(self, push_dry_run=False):
        self.check_home()
        self.inspect_path(self.ssh, directory=True)
        if not self.public_key():
            raise AccessError("No prepared key pair")
        self.inspect_path(self.config)
        self.check_ssh(None if self.normal_ssh else self.config)
        self.verify_routes()
        for url in self.urls:
            self.run("git", "ls-remote", "--exit-code", url, "HEAD", network=True)
        print(f"{self.account} {self.repository}: READ_VERIFIED (three canonical .git URLs)")
        if push_dry_run:
            with tempfile.TemporaryDirectory(prefix="omnigent-github-access-") as tmp:
                self.run("git", "clone", "--quiet", "--depth", "1", self.urls[0], tmp, network=True)
                self.run("git", "-C", tmp, "push", "--dry-run", "origin",
                         f"HEAD:refs/heads/access-check/{self.account}-{self.digest}", network=True)
            print("PUSH_DRY_RUN_VERIFIED (no branch created; not proof of protected-branch approval)")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "verify", "inventory"))
    parser.add_argument("repository", help="approved GitHub OWNER/REPOSITORY")
    parser.add_argument("--apply", action="store_true", help="authorize local SSH/key/Git configuration")
    parser.add_argument("--write", action="store_true", help="request write access in printed instructions only")
    parser.add_argument("--push-dry-run", action="store_true", help="verify a dry-run push, never create a branch")
    args = parser.parse_args()
    if os.getuid() == 0:
        parser.error("Run as the intended unprivileged ai-* account, never root")
    user = pwd.getpwuid(os.getuid())
    if user.pw_name not in WORKERS:
        parser.error("Run as one of the approved ai-* worker accounts")
    if args.action == "prepare" and not args.apply:
        parser.error("prepare requires --apply after explicit repository approval")
    if (args.apply or args.write) and args.action != "prepare":
        parser.error("--apply and --write are preparation-only options")
    if args.push_dry_run and args.action != "verify":
        parser.error("--push-dry-run is a verification-only option")
    os.umask(0o077)
    try:
        access = Access(args.repository, user.pw_name, Path(user.pw_dir))
        if args.action == "prepare":
            public = access.prepare()
            print(f"Title: {access.title}\nDeploy keys: {access.settings_url}\n"
                  f"Allow write access: {'checked' if args.write else 'unchecked'}\n"
                  f"Key: {public}\n")
        elif args.action == "inventory":
            access.check_home()
            if access.inspect_path(access.ssh, directory=True, optional=True) is None:
                present = False
            else:
                present = access.public_key() is not None
            print(f"{user.pw_name} {access.repository}: local_key_present={str(present).lower()}; remote_access=unknown")
        else:
            access.verify(args.push_dry_run)
    except (AccessError, OSError) as exc:
        # Do not emit raw OS exceptions that can involve private paths.
        print(f"ERROR: {exc if isinstance(exc, AccessError) else 'local filesystem operation failed; review locally'}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
