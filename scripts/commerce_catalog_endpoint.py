#!/usr/bin/env python3
"""Authenticated, on-demand catalog endpoint that n8n calls (MushroomProcess 099).

systemd socket activation (``Accept=yes``) starts one short-lived process per
connection with the connection as standard input; nothing runs between calls,
so this is not a daemon or a polling timer. n8n schedules the calls and keeps
the execution history; MushroomProcess keeps durable request state.

Two services, each with its own socket, token, credentials and authorization
marker:

``requests``  runs the reviewed catalog request executors once
              (creation, link verification, publication, editorial checks and
              visibility changes an operator authorized in MushroomProcess).
``metadata``  refreshes ERPNext leaf Item Groups when an operator requested it or
              the snapshot is due (read-only ERPNext credential, no WooCommerce).

Interface (JSON, ``Authorization: Bearer <token>``):

  GET  /v1/health   configuration and authorization state; no remote call
  POST /v1/run      one bounded run; optional body {"interval_seconds": 60,
                    "limit": 5} (requests) or {"interval_seconds": 300,
                    "max_age_hours": 12} (metadata); ``X-Correlation-Id`` names
                    the n8n execution
  POST /v1/categories   ``requests`` only: read WooCommerce's product categories when
                    MushroomProcess says they are due (an operator asked, or the list is
                    old). Reads WooCommerce and executes no catalog request

Responses: 200 with the run summary (``status`` idle, ok or attention), 401
without a valid token, 409 while another run of the same service holds the
lock, 502 when MushroomProcess or the run failed, and 503 ``disabled`` unless
the environment is authorized. systemd passes two credentials to each run: the
projected role environment (``catalog.env``) and the volatile marker
``/run/rootedops/catalog-<service>-authorized`` (``authorized``), which only
``deploy_commerce_release_b.py activate`` writes, naming the SHA-256 of the
reviewed projection. Restores and reboots start without the marker, so no
remote write happens until an administrator authorizes the environment, and a
changed projection (for example rotated credentials) needs a new authorization.
Arbitrary commands, request IDs or remote targets are never accepted.

Settings in the projected role environment
(``commerce_order_worker_env.py catalog-requests|catalog-metadata``):
COMMERCE_CATALOG_MP_DSN (restricted mp_catalog_worker login),
COMMERCE_CATALOG_ERP_ORIGIN, COMMERCE_CATALOG_WOO_ORIGIN (requests only),
ERP_AUTHORIZATION and WOO_AUTHORIZATION (requests; the dedicated
COMMERCE_CATALOG_ERP_AUTHORIZATION replaces ERP_AUTHORIZATION for ERPNext when set) or
COMMERCE_CATALOG_ERP_READ_AUTHORIZATION (metadata), the service token and
optional COMMERCE_CATALOG_SITE_KEY (default danks.store).
"""
import argparse
import fcntl
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import socket
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'integrations/commerce'))
sys.path.insert(0, str(ROOT / 'scripts'))

MAX_BODY = 4096
SERVICES = {
    'requests': {
        'token': 'COMMERCE_CATALOG_REQUESTS_TOKEN',
        'marker': 'catalog-requests-authorized',
        'required': ('COMMERCE_CATALOG_MP_DSN', 'COMMERCE_CATALOG_ERP_ORIGIN', 'COMMERCE_CATALOG_WOO_ORIGIN',
                     'ERP_AUTHORIZATION', 'WOO_AUTHORIZATION'),
        'interval': 60,
    },
    'metadata': {
        'token': 'COMMERCE_CATALOG_METADATA_TOKEN',
        'marker': 'catalog-metadata-authorized',
        'required': ('COMMERCE_CATALOG_MP_DSN', 'COMMERCE_CATALOG_ERP_ORIGIN',
                     'COMMERCE_CATALOG_ERP_READ_AUTHORIZATION'),
        'interval': 300,
    },
}


