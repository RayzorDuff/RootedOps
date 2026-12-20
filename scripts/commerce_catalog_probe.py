#!/usr/bin/env python3
"""Operator-owned local readback probes for four-participant catalog reconciliation.

Never fabricates readiness observations and never passes Bearer tokens in argv.
Each subcommand queries the real running participant runtime and emits strictly
validated JSON: {"catalog_job": ..., "catalog_active": ..., "policy_sha256": ...}.
"""
import argparse
import http.client
import ipaddress
import json
import os
from pathlib import Path
import re
import ssl
import stat
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
COMMERCE_DIR = ROOT / 'integrations' / 'commerce'
if str(COMMERCE_DIR) not in sys.path:
    sys.path.insert(0, str(COMMERCE_DIR))

from private_config import is_systemd_credential  # noqa: E402

SHA256_RE = re.compile(r'^[a-f0-9]{64}$')
SAFE_IDENT_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$')
ENV_KEY_RE = re.compile(r'^[A-Z][A-Z0-9_]{0,127}$')
MAX_RESPONSE_BYTES = 1_048_576
DEFAULT_PRODUCTION_ORDER = COMMERCE_DIR / 'production_order.py'


def validate_observed(payload):
    """Validate and project an observed catalog runtime payload strictly."""
    if not isinstance(payload, dict):
        raise ValueError('Observed payload must be a JSON object')
    job = payload.get('catalog_job')
    digest = payload.get('policy_sha256')
    active = payload.get('catalog_active')
    if not isinstance(job, str) or not SHA256_RE.fullmatch(job):
        raise ValueError('Observed payload missing valid catalog_job')
    if not isinstance(digest, str) or not SHA256_RE.fullmatch(digest):
        raise ValueError('Observed payload missing valid policy_sha256')
    if not isinstance(active, dict) or any(
        not isinstance(k, str) or not isinstance(v, dict) for k, v in active.items()
    ):
        raise ValueError('Observed payload missing valid catalog_active map')
    return {
        'catalog_job': job,
        'catalog_active': active,
        'policy_sha256': digest,
    }


def _read_private_text(path, *, expected_credential_names=None, max_bytes=65536):
    path = Path(path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY)
    with os.fdopen(fd) as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > max_bytes:
            raise ValueError('Private regular file required')
        if info.st_mode & 0o077 and not is_systemd_credential(
            path, info, expected_names=expected_credential_names
        ):
            raise ValueError('Private 0600 file required')
        return stream.read()


def _load_checkout_token(*, token=None, token_file=None, env=None):
    if token is not None:
        raw = str(token).strip()
    elif token_file is not None:
        text = _read_private_text(token_file)
        lines = [line.strip() for line in text.splitlines() if line.strip() and not line.lstrip().startswith('#')]
        env_matches = [
            line.partition('=')[2].strip()
            for line in lines
            if line.startswith('COMMERCE_CHECKOUT_TAX_TOKEN=')
        ]
        if env_matches:
            if len(env_matches) != 1:
                raise ValueError('Expected exactly one COMMERCE_CHECKOUT_TAX_TOKEN entry')
            raw = env_matches[0]
        elif len(lines) == 1 and '=' not in lines[0]:
            raw = lines[0]
        else:
            raise ValueError('Unrecognized checkout token file format')
    else:
        source = os.environ if env is None else env
        raw = str(source.get('COMMERCE_CHECKOUT_TAX_TOKEN', '')).strip()
    if not raw or any(ord(c) <= 32 or ord(c) >= 127 for c in raw):
        raise ValueError('Valid checkout Bearer token required via environment or --token-file')
    return raw


def _validate_local_host(host):
    if not isinstance(host, str) or not host.strip():
        raise ValueError('Local listener host required')
    cleaned = host.strip()
    if cleaned == 'localhost':
        return cleaned
    addr = ipaddress.ip_address(cleaned)
    if addr.is_unspecified or not (addr.is_loopback or addr.is_private):
        raise ValueError('Checkout probe may query only loopback or RFC 1918 local listeners')
    return str(addr)


def probe_checkout(
    *,
    host='127.0.0.1',
    port=8104,
    scheme='http',
    token=None,
    token_file=None,
    ca_file=None,
    timeout=4.0,
    env=None,
):
    """Query the live checkout verifier GET /health with Bearer auth from env or 0600 file."""
    target_host = _validate_local_host(host)
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError('Valid TCP port required')
    if scheme not in ('http', 'https'):
        raise ValueError('Scheme must be http or https')
    if not 0 < float(timeout) <= 5.0:
        raise ValueError('Probe timeout must be between 0 and 5 seconds')
    bearer = _load_checkout_token(token=token, token_file=token_file, env=env)

    if scheme == 'https':
        ctx = ssl.create_default_context(cafile=str(ca_file) if ca_file else None)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        conn = http.client.HTTPSConnection(target_host, port, timeout=float(timeout), context=ctx)
    else:
        conn = http.client.HTTPConnection(target_host, port, timeout=float(timeout))
    try:
        conn.request(
            'GET',
            '/health',
            headers={
                'Authorization': 'Bearer ' + bearer,
                'Accept': 'application/json',
                'Cache-Control': 'no-store',
            },
        )
        response = conn.getresponse()
        raw = response.read(MAX_RESPONSE_BYTES + 1)
    finally:
        conn.close()

    if response.status != 200:
        raise RuntimeError(f'Checkout health probe returned HTTP {response.status}')
    if len(raw) > MAX_RESPONSE_BYTES:
        raise ValueError('Checkout health response exceeds size limit')
    body = json.loads(raw.decode('utf-8'))
    if not isinstance(body, dict) or body.get('policy_current') is not True:
        raise RuntimeError('Checkout policy is not current')
    return validate_observed(body)


