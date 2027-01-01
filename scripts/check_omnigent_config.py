#!/usr/bin/env python3
"""Fail-closed validation for the optional RootedOps Omnigent deployment."""
import argparse
import importlib.util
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
    # The pinned server decodes this as hex and refuses to start below 32 bytes (observed on test3 acceptance).
    if not re.fullmatch(r"(?:[0-9A-Fa-f]{2}){32,}", values["OMNIGENT_OIDC_COOKIE_SECRET"]):
        raise ValueError("OMNIGENT_OIDC_COOKIE_SECRET must be hexadecimal and at least 64 characters (32 bytes)")
    if values["OMNIGENT_DOMAIN"] != values["OMNIGENT_PUBLIC_HOST"] or not re.fullmatch(r"[A-Za-z0-9.-]+", values["OMNIGENT_DOMAIN"]):
        raise ValueError("Omnigent domain and public host must be the same hostname")
    if values.get("OMNIGENT_AUTH_ENABLED") not in (None, "", "1", "true", "TRUE"):
        raise ValueError("OMNIGENT_AUTH_ENABLED must remain enabled")
    if values.get("OMNIGENT_AUTH_PROVIDER") not in (None, "", "oidc"):
        raise ValueError("OMNIGENT_AUTH_PROVIDER must remain oidc")
    device_enabled = values.get("OMNIGENT_DEVICE_GRANT_ENABLED", "false").lower()
    if device_enabled not in ("true", "false"):
        raise ValueError("OMNIGENT_DEVICE_GRANT_ENABLED must be true or false")
    if device_enabled == "true":
        secret = values.get("OMNIGENT_DEVICE_CLIENT_SECRET", "")
        if len(secret) < 32:
            raise ValueError("Enabled device authorization requires a private client secret of at least 32 characters")
    issuer = urlsplit(values["OMNIGENT_OIDC_ISSUER"])
    if issuer.scheme != "https" or not issuer.hostname or issuer.username or issuer.password or issuer.query or issuer.fragment or issuer.port not in (None, 443):
        raise ValueError("OIDC issuer must use HTTPS on the local origin port 443")
    origin = values.get("OMNIGENT_OIDC_ORIGIN_HOST") or "auth.danks.store"
    if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?", origin) or "." not in origin or origin.lower() != issuer.hostname:
        raise ValueError("OMNIGENT_OIDC_ORIGIN_HOST must match the OIDC issuer hostname")
    domains = [d.strip() for d in values["OMNIGENT_OIDC_ALLOWED_DOMAINS"].split(",") if d.strip()]
    if not domains or any("*" in d or not re.fullmatch(r"[A-Za-z0-9.-]+", d) or "." not in d for d in domains):
        raise ValueError("allowed login domains must be explicitly restricted to valid domain names")
    for key in ("OMNIGENT_BUILTIN_AGENT_DIRS", "OMNIGENT_SEEDED_AGENTS"):
        # Compose reads these only from the active agent directory's server.env.
        if key in values:
            raise ValueError(key + " belongs in the active agent directory's server.env, not .env; remove it")
    spec_dir = values.get("OMNIGENT_AGENT_SPEC_DIR") or ""
    if spec_dir:
        if not spec_dir.startswith("/") or ".." in spec_dir.split("/"):
            raise ValueError("OMNIGENT_AGENT_SPEC_DIR must be an absolute path")
        validate_agent_dir(Path(spec_dir))


def validate_agent_dir(path: Path) -> None:
    """The directory the server mounts must be a verified active directory with a roster."""
    if not path.is_dir() or path.is_symlink():
        raise ValueError("OMNIGENT_AGENT_SPEC_DIR must be an existing directory written by ai_omnigent_agents.py")
    tool_path = Path(__file__).resolve().parent / "ai_omnigent_agents.py"
    spec = importlib.util.spec_from_file_location("ai_omnigent_agents_config_check", tool_path)
    agents = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(agents)
    problems = agents.verify_directory(path, role="active")
    if problems:
        raise ValueError("OMNIGENT_AGENT_SPEC_DIR is not a verified active agent directory: " + "; ".join(problems))
    entries = agents.parse_server_env((path / agents.SERVER_ENV).read_text())["OMNIGENT_BUILTIN_AGENT_DIRS"]
    for entry in [e for e in entries.split(":") if e]:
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