def environment_value(value):
    """One systemd EnvironmentFile value: strip one layer of dotenv quoting, as systemd does.

    The role projection keeps the private .env quoting so the same file also works as an
    EnvironmentFile; the endpoint reads it directly and must apply the same rule to every
    value (DSNs, authorizations and the service token alike)."""
    from commerce_order_worker_env import InvalidDSN, dotenv_dsn
    value = value.strip()
    if not value:
        return ''
    try:
        return dotenv_dsn(value)
    except InvalidDSN:
        return value


def read_projection(credentials_dir, component):
    """Return (settings, authorization problem) from the systemd credentials of one run.

    The authorization marker names the SHA-256 of the projection bytes exactly as staged."""
    directory = Path(credentials_dir) if credentials_dir else None
    if directory is None or not (directory / 'catalog.env').is_file():
        return {}, 'The projected catalog environment is not installed'
    raw = (directory / 'catalog.env').read_bytes()
    settings = {}
    for line in raw.decode().splitlines():
        name, separator, value = line.partition('=')
        if separator and name.strip() and not name.lstrip().startswith('#'):
            settings[name.strip()] = environment_value(value)
    marker = directory / 'authorized'
    expected = f'{component}:{hashlib.sha256(raw).hexdigest()}'
    if not marker.is_file():
        return settings, 'Catalog processing is not authorized in this environment'
    if marker.read_text().strip() != expected:
        return settings, ('The authorization does not match the installed configuration; '
                          'review it and authorize again')
    return settings, None


RUNTIME_MODULES = ('catalog_automation', 'catalog_mapping', 'catalog_publication', 'commerce_catalog_requests',
                   'commerce_catalog_tax', 'commerce_order_worker_env', 'psycopg')


def self_test(service, credentials_dir):
    """Import every module a run needs and check the projection, without any network call.

    deploy_commerce_release_b.py runs this inside the installed unit's sandbox before it
    authorizes the endpoint, so a missing read-only mount or package fails the deployment
    instead of the first n8n call."""
    import importlib
    report = {'service': service, 'imports': {}, 'ok': True}
    for name in RUNTIME_MODULES:
        try:
            importlib.import_module(name)
            report['imports'][name] = 'ok'
        except Exception as exc:  # report the failing import, never configuration values
            report['imports'][name] = f'{type(exc).__name__}: {str(exc)[:160]}'
            report['ok'] = False
    try:
        endpoint = Endpoint(service, credentials_dir, None)
        report['projection_installed'] = bool(endpoint.environ)
        report['configuration_problem'] = endpoint.configuration_problem() if endpoint.environ else None
        report['authorization_problem'] = endpoint.authorization_problem
    except Exception as exc:
        report['configuration_problem'] = f'{type(exc).__name__}: {str(exc)[:160]}'
    if report.get('configuration_problem'):
        report['ok'] = False
    return report


def _bounded(body, key, low, high, default):
    value = body.get(key, default)
    if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
        raise ValueError(f'{key} must be an integer from {low} to {high}')
    return value


