#!/usr/bin/env python3
"""Detect and reconcile restored MushroomProcess catalog link origins on an isolated target.

`mp_catalog_channel_config` stores the storefront, WooCommerce admin and ERPNext origins that
**Inventory & Commerce Mapping** uses for operator links. A restored production database
carries the production origins, so those links would open production. Restore fences them to
a non-resolving origin (LINK_ORIGIN_FENCE); `reconcile` then points them at the hosts of a
root-owned isolated target declaration. Origins are links only; no worker reads them.

  commerce_link_origins.py check     --docker-container C --user U --database D
  commerce_link_origins.py reconcile --docker-container C --user U --database D --isolated-target ID
"""
import argparse
import json
from pathlib import Path
import subprocess
import sys
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'integrations' / 'commerce'))
from isolated_target import (PRODUCTION_HOST_SUFFIXES, TARGET_ROOT, IsolatedTargetError,  # noqa: E402
                             destination_from_declaration, read_declaration)

FENCED_HOST = 'restored-link-origin.invalid'
ORIGIN_COLUMNS = ('public_origin', 'admin_origin', 'erp_origin')
_PRODUCTION_PATTERN = '|'.join(s.replace('.', '\\.') for s in PRODUCTION_HOST_SUFFIXES)
_ORIGIN_REGEX = '^https://([^/]+\\.)?(' + _PRODUCTION_PATTERN + ')(/.*)?$'

# Applied by both restore paths right after the carrier fence, before any application starts.
LINK_ORIGIN_FENCE = f"""DO $$
BEGIN
  IF to_regclass('public.mp_catalog_channel_config') IS NOT NULL THEN
    UPDATE public.mp_catalog_channel_config
       SET public_origin='https://{FENCED_HOST}', admin_origin='https://{FENCED_HOST}/wp-admin',
           erp_origin='https://{FENCED_HOST}', updated_at=now()
     WHERE public_origin ~* '{_ORIGIN_REGEX}' OR admin_origin ~* '{_ORIGIN_REGEX}'
        OR erp_origin ~* '{_ORIGIN_REGEX}';
  END IF;
END $$;"""

QUERY = """SELECT coalesce(json_agg(json_build_object('provider',provider,'site_key',site_key,
  'public_origin',public_origin,'admin_origin',admin_origin,'erp_origin',erp_origin)
  ORDER BY provider,site_key),'[]'::json)
FROM public.mp_catalog_channel_config"""


def host(origin):
    return (urlsplit(origin).hostname or '').lower()


def production_host(name):
    return any(name == s or name.endswith('.' + s) for s in PRODUCTION_HOST_SUFFIXES)


def classify(row, target=None):
    """production (links open production), fenced (restore fence), isolated (declared target) or other."""
    hosts = {column: host(row[column]) for column in ORIGIN_COLUMNS}
    if any(production_host(h) for h in hosts.values()):
        return 'production'
    if all(h == FENCED_HOST for h in hosts.values()):
        return 'fenced'
    if target is not None and row == dict(row, **expected(target)):
        return 'isolated'
    return 'other'


def expected(destination):
    return {'public_origin': destination.woo_origin, 'admin_origin': destination.woo_origin + '/wp-admin',
            'erp_origin': destination.erp_origin}


def reconcile_sql(destination):
    values = expected(destination)
    for value in values.values():
        if production_host(host(value)) or not host(value).endswith('.test'):
            raise IsolatedTargetError('Link origins must be isolated .test hosts')
    literal = lambda value: "'" + value.replace("'", "''") + "'"  # validated https origins only
    return (f"UPDATE public.mp_catalog_channel_config SET public_origin={literal(values['public_origin'])}, "
            f"admin_origin={literal(values['admin_origin'])}, erp_origin={literal(values['erp_origin'])}, "
            "updated_at=now() WHERE provider='woocommerce' AND site_key='danks.store' "
            "AND (public_origin, admin_origin, erp_origin) IS DISTINCT FROM "
            f"({literal(values['public_origin'])}, {literal(values['admin_origin'])}, {literal(values['erp_origin'])})")


def psql(args, sql, *, run=subprocess.run):
    result = run(['docker', 'exec', '-i', args.docker_container, 'psql', '-X', '-v', 'ON_ERROR_STOP=1', '-At',
                  '-U', args.user, '-d', args.database, '-c', sql], capture_output=True, text=True, check=True)
    return result.stdout.strip()


def report(args, target=None, *, run=subprocess.run):
    rows = json.loads(psql(args, QUERY, run=run) or '[]')
    for row in rows:
        row['state'] = classify({k: row[k] for k in ('provider', 'site_key', *ORIGIN_COLUMNS)}, target)
    return {'rows': rows, 'production_links': sum(r['state'] == 'production' for r in rows),
            'ok': all(r['state'] != 'production' for r in rows)}


def main(argv=None, *, run=subprocess.run, root=TARGET_ROOT, ownership=True):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('command', choices=('check', 'reconcile'))
    parser.add_argument('--docker-container', required=True)
    parser.add_argument('--user', required=True)
    parser.add_argument('--database', required=True)
    parser.add_argument('--isolated-target', help='Root-owned declaration under ' + str(TARGET_ROOT))
    args = parser.parse_args(argv)
    target = None
    if args.isolated_target:
        try:
            target = destination_from_declaration(read_declaration(args.isolated_target, root=root,
                                                                   ownership=ownership))
        except IsolatedTargetError as exc:
            parser.error(f'Reviewed isolated target required: {exc}')
        if target.mp_database != args.database:
            parser.error('Database differs from the isolated target declaration')
    elif args.command == 'reconcile':
        parser.error('reconcile requires --isolated-target')
    if args.command == 'reconcile':
        before = report(args, target, run=run)
        psql(args, reconcile_sql(target), run=run)
        after = report(args, target, run=run)
        result = {'command': 'reconcile', 'isolated_target': target.name, 'before': before, 'after': after,
                  'changed': before['rows'] != after['rows']}
        print(json.dumps(result, indent=2))
        return 0 if after['ok'] else 1
    result = dict(report(args, target, run=run), command='check')
    print(json.dumps(result, indent=2))
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
