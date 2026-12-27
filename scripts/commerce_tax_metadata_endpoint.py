#!/usr/bin/env python3
"""Authenticated, socket-activated Colorado tax administration metadata endpoint for n8n (#342).

Mirrors ``scripts/commerce_catalog_endpoint.py`` using systemd socket activation
(``Accept=yes``): each n8n call starts one short-lived process with the connection on
stdin and exits immediately after replying. Nothing runs between calls.

Interface (JSON, ``Authorization: Bearer <COMMERCE_TAX_METADATA_TOKEN>``):

  GET  /v1/health   configuration, authorization, cache freshness, provenance, retry & alert status (no external call)
  POST /v1/run      one bounded refresh/reconciliation cycle; optional JSON body:
                    {"interval_seconds": 21600, "max_age_hours": 20, "warn_expiry_days": 14,
                     "force": false, "reason": "scheduled"|"bootstrap"|"manual"|"reconcile_unmatched"}

Responses:
  200  status=idle | ok | attention | backoff
  400  bad_request
  401  unauthorized
  405  method_not_allowed
  409  busy (exclusive lock held by an active refresh)
  413  too_large
  500  misconfigured
  502  error (upstream CDOR fetch/validation failed; last-known-good cache preserved untouched)
  503  disabled (volatile /run/rootedops/tax-metadata-authorized marker absent or mismatched)

Arbitrary URLs, file paths, or shell commands are never accepted.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import re
import socket
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'integrations/commerce'))
sys.path.insert(0, str(ROOT / 'scripts'))

from co_admin_metadata import (  # noqa: E402
    AdminMetadataCache,
    CACHE_ENV,
    DEFAULT_CACHE_PATH,
    DEFAULT_MAX_AGE_DAYS,
    DEFAULT_WARN_EXPIRY_DAYS,
    run_managed_refresh,
)

MAX_BODY = 4096
TOKEN_ENV = 'COMMERCE_TAX_METADATA_TOKEN'
COMPONENT = 'tax-metadata'
ALLOWED_REASONS = frozenset({'scheduled', 'bootstrap', 'manual', 'reconcile_unmatched'})
CORRELATION_RE = re.compile(r'^[A-Za-z0-9_.:-]{1,80}$')
RUNTIME_MODULES = ('co_admin_metadata', 'rootedops_commerce.co_gis_policy', 'commerce_order_worker_env')


def environment_value(value: str) -> str:
    from commerce_order_worker_env import InvalidDSN, dotenv_dsn
    value = value.strip()
    if not value:
        return ''
    try:
        return dotenv_dsn(value)
    except InvalidDSN:
        return value


def read_projection(credentials_dir, component: str = COMPONENT):
    """Return ``(settings, authorization_problem)`` from the systemd credentials directory."""
    directory = Path(credentials_dir) if credentials_dir else None
    env_file = None
    if directory is not None:
        for candidate in ('tax-metadata.env', 'catalog.env'):
            if (directory / candidate).is_file():
                env_file = directory / candidate
                break
    if env_file is None:
        return {}, 'The projected tax-metadata environment is not installed'
    raw = env_file.read_bytes()
    settings = {}
    for line in raw.decode().splitlines():
        name, separator, value = line.partition('=')
        if separator and name.strip() and not name.lstrip().startswith('#'):
            settings[name.strip()] = environment_value(value)
    marker = directory / 'authorized'
    expected = f'{component}:{hashlib.sha256(raw).hexdigest()}'
    if not marker.is_file():
        return settings, 'Colorado tax metadata refresh is not authorized in this environment'
    if marker.read_text().strip() != expected:
        return settings, (
            'The authorization does not match the installed tax-metadata configuration; '
            'review it and authorize again'
        )
    return settings, None


def _sanitize_correlation(raw) -> str:
    if isinstance(raw, str) and CORRELATION_RE.fullmatch(raw.strip()):
        return raw.strip()
    return 'tax-meta-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')


def _bounded_int(body: dict, key: str, low: int, high: int, default: int) -> int:
    value = body.get(key, default)
    if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
        raise ValueError(f'{key} must be an integer from {low} to {high}')
    return value


def self_test(credentials_dir, state_dir=None):
    """Verify runtime imports, projection validity, and state directory writability without network calls."""
    import importlib
    sys.path.insert(0, str(ROOT / 'erpnext/apps/rootedops_commerce'))
    report = {'service': COMPONENT, 'imports': {}, 'ok': True}
    for name in RUNTIME_MODULES:
        try:
            importlib.import_module(name)
            report['imports'][name] = 'ok'
        except Exception as exc:
            report['imports'][name] = f'{type(exc).__name__}: {str(exc)[:160]}'
            report['ok'] = False
    try:
        endpoint = TaxMetadataEndpoint(credentials_dir, state_dir)
        report['projection_installed'] = bool(endpoint.environ)
        report['configuration_problem'] = endpoint.configuration_problem() if endpoint.environ else None
        report['authorization_problem'] = endpoint.authorization_problem
        cache_dir = endpoint.cache_path().parent
        cache_dir.mkdir(parents=True, exist_ok=True)
        probe = cache_dir / '.selftest-probe'
        probe.write_text('ok\n', encoding='utf-8')
        probe.unlink(missing_ok=True)
        report['state_dir_writable'] = True
    except Exception as exc:
        report['configuration_problem'] = f'{type(exc).__name__}: {str(exc)[:160]}'
        report['state_dir_writable'] = False
        report['ok'] = False
    if report.get('configuration_problem'):
        report['ok'] = False
    return report


class TaxMetadataEndpoint:
    """Routing, auth, authorization, and bounded refresh orchestration (socket-independent for testing)."""

    def __init__(self, credentials_dir, state_dir=None, *, refresher=None, clock=None,
                 enforce_minimums: bool = True):
        self.environ, self.authorization_problem = read_projection(credentials_dir, COMPONENT)
        self.state_dir = Path(state_dir) if state_dir else None
        self.refresher = refresher
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.enforce_minimums = enforce_minimums

    def cache_path(self) -> Path:
        configured = (self.environ.get(CACHE_ENV) or '').strip()
        if configured:
            p = Path(configured)
            if not p.is_absolute():
                raise ValueError(f'{CACHE_ENV} must be an absolute path')
            return p
        if self.state_dir is not None:
            return self.state_dir / DEFAULT_CACHE_PATH.name
        return DEFAULT_CACHE_PATH

    def configuration_problem(self):
        from urllib.parse import urlparse
        token = (self.environ.get(TOKEN_ENV) or '').strip()
        if not token:
            return {'status': 'misconfigured', 'missing': [TOKEN_ENV]}
        if len(token) < 43:
            return {'status': 'misconfigured', 'detail': 'The service token must be high entropy (43+ characters)'}
        raw_url = (self.environ.get('COMMERCE_TAX_METADATA_URL') or '').strip()
        if raw_url:
            parsed = urlparse(raw_url)
            if parsed.scheme not in ('http', 'https') or not parsed.hostname:
                return {'status': 'misconfigured', 'detail': 'COMMERCE_TAX_METADATA_URL must be an http(s) URL'}
        try:
            self.cache_path()
        except ValueError as exc:
            return {'status': 'misconfigured', 'detail': str(exc)}
        return None

    def authorized_environment(self) -> bool:
        return self.authorization_problem is None

    def token_valid(self, headers) -> bool:
        expected = (self.environ.get(TOKEN_ENV) or '').strip()
        presented = headers.get('Authorization') or ''
        if not expected or not presented.startswith('Bearer '):
            return False
        return hmac.compare_digest(presented[7:].strip().encode(), expected.encode())

    def handle(self, method: str, path: str, headers: dict, body: bytes):
        path = path.split('?', 1)[0]
        if path not in ('/v1/health', '/v1/run'):
            return 404, {'status': 'not_found'}
        if not self.token_valid(headers):
            return 401, {'status': 'unauthorized'}
        if (path, method) not in (('/v1/health', 'GET'), ('/v1/run', 'POST')):
            return 405, {'status': 'method_not_allowed'}
        problem = self.configuration_problem()
        enabled = self.authorized_environment()
        now_dt = self.clock()
        today = now_dt.date().isoformat()
        if path == '/v1/health':
            cache_health = None
            if problem is None:
                loader = AdminMetadataCache(self.cache_path(), enforce_minimums=self.enforce_minimums)
                cache_health = loader.health_status(
                    today,
                    max_age_days=DEFAULT_MAX_AGE_DAYS,
                    warn_expiry_days=DEFAULT_WARN_EXPIRY_DAYS,
                )
            return 200, {
                'service': COMPONENT,
                'authorized': enabled,
                'authorization_problem': self.authorization_problem,
                'configured': problem is None,
                'problem': problem,
                'cache': cache_health,
            }
        if problem:
            return 500, dict(problem, service=COMPONENT)
        if not enabled:
            return 503, {'status': 'disabled', 'service': COMPONENT, 'detail': self.authorization_problem}
        if len(body) > MAX_BODY:
            return 413, {'status': 'too_large'}
        try:
            options = json.loads(body.decode() or '{}')
            if not isinstance(options, dict):
                raise ValueError('JSON object required')
            unknown = set(options) - {'interval_seconds', 'max_age_hours', 'warn_expiry_days', 'force', 'reason'}
            if unknown:
                raise ValueError('Unsupported option ' + sorted(unknown)[0])
            interval_seconds = _bounded_int(options, 'interval_seconds', 300, 86400, 21600)
            max_age_hours = _bounded_int(options, 'max_age_hours', 1, 168, 20)
            warn_expiry_days = _bounded_int(options, 'warn_expiry_days', 1, 60, DEFAULT_WARN_EXPIRY_DAYS)
            force = options.get('force', False)
            if type(force) is not bool:
                raise ValueError('force must be a boolean')
            reason = options.get('reason', 'scheduled')
            if reason not in ALLOWED_REASONS:
                raise ValueError(f'Unsupported refresh reason {reason!r}')
        except (ValueError, UnicodeDecodeError) as exc:
            return 400, {'status': 'bad_request', 'detail': str(exc)[:200]}

        correlation_id = _sanitize_correlation(headers.get('X-Correlation-Id'))
        return run_managed_refresh(
            cache_path=self.cache_path(),
            interval_seconds=interval_seconds,
            max_age_hours=max_age_hours,
            warn_expiry_days=warn_expiry_days,
            force=force,
            reason=reason,
            correlation_id=correlation_id,
            now_dt=now_dt,
            refresher=self.refresher,
            enforce_minimums=self.enforce_minimums,
        )


def serve_one_socket(endpoint: TaxMetadataEndpoint, fd: int = 0) -> None:
    conn = socket.fromfd(fd, socket.AF_INET, socket.SOCK_STREAM)
    conn.settimeout(15)

    class OneRequest(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def log_message(self, format, *args):
            pass

        def _dispatch(self):
            try:
                length = int(self.headers.get('Content-Length') or 0)
            except ValueError:
                length = MAX_BODY + 1
            if length < 0 or length > MAX_BODY:
                status, payload = 413, {'status': 'too_large'}
            else:
                body = self.rfile.read(length) if length else b''
                status, payload = endpoint.handle(self.command, self.path, dict(self.headers), body)
            raw = json.dumps(payload, sort_keys=True, separators=(',', ':')).encode()
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(raw)))
            self.send_header('Connection', 'close')
            self.end_headers()
            self.wfile.write(raw)
            self.close_connection = True

        do_GET = do_POST = do_PUT = do_DELETE = _dispatch

    try:
        OneRequest(conn, conn.getpeername(), None)
    finally:
        conn.close()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--self-test', action='store_true')
    parser.add_argument('--credentials-dir', default=os.environ.get('CREDENTIALS_DIRECTORY'))
    parser.add_argument('--state-dir', default=os.environ.get('STATE_DIRECTORY'))
    args = parser.parse_args(argv)
    if args.self_test:
        report = self_test(args.credentials_dir, args.state_dir)
        print(json.dumps(report, sort_keys=True))
        return 0 if report['ok'] else 1
    endpoint = TaxMetadataEndpoint(args.credentials_dir, args.state_dir)
    serve_one_socket(endpoint, fd=0)
    return 0


if __name__ == '__main__':
    sys.exit(main())