class Endpoint:
    """Routing, authentication and authorization; independent of the socket for tests."""

    def __init__(self, service, credentials_dir, state_dir, runner=None, categories=None):
        if service not in SERVICES:
            raise ValueError('Unknown catalog endpoint service')
        self.service = service
        self.spec = SERVICES[service]
        self.environ, self.authorization_problem = read_projection(credentials_dir, 'catalog-' + service)
        self.state_dir = Path(state_dir) if state_dir else None
        self.runner = runner or self._run
        self.categories = categories or self._categories

    # --- configuration -------------------------------------------------
    def missing(self):
        names = list(self.spec['required']) + [self.spec['token']]
        return sorted(n for n in names if not (self.environ.get(n) or '').strip())

    def configuration_problem(self):
        missing = self.missing()
        if missing:
            return {'status': 'misconfigured', 'missing': missing}
        if len(self.environ[self.spec['token']].strip()) < 43:
            return {'status': 'misconfigured', 'detail': 'The service token must be high entropy (43+ characters)'}
        from commerce_catalog_tax import origin
        for name in ('COMMERCE_CATALOG_ERP_ORIGIN', 'COMMERCE_CATALOG_WOO_ORIGIN'):
            if name in self.spec['required']:
                try:
                    origin(self.environ[name].strip())
                except ValueError:
                    return {'status': 'misconfigured', 'detail': f'{name} must be an explicit HTTPS origin'}
        return None

    def authorized_environment(self):
        return self.authorization_problem is None

    def site(self):
        return (self.environ.get('COMMERCE_CATALOG_SITE_KEY') or 'danks.store').strip()

    def token_valid(self, headers):
        expected = (self.environ.get(self.spec['token']) or '').strip()
        presented = headers.get('Authorization') or ''
        if not expected or not presented.startswith('Bearer '):
            return False
        return hmac.compare_digest(presented[7:].strip().encode(), expected.encode())

    # --- requests --------------------------------------------------------
    def handle(self, method, path, headers, body):
        """Return (HTTP status, JSON payload)."""
        path = path.split('?', 1)[0]
        routes = {'/v1/health': 'GET', '/v1/run': 'POST'}
        if self.service == 'requests':
            routes['/v1/categories'] = 'POST'
        if path not in routes:
            return 404, {'status': 'not_found'}
        if not self.token_valid(headers):
            return 401, {'status': 'unauthorized'}
        if method != routes[path]:
            return 405, {'status': 'method_not_allowed'}
        problem = self.configuration_problem()
        enabled = self.authorized_environment()
        if path == '/v1/health':
            return 200, {'service': self.service, 'site_key': self.site(), 'authorized': enabled,
                         'authorization_problem': self.authorization_problem,
                         'configured': problem is None, 'problem': problem}
        if problem:
            return 500, dict(problem, service=self.service)
        if not enabled:
            return 503, {'status': 'disabled', 'service': self.service, 'detail': self.authorization_problem}
        if len(body) > MAX_BODY:
            return 413, {'status': 'too_large'}
        allowed = {'interval_seconds', 'limit', 'max_age_hours'} if path == '/v1/run' else set()
        try:
            options = json.loads(body.decode() or '{}')
            if not isinstance(options, dict):
                raise ValueError('JSON object required')
            unknown = set(options) - allowed
            if unknown:
                raise ValueError('Unsupported option ' + sorted(unknown)[0])
            options = {
                'interval_seconds': _bounded(options, 'interval_seconds', 30, 86400, self.spec['interval']),
                'limit': _bounded(options, 'limit', 1, 25, 5),
                'max_age_hours': _bounded(options, 'max_age_hours', 1, 24, 12),
            }
        except (ValueError, UnicodeDecodeError) as exc:
            return 400, {'status': 'bad_request', 'detail': str(exc)[:200]}
        if path == '/v1/categories':
            # No run lock: MushroomProcess lets one caller claim a due read, and no request is executed.
            try:
                count = self.categories()
            except Exception as exc:
                from catalog_automation import sanitize_error
                return 502, {'status': 'error', 'component': 'storefront_categories', 'error': sanitize_error(exc)}
            return 200, {'status': 'idle' if count is None else 'ok', 'component': 'storefront_categories',
                         'refreshed': count is not None, 'category_count': count}
        from catalog_automation import correlation
        options['correlation_id'] = correlation(headers.get('X-Correlation-Id'))
        lock = None
        try:
            if self.state_dir:
                lock = open(self.state_dir / f'{self.service}.lock', 'a')
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    return 409, {'status': 'busy', 'service': self.service,
                                 'detail': 'Another run of this service is in progress'}
            try:
                result = self.runner(options)
            except Exception as exc:  # MushroomProcess unreachable before the run could be recorded
                from catalog_automation import sanitize_error
                result = {'status': 'error', 'component': 'catalog_' + self.service, 'error': sanitize_error(exc)}
        finally:
            if lock:
                lock.close()
        return (502 if result.get('status') == 'error' else 200), result

    def _categories(self):
        """Number of categories recorded, or None when MushroomProcess has no read due."""
        from catalog_mapping import refresh_storefront_categories
        from commerce_catalog_requests import Database, WooCatalog
        env = self.environ
        woo = WooCatalog({'woo_origin': env['COMMERCE_CATALOG_WOO_ORIGIN'].strip(),
                          'woo_authorization': env['WOO_AUTHORIZATION'].strip()})
        return refresh_storefront_categories(Database(env['COMMERCE_CATALOG_MP_DSN'].strip()), woo, site=self.site(),
                                             actor='n8n/catalog-lookup')

    def _run(self, options):
        from catalog_automation import run_catalog_requests, run_metadata_refresh
        from commerce_catalog_requests import Database, ErpCatalog, WooCatalog
        env = self.environ
        mp = Database(env['COMMERCE_CATALOG_MP_DSN'].strip())
        processor = f'n8n/catalog-{self.service}'
        if self.service == 'metadata':
            erp = ErpCatalog({'erp_origin': env['COMMERCE_CATALOG_ERP_ORIGIN'].strip(),
                              'erp_authorization': env['COMMERCE_CATALOG_ERP_READ_AUTHORIZATION'].strip()})
            return run_metadata_refresh(mp, erp, site=self.site(), max_age_hours=options['max_age_hours'],
                                        interval_seconds=options['interval_seconds'],
                                        correlation_id=options['correlation_id'], processor=processor)
        config = {'erp_origin': env['COMMERCE_CATALOG_ERP_ORIGIN'].strip(),
                  'erp_authorization': (env.get('COMMERCE_CATALOG_ERP_AUTHORIZATION')
                                        or env['ERP_AUTHORIZATION']).strip(),
                  'woo_origin': env['COMMERCE_CATALOG_WOO_ORIGIN'].strip(),
                  'woo_authorization': env['WOO_AUTHORIZATION'].strip()}
        return run_catalog_requests(mp, ErpCatalog(config), WooCatalog(config), site=self.site(),
                                    limit=options['limit'], interval_seconds=options['interval_seconds'],
                                    correlation_id=options['correlation_id'], processor=processor)


