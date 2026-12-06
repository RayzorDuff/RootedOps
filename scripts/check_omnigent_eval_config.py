#!/usr/bin/env python3
"""Fail-closed validation of the private Omnigent evaluation configuration."""
import argparse
import os
from pathlib import Path
import re
import stat
import sys


def read_env(path: Path) -> dict[str, str]:
    if path.is_symlink() or not path.exists():
        raise ValueError("evaluation .env is missing or a symlink")
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid():
        raise ValueError("evaluation .env must be a regular file owned by the current user")
    if stat.S_IMODE(info.st_mode) != 0o600:
        raise ValueError("evaluation .env must have mode 0600")
    values = {}
    for line in path.read_text().splitlines():
        match = re.fullmatch(r"([A-Z0-9_]+)=(.*)", line)
        if not match:
            continue
        key, value = match.groups()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        values[key] = value
    return values


def validate(values: dict[str, str]) -> None:
    required = (
        "POSTGRES_PASSWORD", "OMNIGENT_OIDC_COOKIE_SECRET", "OMNIGENT_DOMAIN",
        "OMNIGENT_OIDC_ISSUER", "OMNIGENT_OIDC_CLIENT_ID",
        "OMNIGENT_OIDC_CLIENT_SECRET", "OMNIGENT_OIDC_ALLOWED_DOMAINS",
    )
    missing = [key for key in required if not values.get(key) or values[key] == "__GENERATE__"]
    if missing:
        raise ValueError("missing required settings: " + ", ".join(missing))
    if values.get("OMNIGENT_AUTH_ENABLED") != "1" or values.get("OMNIGENT_AUTH_PROVIDER") != "oidc":
        raise ValueError("shared evaluation requires Omnigent OIDC authentication")
    if not re.fullmatch(r"[A-Za-z0-9.-]+", values["OMNIGENT_DOMAIN"]):
        raise ValueError("OMNIGENT_DOMAIN must be a hostname without scheme or path")
    if not values["OMNIGENT_OIDC_ISSUER"].startswith("https://"):
        raise ValueError("OIDC issuer must use HTTPS")
    if len(values["POSTGRES_PASSWORD"]) < 32 or len(values["OMNIGENT_OIDC_COOKIE_SECRET"]) < 32:
        raise ValueError("generated secrets are too short")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--env-file", type=Path, default=Path(__file__).resolve().parents[1] / "deploy/omnigent-eval/.env")
    args = parser.parse_args()
    try:
        validate(read_env(args.env_file))
    except (OSError, ValueError) as exc:
        print(f"Omnigent evaluation configuration rejected: {exc}", file=sys.stderr)
        return 2
    print("Omnigent evaluation configuration is private and complete.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
