#!/usr/bin/env python3
"""Resolve the dedicated accounting grantee from the canonical private dotenv."""
import argparse
from pathlib import Path
import re
import tempfile

from commerce_order_worker_env import InvalidDSN, MissingSetting, dotenv_dsn, project


def resolve_postage_role(dotenv, database, *, check_login=False):
    from psycopg.conninfo import conninfo_to_dict

    try:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "postage.env"
            project(dotenv, path, "postage")
            dsn = next(dotenv_dsn(line.partition("=")[2]) for line in path.read_text().splitlines()
                       if line.startswith("MP_POSTAGE_DSN="))
    except (MissingSetting, FileNotFoundError, StopIteration):
        raise ValueError("Missing postage configuration") from None
    except InvalidDSN:
        raise ValueError("Malformed MP_POSTAGE_DSN quoting") from None
    except Exception:
        raise ValueError("Postage projection failed (check private file and duplicate settings)") from None
    try:
        settings = conninfo_to_dict(dsn)
    except Exception:
        raise ValueError("Malformed MP_POSTAGE_DSN") from None
    role = settings.get("user", "")
    if not database or settings.get("dbname") != database:
        raise ValueError("Postage database identity differs from deployment target")
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", role) or role in ("postgres", "public"):
        raise ValueError("Explicit dedicated postage login role required")
    if role != "mp_shipping_accounting":
        raise ValueError("Postage role mismatch: expected mp_shipping_accounting")
    if check_login:
        import psycopg
        try:
            with psycopg.connect(dsn, connect_timeout=5) as db:
                db.execute("SET TRANSACTION READ ONLY")
                identity = db.execute("SELECT current_database(), current_user").fetchone()
        except Exception:
            raise ValueError("Postage database connection or authentication failed") from None
        if identity != (database, role):
            raise ValueError("Postage database or role mismatch")
    return role


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dotenv", type=Path, required=True)
    parser.add_argument("--database", required=True)
    args = parser.parse_args()
    try:
        print(resolve_postage_role(args.dotenv, args.database, check_login=True))
    except ValueError as exc:
        parser.exit(1, f"Postage preflight: {exc}\n")
    except Exception:
        # Conninfo parser errors may include credentials; never print raw exceptions.
        parser.exit(1, "Cannot resolve dedicated postage role from private configuration; check MP_POSTAGE_DSN and postage projection.\n")


if __name__ == "__main__":
    main()
