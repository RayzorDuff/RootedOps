#!/usr/bin/env python3
"""Create, check or rotate the dedicated MushroomProcess login of the stock publisher.

``check``      reports the stored credential and the login's effective permissions. Changes nothing.
``provision``  creates or reconciles the login and stores COMMERCE_STOCK_MP_DSN in the private .env. A stored
               credential that works is kept, so it can be repeated and used after a restore.
``rotate``     replaces the password after confirmation.

The login is restricted, not read-only: it allocates publication revisions and records confirmations through one
database function (MushroomProcess 104). The password goes to PostgreSQL as a SCRAM verifier on standard input.
It never appears in output, arguments or server logs. Run with the commerce virtual environment as root.
"""
import argparse
import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'integrations/commerce'), str(ROOT / 'scripts')]
import commerce_credentials as credentials  # noqa: E402
from commerce_order_worker_env import dotenv_dsn  # noqa: E402
import isolated_target  # noqa: E402
from stock_identity import ROLE, problems  # noqa: E402

NAME = 'COMMERCE_STOCK_MP_DSN'
MARKER = Path('/run/rootedops/commerce-stock-authorized')
PSQL = 'exec psql -X -q -v ON_ERROR_STOP=1 -At -U "${2:-${POSTGRES_USER:-postgres}}" -d "$1"'
SERVER = ("SELECT json_build_object('database', current_database(), 'system_identifier', "
          "(SELECT system_identifier::text FROM pg_control_system()), "
          "'interface', to_regprocedure('public.mp_stock_publisher(jsonb)') IS NOT NULL, "
          f"'role', EXISTS (SELECT FROM pg_roles WHERE rolname = '{ROLE}'))")


class Refused(ValueError):
    """A named reason that is safe to print."""


def scram_verifier(password, *, salt=None, rounds=4096):
    salt = salt or os.urandom(16)
    salted = hashlib.pbkdf2_hmac('sha256', password.encode(), salt, rounds)
    stored = hashlib.sha256(hmac.digest(salted, b'Client Key', 'sha256')).digest()
    server = hmac.digest(salted, b'Server Key', 'sha256')
    text = [base64.b64encode(part).decode() for part in (salt, stored, server)]
    return f'SCRAM-SHA-256${rounds}:{text[0]}${text[1]}:{text[2]}'


def psql(args, sql, *, run=subprocess.run):
    """Owner SQL on standard input. PostgreSQL's message names objects only, so it can be passed on."""
    result = run([*args.docker, 'exec', '-i', args.container, 'sh', '-c', PSQL, '_', args.mp_database, args.owner or ''],
                 input=sql, text=True, capture_output=True)
    if result.returncode:
        lines = [line for line in result.stderr.splitlines() if 'ERROR:' in line or 'FATAL:' in line]
        raise Refused((lines or ['MushroomProcess PostgreSQL is not reachable through its container'])[0].strip()[:300])
    return result.stdout.strip()


def expanded(path):
    """The reviewed SQL with its relative includes inlined; the container does not see the checkout."""
    def include(match):
        return (path.parent / match[1]).read_text()
    return re.sub(r'^\\ir (\S+)$', include, path.read_text(), flags=re.M)


def stored(args):
    """(dotenv text, file info, stored DSN or None, reference DSN or None)."""
    text, info = credentials.read(args.dotenv)
    found = credentials.settings(text)
    def dsn(name):
        return dotenv_dsn(found[name]) if credentials.usable(found.get(name)) else None
    return text, info, dsn(NAME), dsn('COMMERCE_LIVE_MP_DSN')


def endpoint(args, reference):
    """Where host services reach MushroomProcess: explicit options, or the order worker's existing endpoint."""
    from psycopg.conninfo import conninfo_to_dict
    known = conninfo_to_dict(reference) if reference else {}
    host = args.host or known.get('host')
    if not host or known.get('service') or known.get('hostaddr'):
        raise Refused('Pass --host: the address at which host services reach MushroomProcess PostgreSQL')
    result = dict(host=host, port=str(args.port or known.get('port') or 5432), dbname=args.mp_database)
    if known.get('host') == host:
        result.update({k: known[k] for k in ('sslmode', 'sslrootcert') if known.get(k)})
    return result


