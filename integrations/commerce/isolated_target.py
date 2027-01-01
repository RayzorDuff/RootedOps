"""Destinations for the production-pinned commerce workers.

The order worker and the local stock publisher are pinned to the production
ERPNext, WooCommerce, MushroomProcess database and WordPress container. That pin
is unchanged: a configuration without ``isolated_target`` resolves to
``PRODUCTION`` and each caller keeps its exact production checks.

An isolated acceptance target (for example a synthetic test3 stack) runs the same
production code paths against different destinations only when all of these hold:

* the private worker configuration names ``isolated_target: <id>``;
* the host carries a root-owned target declaration at
  ``/etc/rootedops/isolated-commerce-targets/<id>.json`` (production hosts have
  none, and a configuration file alone can never redirect a worker);
* every origin in the declaration uses a reserved ``.test`` host name (RFC 6761),
  which public DNS never resolves, so a misrouted request cannot reach production;
* no production origin, ERPNext site, database name or WordPress container appears;
* the configuration's own database names and Woo origin equal the declaration;
* the PostgreSQL connection goes to the declared ``database_host`` and the server
  reports the declared ``database_system_identifier``. A database name alone never
  proves isolation (``verify_database``).

The logical channel identity (``site_key``, normally ``danks.store``) is not a
destination and is kept, so MushroomProcess and ERPNext records keep their
production shape.
"""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import stat
from urllib.parse import urlsplit

TARGET_ROOT = Path('/etc/rootedops/isolated-commerce-targets')
TARGET_ID = re.compile(r'[a-z0-9][a-z0-9-]{1,31}')
PRODUCTION_HOST_SUFFIXES = ('danks.store', 'dankmushrooms.net', 'rootedpsyche.org')
PRODUCTION_DATABASES = frozenset({'mushroomprocess', 'mushroomprocess_bridge', 'commerce_inbox'})
PRODUCTION_CONTAINERS = frozenset({'dank-store-test-dank-wordpress-1'})
DECLARATION_KEYS = {'schema_version', 'target_id', 'description', 'erp_origin', 'erp_site', 'woo_origin',
                    'wordpress_container', 'inbox_database', 'mp_database', 'ca_file',
                    'database_host', 'database_system_identifier'}


@dataclass(frozen=True)
class Destination:
    name: str
    erp_origin: str
    erp_site: str
    woo_origin: str
    order_shop_origin: str
    mp_database: str
    wordpress_container: str
    inbox_database: str = ''
    ca_file: str = ''
    database_host: str = ''
    database_system_identifier: str = ''

    @property
    def isolated(self):
        return self.name != 'production'


PRODUCTION = Destination(name='production', erp_origin='https://erp.danks.store', erp_site='erp.danks.store',
                         woo_origin='https://dankmushrooms.net', order_shop_origin='https://danks.store',
                         mp_database='mushroomprocess_bridge',
                         wordpress_container='dank-store-test-dank-wordpress-1')


class IsolatedTargetError(ValueError):
    pass


def _production_host(host):
    return any(host == s or host.endswith('.' + s) for s in PRODUCTION_HOST_SUFFIXES)


def _test_origin(value, field):
    p = urlsplit(value) if isinstance(value, str) else None
    host = (p.hostname or '') if p else ''
    if (not p or p.scheme != 'https' or not host.endswith('.test') or _production_host(host)
            or p.port not in (None, 443) or p.username or p.password or p.query or p.fragment
            or p.path not in ('', '/')):
        raise IsolatedTargetError(f'{field} must be an exact https://<name>.test origin')
    return 'https://' + host


