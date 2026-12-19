#!/usr/bin/env python3
"""Fail-closed validation for the optional RootedOps Omnigent deployment."""
import argparse
import os
from pathlib import Path
import re
import stat
import sys
from urllib.parse import urlsplit

IMAGE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]*:[A-Za-z0-9._-]+@sha256:[0-9a-f]{64}$")


def read_env(path: Path) -> dict[str, str]:
    if path.is_symlink() or not path.exists():
        raise ValueError("private Omnigent .env is missing or a symlink")
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid():
        raise ValueError("Omnigent .env must be a regular file owned by the current user")
    if stat.S_IMODE(info.st_mode) != 0o600:
        raise ValueError("Omnigent .env must have mode 0600")
    values = {}
    for line in path.read_text().splitlines():
        match = re.fullmatch(r"([A-Z0-9_]+)=(.*)", line)
        if match:
            key, value = match.groups()
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                value = value[1:-1]
            values[key] = value
    return values


def validate(values: dict[str, str]) -> None:
    required = ("OMNIGENT_SERVER_IMAGE", "OMNIGENT_POSTGRES_IMAGE", "OMNIGENT_DB_PASSWORD",
                "OMNIGENT_DOMAIN", "OMNIGENT_PUBLIC_HOST", "OMNIGENT_OIDC_ISSUER",
                "OMNIGENT_OIDC_CLIENT_ID", "OMNIGENT_OIDC_CLIENT_SECRET",
                "OMNIGENT_OIDC_COOKIE_SECRET", "OMNIGENT_OIDC_ALLOWED_DOMAINS")
    missing = [k for k in required if not values.get(k)]
    if missing:
        raise ValueError("missing required settings: " + ", ".join(missing))
    for key in ("OMNIGENT_SERVER_IMAGE", "OMNIGENT_POSTGRES_IMAGE"):
        if not IMAGE.fullmatch(values[key]):
            raise ValueError(key + " must be a version tag followed by immutable @sha256 digest")
    for key in ("OMNIGENT_DB_PASSWORD", "OMNIGENT_OIDC_CLIENT_SECRET", "OMNIGENT_OIDC_COOKIE_SECRET"):
        if len(values[key]) < 32:
            raise ValueError(key + " must contain at least 32 characters")
    if values["OMNIGENT_DOMAIN"] != values["OMNIGENT_PUBLIC_HOST"] or not re.fullmatch(r"[A-Za-z0-9.-]+", values["OMNIGENT_DOMAIN"]):
        raise ValueError("Omnigent domain and public host must be the same hostname")
    if values.get("OMNIGENT_AUTH_ENABLED") not in (None, "", "1", "true", "TRUE"):
        raise ValueError("OMNIGENT_AUTH_ENABLED must remain enabled")
    if values.get("OMNIGENT_AUTH_PROVIDER") not in (None, "", "oidc"):
        raise ValueError("OMNIGENT_AUTH_PROVIDER must remain oidc")
    issuer = urlsplit(values["OMNIGENT_OIDC_ISSUER"])
    if issuer.scheme != "https" or not issuer.hostname or issuer.username or issuer.password or issuer.query or issuer.fragment or issuer.port not in (None, 443):
        raise ValueError("OIDC issuer must use HTTPS on the local origin port 443")
    origin = values.get("OMNIGENT_OIDC_ORIGIN_HOST") or "auth.danks.store"
    if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?", origin) or "." not in origin or origin.lower() != issuer.hostname:
        raise ValueError("OMNIGENT_OIDC_ORIGIN_HOST must match the OIDC issuer hostname")
    domains = [d.strip() for d in values["OMNIGENT_OIDC_ALLOWED_DOMAINS"].split(",") if d.strip()]
    if not domains or any("*" in d or not re.fullmatch(r"[A-Za-z0-9.-]+", d) or "." not in d for d in domains):
        raise ValueError("allowed login domains must be explicitly restricted to valid domain names")
    agent_dirs = [e.strip() for e in (values.get("OMNIGENT_BUILTIN_AGENT_DIRS") or "").split(":") if e.strip()]
    spec_dir = values.get("OMNIGENT_AGENT_SPEC_DIR") or ""
    if agent_dirs and not spec_dir:
        raise ValueError("OMNIGENT_BUILTIN_AGENT_DIRS requires a reviewed OMNIGENT_AGENT_SPEC_DIR")
    if spec_dir and (not spec_dir.startswith("/") or ".." in spec_dir.split("/")):
        raise ValueError("OMNIGENT_AGENT_SPEC_DIR must be an absolute path")
    for entry in agent_dirs:
        # Only rendered RootedOps pinned agents; never a packaged name such as polly.
        if not re.fullmatch(r"/etc/omnigent/agents/ro-[a-z0-9][a-z0-9-]{1,60}\.yaml", entry):
            raise ValueError("OMNIGENT_BUILTIN_AGENT_DIRS may list only /etc/omnigent/agents/ro-*.yaml specs")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--env-file", type=Path, default=Path(__file__).resolve().parents[1] / ".env")
    args = parser.parse_args()
    try:
        validate(read_env(args.env_file))
    except (OSError, ValueError) as exc:
        print("Omnigent configuration rejected: " + str(exc), file=sys.stderr)
        return 2
    print("Omnigent configuration is private, pinned and complete.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