def _load_private_env_file(path):
    text = _read_private_text(path)
    values = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith('#'):
            continue
        key, sep, val = stripped.partition('=')
        key = key.strip()
        if not sep or not ENV_KEY_RE.fullmatch(key) or key in values:
            raise ValueError('Invalid private environment file')
        values[key] = val.strip()
    return values


def probe_worker(
    *,
    config_path,
    python_bin=None,
    script_path=None,
    env_file=None,
    timeout=4.5,
    env=None,
    run=subprocess.run,
):
    """Run production_order.py catalog-observed against live MP/inbox DSNs from environment."""
    cfg = Path(config_path)
    if not cfg.is_file():
        raise ValueError('Worker runtime config file required')
    if not 0 < float(timeout) <= 5.0:
        raise ValueError('Probe timeout must be between 0 and 5 seconds')
    proc_env = dict(os.environ if env is None else env)
    if env_file is not None:
        proc_env.update(_load_private_env_file(env_file))
    if proc_env.get('COMMERCE_PRODUCTION_ORDER_PILOT') != '1':
        raise ValueError('COMMERCE_PRODUCTION_ORDER_PILOT=1 required in worker probe environment')
    if not proc_env.get('COMMERCE_LIVE_INBOX_DSN') or not proc_env.get('COMMERCE_LIVE_MP_DSN'):
        raise ValueError('COMMERCE_LIVE_INBOX_DSN and COMMERCE_LIVE_MP_DSN required in environment')

    existing_pp = proc_env.get('PYTHONPATH', '')
    parts = [p for p in existing_pp.split(os.pathsep) if p]
    if str(COMMERCE_DIR) not in parts:
        parts.insert(0, str(COMMERCE_DIR))
    proc_env['PYTHONPATH'] = os.pathsep.join(parts)

    py = str(python_bin or sys.executable)
    script = str(script_path or DEFAULT_PRODUCTION_ORDER)
    result = run(
        [py, '-B', script, 'catalog-observed', '--config', str(cfg)],
        check=True,
        timeout=float(timeout),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        env=proc_env,
    )
    parsed = json.loads(result.stdout)
    return validate_observed(parsed)


def probe_erp(
    *,
    site,
    container=None,
    bench_bin='bench',
    docker_bin='docker',
    timeout=4.5,
    run=subprocess.run,
):
    """Invoke bench --site <site> execute rootedops_commerce.item_tax_review.catalog_observed."""
    if not isinstance(site, str) or not SAFE_IDENT_RE.fullmatch(site):
        raise ValueError('Valid ERP site name required')
    if not 0 < float(timeout) <= 5.0:
        raise ValueError('Probe timeout must be between 0 and 5 seconds')
    for label, binary in (('bench', bench_bin), ('docker', docker_bin)):
        if not isinstance(binary, str) or not binary or any(c.isspace() or ord(c) < 32 for c in binary):
            raise ValueError(f'Valid {label} executable path required')

    bench_argv = [
        bench_bin,
        '--site',
        site,
        'execute',
        'rootedops_commerce.item_tax_review.catalog_observed',
    ]
    if container is not None:
        if not isinstance(container, str) or not SAFE_IDENT_RE.fullmatch(container):
            raise ValueError('Valid Docker container name required')
        argv = [docker_bin, 'exec', container, *bench_argv]
    else:
        argv = bench_argv

    result = run(
        argv,
        check=True,
        timeout=float(timeout),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
    )
    parsed = json.loads(result.stdout)
    return validate_observed(parsed)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='party', required=True)

    p_checkout = sub.add_parser('checkout', help='Probe live checkout verifier GET /health')
    p_checkout.add_argument('--host', default='127.0.0.1')
    p_checkout.add_argument('--port', type=int, default=8104)
    p_checkout.add_argument('--scheme', choices=('http', 'https'), default='http')
    p_checkout.add_argument('--token-file', type=Path)
    p_checkout.add_argument('--ca-file', type=Path)
    p_checkout.add_argument('--timeout', type=float, default=4.0)

    p_worker = sub.add_parser('worker', help='Probe worker via production_order.py catalog-observed')
    p_worker.add_argument('--config', required=True, type=Path)
    p_worker.add_argument('--python', type=Path, dest='python_bin')
    p_worker.add_argument('--script', type=Path, dest='script_path')
    p_worker.add_argument('--env-file', type=Path)
    p_worker.add_argument('--timeout', type=float, default=4.5)

    p_erp = sub.add_parser('erp', help='Probe ERP via bench execute catalog_observed')
    p_erp.add_argument('--site', required=True)
    p_erp.add_argument('--container')
    p_erp.add_argument('--bench', default='bench', dest='bench_bin')
    p_erp.add_argument('--docker', default='docker', dest='docker_bin')
    p_erp.add_argument('--timeout', type=float, default=4.5)

    args = parser.parse_args(argv)
    try:
        if args.party == 'checkout':
            observed = probe_checkout(
                host=args.host,
                port=args.port,
                scheme=args.scheme,
                token_file=args.token_file,
                ca_file=args.ca_file,
                timeout=args.timeout,
            )
        elif args.party == 'worker':
            observed = probe_worker(
                config_path=args.config,
                python_bin=args.python_bin,
                script_path=args.script_path,
                env_file=args.env_file,
                timeout=args.timeout,
            )
        else:
            observed = probe_erp(
                site=args.site,
                container=args.container,
                bench_bin=args.bench_bin,
                docker_bin=args.docker_bin,
                timeout=args.timeout,
            )
    except Exception:
        sys.stderr.write(f'Catalog probe ({args.party}) failed\n')
        return 1
    sys.stdout.write(json.dumps(observed, sort_keys=True) + '\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