class _Handler(BaseHTTPRequestHandler):
    server_version = 'RootedOpsCatalog/1'
    sys_version = ''
    timeout = 30
    protocol_version = 'HTTP/1.1'

    def _dispatch(self, method):
        length = self.headers.get('Content-Length') or '0'
        if not length.isdigit() or int(length) > MAX_BODY:
            status, payload = 413, {'status': 'too_large'}
        else:
            body = self.rfile.read(int(length)) if int(length) else b''
            status, payload = self.server.endpoint.handle(method, self.path, self.headers, body)
        raw = json.dumps(payload, sort_keys=True, default=str).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(raw)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Connection', 'close')
        self.end_headers()
        self.wfile.write(raw)
        self.close_connection = True

    def do_GET(self):
        self._dispatch('GET')

    def do_POST(self):
        self._dispatch('POST')

    def log_message(self, fmt, *args):
        # Journal line without headers or bodies.
        endpoint = self.server.endpoint
        sys.stderr.write('%s %s\n' % (getattr(endpoint, 'log_name', 'catalog-' + endpoint.service), fmt % args))


class _Server:
    def __init__(self, endpoint):
        self.endpoint = endpoint


def serve_connection(conn, endpoint):
    """Answer exactly one HTTP request on an accepted connection."""
    try:
        peer = conn.getpeername()
    except OSError:
        peer = ('unix', 0)
    _Handler(conn, peer, _Server(endpoint))
    try:
        conn.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--service', required=True, choices=sorted(SERVICES))
    parser.add_argument('--credentials-dir', type=Path, default=os.environ.get('CREDENTIALS_DIRECTORY'))
    parser.add_argument('--state-dir', type=Path, default=os.environ.get('STATE_DIRECTORY'))
    parser.add_argument('--self-test', action='store_true',
                        help='Check imports and configuration inside the sandbox; no socket, no network')
    args = parser.parse_args(argv)
    if args.self_test:
        report = self_test(args.service, args.credentials_dir)
        print(json.dumps(report, sort_keys=True))
        return 0 if report['ok'] else 1
    endpoint = Endpoint(args.service, args.credentials_dir, args.state_dir)
    conn = socket.socket(fileno=os.dup(0))
    try:
        serve_connection(conn, endpoint)
    finally:
        conn.close()
    return 0


if __name__ == '__main__':
    sys.exit(main())
