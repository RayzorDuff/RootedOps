#!/usr/bin/env python3
"""Verify a completed worker delivery and optionally import its exact Git head.

Run on the authorized recipient's account, after an operator-controlled copy.
No network, checkout, push, issue update, credential transfer or task transition.
Checksums detect corruption, not authenticity; independently approve the source,
repository, base and head. Review all commits and notes for sensitive data before
publication. Do not transfer interrupted-work recovery archives with this tool.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess


def git(repo, *args):
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"):
        env.pop(key, None)
    return subprocess.run(["git", "-c", "core.hooksPath=/dev/null", *args], cwd=repo, env=env, check=True,
                          capture_output=True, text=True).stdout.strip()


def verify(root):
    root = Path(root)
    if root.is_symlink() or not root.is_dir():
        raise ValueError("delivery must be a real directory")
    manifest = root / "SHA256SUMS"
    if manifest.is_symlink() or not manifest.is_file():
        raise ValueError("missing regular checksum manifest")
    files = {}
    for line in manifest.read_text().splitlines():
        match = re.fullmatch(r"([0-9a-f]{64}) [ *]([A-Za-z0-9][A-Za-z0-9._-]*)", line)
        if not match:
            raise ValueError("invalid checksum entry")
        digest, name = match.groups()
        if name in files or name == "SHA256SUMS":
            raise ValueError("duplicate or recursive checksum entry")
        path = root / name
        if path.is_symlink() or not path.is_file():
            raise ValueError("nonregular delivery file")
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                raise ValueError("checksum mismatch: " + name)
        files[name] = digest
    if not files or set(p.name for p in root.iterdir()) != set(files) | {"SHA256SUMS"}:
        raise ValueError("unlisted or missing delivery files")
    return files


def receive(root, repo, bundle, branch, base, head, apply=False):
    files = verify(root)
    if bundle not in files or not bundle.endswith(".bundle"):
        raise ValueError("bundle not in verified manifest")
    for sha in (base, head):
        if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", sha):
            raise ValueError("full commit hashes required")
    ref = "refs/heads/" + branch
    git(repo, "check-ref-format", ref)
    path = str((Path(root) / bundle).resolve())
    git(repo, "bundle", "verify", path)
    if git(repo, "bundle", "list-heads", path).splitlines() != [head + " " + ref]:
        raise ValueError("unexpected bundle refs or head")
    git(repo, "cat-file", "-e", base + "^{commit}")
    result = {"status": "verified_package", "base": base, "head": head,
              "branch": branch, "files": files}
    if apply:
        # Import objects into a dedicated review ref, never overwrite a branch.
        review = "refs/rootedops/publication/" + head
        git(repo, "fetch", "--no-tags", "--no-write-fetch-head", path, ref + ":" + review)
        if git(repo, "rev-parse", review) != head:
            raise ValueError("imported head mismatch")
        git(repo, "merge-base", "--is-ancestor", base, head)
        git(repo, "diff", "--check", base, head)
        result.update(status="imported_for_review", review_ref=review)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("delivery", type=Path)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--bundle", required=True)
    parser.add_argument("--branch", required=True)
    parser.add_argument("--base", required=True)
    parser.add_argument("--head", required=True)
    parser.add_argument("--import-for-review", action="store_true")
    args = parser.parse_args()
    try:
        result = receive(args.delivery, args.repo, args.bundle, args.branch,
                         args.base, args.head, args.import_for_review)
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        parser.exit(2, "Delivery refused: " + str(exc) + "\n")
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