def login_state(args, dsn, server, *, connect=None):
    """Try the stored credential: which login it is, whether it reaches this server, and what it can do."""
    if not dsn:
        return dict(stored=False, works=False, login=None, problems=['no stored credential'])
    from psycopg.conninfo import conninfo_to_dict
    import psycopg
    info = conninfo_to_dict(dsn)
    report = dict(stored=True, works=False, login=info.get('user'), problems=[])
    if info.get('dbname') != args.mp_database:
        report['problems'].append('it names another database')
        return report
    try:
        with (connect or psycopg.connect)(dsn, connect_timeout=10) as db:
            isolated_target.verify_database(args.destination, info, db)
            if isolated_target.database_identity(db)['system_identifier'] != server['system_identifier']:
                report['problems'].append('it reaches a different PostgreSQL server')
                return report
            report['problems'] = problems(db)
            report['works'] = info.get('user') == ROLE
    except isolated_target.IsolatedTargetError as exc:
        report['problems'].append(str(exc))
    except psycopg.Error as exc:
        report['problems'].append('it cannot connect (' + type(exc).__name__ + ')')
    return report


def inspect(args, *, run=subprocess.run, connect=None):
    server = json.loads(psql(args, SERVER, run=run))
    dest = args.destination
    if dest.isolated and server['system_identifier'] != dest.database_system_identifier:
        raise Refused('The container is not the declared isolated PostgreSQL server')
    text, info, current, reference = stored(args)
    state = login_state(args, current, server, connect=connect)
    return server, text, info, reference, state


def summary(args, server, state, **extra):
    return dict(login=ROLE, database=server['database'], destination=args.destination.name,
                interface_installed=server['interface'], login_exists=server['role'],
                credential=dict(setting=NAME, stored=state['stored'], login=state['login'], works=state['works']),
                problems=state['problems'], ready=server['interface'] and state['works'] and not state['problems'], **extra)


def provision(args, *, rotate=False, run=subprocess.run, connect=None):
    from psycopg.conninfo import make_conninfo
    server, text, info, reference, state = inspect(args, run=run, connect=connect)
    if not server['interface']:
        raise Refused('MushroomProcess migration 104 is not installed; apply the pending migrations first')
    new_password = rotate or not state['works']
    if new_password and args.marker.exists():
        raise Refused('The stock publisher is authorized with the current credential. Stop its timer and remove the '
                      'authorization first (deploy_commerce_release_b.py rollback --component stock)')
    target = endpoint(args, reference) if new_password else None
    psql(args, expanded(args.mp_repo / 'schema/pgsql/operations/104_stock_publisher_provision.sql'), run=run)
    changed = []
    if new_password:
        password = secrets.token_urlsafe(48)
        dsn = make_conninfo(**target, user=ROLE, password=password)
        psql(args, f"ALTER ROLE {ROLE} PASSWORD '{scram_verifier(password)}';", run=run)
        # Stored only after it was proven. An interruption before this line leaves the old .env, and the next
        # run sees that its credential does not work and sets another one.
        fresh = login_state(args, dsn, server, connect=connect)
        if not fresh['works'] or fresh['problems']:
            raise Refused('The new login did not pass its check, so the .env was not changed: ' + '; '.join(fresh['problems']))
        credentials.write(args.dotenv, info, credentials.assign(text, NAME, '"' + dsn + '"'))
        changed.append(NAME)
    server, _, _, _, after = inspect(args, run=run, connect=connect)
    report = summary(args, server, after, changed=changed, credential_kept=not new_password)
    if changed:
        if state['stored'] and state['login'] != ROLE:
            report['replaced_login'] = state['login']
        report['next_step'] = 'Install the stock component again and activate it, so its projection has the new credential'
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('command', choices=('check', 'provision', 'rotate'))
    parser.add_argument('--dotenv', type=Path, required=True)
    parser.add_argument('--mp-repo', type=Path, default=Path('/home/dankmushrooms/mushroomprocess'))
    parser.add_argument('--container', default='mushroomprocess-bridge-postgres')
    parser.add_argument('--owner', help='Migration owner (default: POSTGRES_USER of the container)')
    parser.add_argument('--isolated-target', help='Id of a declared isolated acceptance target on this host')
    parser.add_argument('--host', help='PostgreSQL address for host services (default: from COMMERCE_LIVE_MP_DSN)')
    parser.add_argument('--port', type=int)
    parser.add_argument('--confirm', help='rotate: repeat the login name ' + ROLE)
    args = parser.parse_args()
    args.docker, args.marker = ['docker'], MARKER
    args.destination = isolated_target.resolve({'isolated_target': args.isolated_target} if args.isolated_target else {})
    args.mp_database = args.destination.mp_database
    if args.command == 'rotate' and args.confirm != ROLE:
        parser.error(f'rotate needs --confirm {ROLE}')
    if args.command == 'check':
        server, _, _, _, state = inspect(args)
        report = summary(args, server, state)
    else:
        report = provision(args, rotate=args.command == 'rotate')
    print(json.dumps(report, indent=2))
    sys.exit(0 if report['ready'] else 1)


if __name__ == '__main__':
    try:
        main()
    except (Refused, isolated_target.IsolatedTargetError) as exc:
        sys.exit(f'Refused: {exc}')
