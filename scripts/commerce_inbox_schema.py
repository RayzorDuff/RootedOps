#!/usr/bin/env python3
"""Apply the checked-in inbox schema while preserving the existing status role."""
import argparse
import os
from pathlib import Path
import sys
import stat
import tempfile

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict

from commerce_order_worker_env import InvalidDSN, MissingSetting, dotenv_dsn, project

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'integrations/commerce'))
from private_config import read_private_json  # noqa: E402


def read_inbox_dsn(path):
    fd = os.open(path, os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd) as stream:
        mode = os.fstat(stream.fileno()).st_mode
        if not stat.S_ISREG(mode) or mode & 0o077:
            raise ValueError('Use a private role projection')
        values = [line.partition('=')[2].strip() for line in stream
                  if line.startswith('COMMERCE_LIVE_INBOX_DSN=')]
    if len(values) != 1 or not values[0]:
        raise ValueError('Use exactly one inbox DSN')
    return dotenv_dsn(values[0])


def migrate(expected, owner, reader=None, *, check_only=False):
    for dsn in (owner, reader):
        if not dsn:
            continue
        try:
            settings = conninfo_to_dict(dsn)
        except Exception:
            raise InvalidDSN('Malformed inbox DSN') from None
        if settings.get('dbname') != expected:
            raise ValueError('The inbox DSN differs from the receiver database')
    reader_role = None
    if reader:
        with psycopg.connect(reader) as db:
            db.execute('SET TRANSACTION READ ONLY')
            database, reader_role, read_state, table_writer = db.execute("""
                SELECT current_database(), current_user,
                       has_column_privilege('public.commerce_delivery', 'state', 'SELECT'),
                       has_table_privilege('public.commerce_delivery', 'INSERT, UPDATE, DELETE, TRUNCATE')
            """).fetchone()
            if database != expected or reader_role != 'commerce_status_reader' or not read_state or table_writer:
                raise ValueError('Use the existing restricted inbox status identity')
    with psycopg.connect(owner, autocommit=True,
                         options='-c lock_timeout=2000ms -c statement_timeout=15000ms') as db:
        database, role = db.execute('SELECT current_database(), current_user').fetchone()
        if database != expected or role == reader_role:
            raise ValueError('Use the dedicated inbox schema owner')
        if check_only:
            if not db.execute("""SELECT has_schema_privilege('public','CREATE') AND
                NOT EXISTS (SELECT FROM pg_class WHERE oid = to_regclass('public.commerce_delivery')
                            AND NOT pg_has_role(relowner, 'USAGE'))""").fetchone()[0]:
                raise ValueError('Inbox schema owner mismatch')
            return
        db.execute((ROOT / 'integrations/commerce/inbox.sql').read_text())
        if reader_role:
            db.execute(sql.SQL("""
                GRANT SELECT (financial_attempts, financial_next_attempt_at)
                ON public.commerce_delivery TO {role};
                GRANT SELECT (payload, raw_body)
                ON public.commerce_inbox TO {role};
                GRANT SELECT ON public.commerce_operator_decisions TO {role};
                GRANT EXECUTE ON FUNCTION public.commerce_operator_record_decision(jsonb) TO {role};
                GRANT EXECUTE ON FUNCTION public.commerce_operator_requeue_delivery(text, text, text, text, text) TO {role};
            """).format(role=sql.Identifier(reader_role)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dotenv', type=Path, required=True)
    parser.add_argument('--receiver-config', type=Path, required=True)
    parser.add_argument('--operator-env', type=Path)
    parser.add_argument('--check-only', action='store_true')
    parser.add_argument('--database')
    args = parser.parse_args()
    stage = 'private configuration'
    try:
        config = read_private_json(args.receiver_config)
        inbox, inventory = config['inbox_database'], config['mp_database']
        if not inbox or inbox == inventory or (args.database and inbox != args.database):
            raise ValueError('Use a dedicated order inbox database')
        stage = 'receiver projection'
        with tempfile.TemporaryDirectory() as tmp:
            projection = Path(tmp) / 'receiver.env'
            project(args.dotenv, projection, 'receiver')
            stage = 'operator projection'
            reader = read_inbox_dsn(args.operator_env) if args.operator_env else None
            stage = 'database identity, owner or restricted reader validation'
            migrate(inbox, read_inbox_dsn(projection), reader, check_only=args.check_only)
    except InvalidDSN:
        parser.exit(1, 'Inbox schema: malformed DSN or dotenv quoting.\n')
    except (KeyError, MissingSetting, FileNotFoundError):
        parser.exit(1, f'Inbox schema: missing configuration during {stage}.\n')
    except psycopg.Error as exc:
        parser.exit(1, f'Inbox schema: database connection or SQL failed ({exc.sqlstate or "connection"}).\n')
    except (OSError, ValueError, TypeError):
        parser.exit(1, f'Inbox schema preparation failed during {stage}.\n')
    print('Inbox preflight passed.' if args.check_only else 'Inbox schema prepared.')


if __name__ == '__main__':
    main()
