#!/usr/bin/env python3
"""Operator-managed, repository-specific SSH access; run as the worker, not root."""
import argparse
import os
from pathlib import Path
import re
import subprocess
import tempfile


def run(*args, **kwargs):
    return subprocess.run(args, check=True, text=True, **kwargs)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=["prepare", "verify", "inventory"])
    p.add_argument("repository", help="Explicitly approved owner/repository")
    p.add_argument("--apply", action="store_true", help="Authorize local preparation")
    p.add_argument("--push-dry-run", action="store_true")
    p.add_argument("--legacy-rootedops", action="store_true",
                   help="Verify existing default SSH identity without changing it")
    a = p.parse_args()
    if os.getuid() == 0:
        p.error("Run as the intended worker account, not root")
    if not re.fullmatch(r"[A-Za-z0-9_-]+/[A-Za-z0-9_-]+", a.repository):
        p.error("Invalid repository")
    if a.legacy_rootedops and (a.action == "prepare" or
                              a.repository.split("/")[1] != "RootedOps"):
        p.error("Legacy mode is read-only and restricted to RootedOps")
    os.umask(0o077)
    owner, repo = a.repository.split("/")
    slug = repo.lower()
    ssh = Path.home() / ".ssh"
    key = ssh / ("id_ed25519_" + slug)
    alias = "github-" + slug
    target = f"git@{alias}:{a.repository}.git"
    urls = [f"git@github.com:{a.repository}.git",
            f"https://github.com/{a.repository}.git",
            f"ssh://git@github.com/{a.repository}.git"]
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0",
               GIT_SSH_COMMAND="ssh -o BatchMode=yes -o StrictHostKeyChecking=yes")
    if a.action == "prepare":
        if not a.apply:
            p.error("Preparation requires --apply and explicit repository approval")
        ssh.mkdir(mode=0o700, exist_ok=True)
        ssh.chmod(0o700)
        pub = key.with_suffix(".pub")
        if key.exists() != pub.exists():
            p.error("Incomplete key pair; review manually")
        config = ssh / "config"
        old = config.read_text() if config.exists() else ""
        block = (f"Host {alias}\n    HostName github.com\n    User git\n"
                 f"    IdentityFile ~/.ssh/{key.name}\n    IdentitiesOnly yes\n"
                 "    IdentityAgent none\n    ForwardAgent no\n"
                 "    StrictHostKeyChecking yes\n    BatchMode yes\n")
        matches = re.findall(r"(?im)^Host[ \t]+([^\n]+)", old)
        if any(alias.lower() in line.lower().split() for line in matches):
            if block.strip() not in old:
                p.error("Existing alias differs; review manually")
        else:
            # Prepend so earlier wildcard defaults cannot override these options.
            config.write_text(block + "\n" + old)
            config.chmod(0o600)
        if not key.exists():
            run("ssh-keygen", "-t", "ed25519", "-f", str(key), "-N", "",
                "-C", f"omnigent-{os.getuid()}-{slug}")
        key.chmod(0o600)
        # Check effective identity before installing URL rewrites.
        effective = run("ssh", "-G", alias, capture_output=True).stdout
        identities = [line.split(" ", 1)[1] for line in effective.splitlines()
                      if line.startswith("identityfile ")]
        if [str(Path(x).expanduser()) for x in identities] != [str(key)]:
            p.error("Conflicting effective SSH identities; review configuration")
        setting = f"url.{target}.insteadOf"
        for url in urls:
            current = subprocess.run(["git", "config", "--global", "--get-all", setting],
                                     text=True, capture_output=True)
            if url not in current.stdout.splitlines():
                run("git", "config", "--global", "--add", setting, url)
        print("Register this PUBLIC key in the approved repository deploy-key settings:")
        print(pub.read_text().strip())
        print("No GitHub permissions were changed by this script.")
    elif a.action == "inventory":
        print(f"{a.repository}: local_key_present={key.is_file()}; remote_access=unknown")
        return
    else:
        for url in urls:
            if not a.legacy_rootedops:
                resolved = run("git", "ls-remote", "--get-url", url,
                               capture_output=True).stdout.strip()
                if resolved != target:
                    p.error("Unexpected URL rewrite; review Git configuration")
            run("git", "ls-remote", "--exit-code", url, "refs/heads/main",
                env=env, stdout=subprocess.DEVNULL)
        print("READ_VERIFIED")
        if a.push_dry_run:
            with tempfile.TemporaryDirectory() as tmp:
                run("git", "clone", "--quiet", "--depth", "1", urls[0], tmp, env=env)
                run("git", "-C", tmp, "push", "--dry-run", "origin",
                    f"HEAD:refs/heads/access-check/{os.getuid()}", env=env)
            print("PUSH_DRY_RUN_VERIFIED (not proof of branch protection approval)")


if __name__ == "__main__":
    main()