def _root_owned(path, *, directory):
    info = os.lstat(path)
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    if not kind(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise IsolatedTargetError(f'{path} must be a root-owned {"directory" if directory else "file"} '
                                  'that only root can write')


def read_declaration(target_id, *, root=TARGET_ROOT, ownership=True):
    if not isinstance(target_id, str) or not TARGET_ID.fullmatch(target_id):
        raise IsolatedTargetError('isolated_target must be a short lower-case target id')
    path = Path(root) / (target_id + '.json')
    try:
        if ownership:
            _root_owned(root, directory=True)
            _root_owned(path, directory=False)
        data = json.loads(path.read_text())
    except FileNotFoundError:
        raise IsolatedTargetError('No isolated target declaration on this host') from None
    except IsolatedTargetError:
        raise
    except (OSError, ValueError) as exc:
        raise IsolatedTargetError(f'Unreadable isolated target declaration: {type(exc).__name__}') from None
    if not isinstance(data, dict) or set(data) - DECLARATION_KEYS or data.get('schema_version') != 1:
        raise IsolatedTargetError('Isolated target declaration has an unsupported shape')
    if data.get('target_id') != target_id:
        raise IsolatedTargetError('Isolated target declaration id differs')
    return data


def destination_from_declaration(data):
    erp = _test_origin(data.get('erp_origin'), 'erp_origin')
    woo = _test_origin(data.get('woo_origin'), 'woo_origin')
    site = data.get('erp_site')
    if not isinstance(site, str) or not re.fullmatch(r'[a-z0-9][a-z0-9.-]{1,120}', site) or site == PRODUCTION.erp_site:
        raise IsolatedTargetError('erp_site must name the isolated ERPNext site')
    dbs = {}
    for field in ('mp_database', 'inbox_database'):
        value = data.get(field, '')
        if field == 'mp_database' or value:
            if not isinstance(value, str) or not re.fullmatch(r'[a-z_][a-z0-9_]{0,62}', value) or value in PRODUCTION_DATABASES:
                raise IsolatedTargetError(f'{field} must name a non-production database')
        dbs[field] = value
    if dbs['inbox_database'] and dbs['inbox_database'] == dbs['mp_database']:
        raise IsolatedTargetError('Use a dedicated isolated order inbox database')
    container = data.get('wordpress_container', '')
    if container and (not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,62}', container) or container in PRODUCTION_CONTAINERS):
        raise IsolatedTargetError('wordpress_container must name the isolated WordPress container')
    ca = data.get('ca_file', '')
    if ca and (not isinstance(ca, str) or not ca.startswith('/etc/rootedops/') or '..' in ca):
        raise IsolatedTargetError('ca_file must be a CA bundle under /etc/rootedops')
    host = data.get('database_host', '')
    if host and (not isinstance(host, str) or _production_host(host.lower())
                 or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.:-]{0,253}', host)):
        raise IsolatedTargetError('database_host must be the exact host of the isolated PostgreSQL server')
    system = data.get('database_system_identifier', '')
    if system and (not isinstance(system, str) or not re.fullmatch(r'[0-9]{10,20}', system)):
        raise IsolatedTargetError('database_system_identifier must be the quoted PostgreSQL system identifier')
    return Destination(name='isolated:' + data['target_id'], erp_origin=erp, erp_site=site, woo_origin=woo,
                       order_shop_origin=woo, mp_database=dbs['mp_database'], inbox_database=dbs['inbox_database'],
                       wordpress_container=container, ca_file=ca,
                       database_host=host, database_system_identifier=system)


def resolve(config, *, root=TARGET_ROOT, ownership=True):
    """Return PRODUCTION, or the validated isolated destination the config and host both declare."""
    target_id = config.get('isolated_target')
    if target_id is None:
        return PRODUCTION
    dest = destination_from_declaration(read_declaration(target_id, root=root, ownership=ownership))
    for field in ('mp_database', 'inbox_database'):
        if field in config and config[field] != getattr(dest, field):
            raise IsolatedTargetError(f'Configuration {field} differs from the isolated target declaration')
    if 'woo_origin' in config and config['woo_origin'] != dest.woo_origin:
        raise IsolatedTargetError('Configuration woo_origin differs from the isolated target declaration')
    return dest


def database_identity(db):
    """The server and database actually reached, as reported by PostgreSQL itself."""
    row = db.execute("SELECT current_database(), (SELECT oid::text FROM pg_database WHERE datname=current_database()), "
                     "(SELECT system_identifier::text FROM pg_control_system())").fetchone()
    return dict(database=row[0], database_oid=row[1], system_identifier=row[2])


def verify_database(destination, dsn_info, db):
    """Refuse an isolated worker whose connection does not reach the declared PostgreSQL server."""
    if not destination.isolated:
        return
    if not destination.database_host or not destination.database_system_identifier:
        raise IsolatedTargetError('Isolated target declares no database_host and database_system_identifier')
    if (dsn_info.get('host') != destination.database_host or dsn_info.get('hostaddr') or dsn_info.get('service')):
        raise IsolatedTargetError('Database host differs from the isolated target declaration')
    if database_identity(db)['system_identifier'] != destination.database_system_identifier:
        raise IsolatedTargetError('The database server is not the declared isolated server')


def accepts_erp(destination, base=None, site=None):
    """True only for the production ERPNext pin or a validated isolated destination's own ERPNext."""
    if not isinstance(destination, Destination):
        return False
    if base is not None and base != destination.erp_origin:
        return False
    if site is not None and site != destination.erp_site:
        return False
    return destination is PRODUCTION or destination.isolated
