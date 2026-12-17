#!/usr/bin/env python3
"""Resolve the dedicated accounting grantee from the canonical private dotenv."""
import argparse
from pathlib import Path
import re
import tempfile

from commerce_order_worker_env import project


def resolve_postage_role(dotenv, database):
    from psycopg.conninfo import conninfo_to_dict

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "postage.env"
        project(dotenv, path, "postage")
        dsn = next(line.partition("=")[2] for line in path.read_text().splitlines()
                   if line.startswith("MP_POSTAGE_DSN="))
        settings = conninfo_to_dict(dsn)
    role = settings.get("user", "")
    if not database or settings.get("dbname") != database:
        raise ValueError("Postage database identity differs from deployment target")
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", role) or role in ("postgres", "public"):
        raise ValueError("Explicit dedicated postage login role required")
    return role


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dotenv", type=Path, required=True)
    parser.add_argument("--database", required=True)
    args = parser.parse_args()
    try:
        print(resolve_postage_role(args.dotenv, args.database))
    except Exception:
        # Conninfo parser errors may include credentials; never print raw exceptions.
        parser.exit(1, "Cannot resolve dedicated postage role from private configuration; check MP_POSTAGE_DSN and postage projection.\n")


if __name__ == "__main__":
    main()
