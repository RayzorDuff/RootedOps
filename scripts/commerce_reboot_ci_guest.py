#!/usr/bin/env python3
"""Synthetic commerce host inside the disposable machine of commerce_reboot_ci.py. Never for a real host.

`setup` installs the repository's own units, activates components with the documented commands, and replaces only what
the workers execute (through systemd overrides). `work` is that replacement: it completes queued operations from the
synthetic database and appends each to a file outside the database, which stands for the payment processor, the
warehouse, the mail server and the carrier. One operation in that file twice is a duplicate.
"""
import argparse
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import sys
import time

HOME = Path('/home/dankmushrooms')
REPO, MP, EFFECTS = HOME / 'RootedOps', HOME / 'mushroomprocess', Path('/var/lib/commerce-fixture')
RUN, ETC, SYSTEMD, PYTHON = Path('/run/rootedops'), Path('/etc/rootedops'), Path('/etc/systemd/system'), REPO / '.commerce-venv/bin/python'
DSN = 'postgresql://postgres:synthetic@127.0.0.1:5432/mushroomprocess_bridge'
WORKERS = {'rootedops-order-admission': 'financial', 'rootedops-stock-publisher': 'inventory', 'rootedops-commerce-notifications': 'notification',
           'dank-usps-label@': 'carrier-label', 'dank-usps-tracking@': 'carrier-tracking', 'rootedops-woo-scheduler': 'scheduler',
           'rootedops-postage-reconciliation': 'postage'}
DAEMONS = {'rootedops-checkout-tax': 8102, 'rootedops-order-operator': 8103}
ENV = dict(
    COMMERCE_LIVE_INBOX_DSN=DSN, COMMERCE_LIVE_MP_DSN=DSN, COMMERCE_OPERATOR_INBOX_DSN=DSN, COMMERCE_OPERATOR_MP_DSN=DSN, COMMERCE_STOCK_MP_DSN=DSN,
    COMMERCE_CATALOG_MP_DSN=DSN, MP_SHIPPING_DATABASE_URL=DSN, MP_SHIPPING_USPS_ENVIRONMENT='production',
    COMMERCE_LIVE_WEBHOOK_SECRET='w' * 40, COMMERCE_ORDER_OPERATOR_TOKEN='o' * 50, ERP_AUTHORIZATION='token synthetic:synthetic',
    WOO_AUTHORIZATION='Basic c3ludGhldGljOnN5bnRoZXRpYw==', COMMERCE_WOO_FULFILLMENT_AUTHORIZATION='Basic d3BfYXBwX3VzZXI6d3BfYXBwX3Bhc3M=',
    COMMERCE_CAPTURE_EVIDENCE_KEY='c' * 40, COMMERCE_CHANNEL_TAX_EVIDENCE_KEY='t' * 40, COMMERCE_CHECKOUT_TAX_TOKEN='x' * 48,
    COMMERCE_CHECKOUT_TAX_EVIDENCE_KEY='e' * 40, CLOVER_LIVE_MERCHANT_ID='SYNTHETICMERCHANT', CLOVER_LIVE_PRIVATE_KEY='k' * 40,
    COMMERCE_CATALOG_ERP_ORIGIN='https://erp.example.test', COMMERCE_CATALOG_WOO_ORIGIN='https://shop.example.test',
    COMMERCE_CATALOG_ERP_READ_AUTHORIZATION='token reader:synthetic', COMMERCE_CATALOG_REQUESTS_TOKEN='6' * 48, COMMERCE_CATALOG_METADATA_TOKEN='7' * 48,
    COMMERCE_TAX_METADATA_TOKEN='8' * 48, COMMERCE_TAX_METADATA_URL='http://127.0.0.1:8106',
    COMMERCE_CATALOG_PARTICIPANT_ERP_TOKEN='1' * 48, COMMERCE_CATALOG_PARTICIPANT_WORKER_TOKEN='2' * 48, COMMERCE_CATALOG_PARTICIPANT_WOO_TOKEN='3' * 48,
    COMMERCE_CATALOG_PARTICIPANT_CHECKOUT_TOKEN='4' * 48, COMMERCE_CATALOG_PARTICIPANT_TOKEN='5' * 48)
ORDER = dict(automation_enabled=True, automatic_capture=True, channel_tax_policy=dict(enabled=True, policy_id='tax', prepayment_required=True),
             routine_order_policy=dict(enabled=True, policy_id='ordinary', tax_policy_id='tax'), mappings={'1': {}})
ROLES = ('operator', 'worker', 'checkout-tax', 'notifications', 'stock', 'catalog-requests', 'catalog-metadata', 'tax-metadata')


def sh(*argv, **options):
    return subprocess.run([str(a) for a in argv], check=True, text=True, **options)


def private(path, text):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o600)


def connect():
    """Through the setting that the running unit received, so a missing or wrong projection fails here."""
    import psycopg
    text = ''.join(f'{k}={v}\n' for k, v in os.environ.items())
    for path in Path(os.environ.get('CREDENTIALS_DIRECTORY') or '/nonexistent').glob('*.env'):
        text += path.read_text()
    found = re.search(r'^(?:COMMERCE_LIVE_MP_DSN|COMMERCE_STOCK_MP_DSN|MP_SHIPPING_DATABASE_URL|FIXTURE_DSN)=(.+)$', text, re.M)
    return psycopg.connect(found[1].strip('\'"'), connect_timeout=5)


def work(kind):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)  # like the workers' transactions: a shutdown does not split one operation
    with connect() as db:
        for (key,) in db.execute('SELECT key FROM queue WHERE kind=%s AND NOT done ORDER BY key', (kind,)).fetchall():
            time.sleep(0.3)  # a second copy running at the same time would complete this operation too
            with (EFFECTS / 'effects.log').open('a') as log:
                log.write(f'{kind} {key}\n')
                log.flush()
                os.fsync(log.fileno())
            db.execute('UPDATE queue SET done=true WHERE kind=%s AND key=%s', (kind, key))
            db.commit()


def listen(port):
    class Answer(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'ok')
    HTTPServer(('127.0.0.1', port), Answer).serve_forever()


def endpoint():
    with socket.socket(fileno=0) as peer:
        peer.recv(4096)
        peer.sendall(b'HTTP/1.0 200 OK\r\nContent-Length: 2\r\n\r\nok')


def authorize(projection, config):
    """Stands in for commerce_stock_publish_local.py --authorize: same text, without a WordPress to compare with."""
    import psycopg
    sys.path.insert(0, str(REPO / 'integrations/commerce'))
    from isolated_target import database_identity
    sha = lambda p: hashlib.sha256(Path(p).read_bytes()).hexdigest()  # noqa: E731
    dsn = re.search(r'_MP_DSN=(.+)', Path(projection).read_text())[1].strip('\'"')
    with psycopg.connect(dsn, connect_timeout=5) as db:
        target = hashlib.sha256(json.dumps(database_identity(db), sort_keys=True).encode()).hexdigest()
    print(json.dumps(dict(authorization=f'stock:{sha(config)}\nprojection:{sha(projection)}\ntarget:{target}\n', target=target)))


def override(unit, text):
    folder = SYSTEMD / (unit + '.d')
    folder.mkdir(exist_ok=True)
    (folder / 'fixture.conf').write_text(text)


def deploy(*argv):
    result = subprocess.run([str(a) for a in (PYTHON, '-B', REPO / 'scripts/deploy_commerce_release_b.py', '--runtime-root', REPO, *argv)], text=True, capture_output=True)
    if result.returncode:
        sys.exit(f'{argv[0]} failed: {result.stdout[-2500:]}{result.stderr[-1500:]}')


def activate():
    """The documented one-time activation of every component that production runs."""
    deploy('install', '--in-place-upgrade', '--dotenv', REPO / '.env', '--roles', *ROLES)
    sh(sys.executable, REPO / 'scripts/commerce_shipping_worker_env.py', REPO / '.env', RUN / 'mp-shipping.env')
    for name in ('commerce-order.json', 'commerce-checkout-tax.json'):
        private(RUN / name, json.dumps(ORDER))
    policies = {'admission': RUN / 'commerce-order.json', 'checkout-tax': RUN / 'commerce-checkout-tax.json', 'notifications': ETC / 'commerce-notifications.json',
                'stock': ETC / 'commerce-stock.json', 'catalog-requests': RUN / 'commerce-catalog-requests.env',
                'catalog-metadata': RUN / 'commerce-catalog-metadata.env', 'tax-metadata': RUN / 'commerce-tax-metadata.env'}
    for component, policy in policies.items():
        deploy('activate', '--component', component, '--config', policy, '--confirm-policy-sha256', hashlib.sha256(policy.read_bytes()).hexdigest())
    for marker in ('commerce-order-operator-authorized', 'usps-production-authorized', 'usps-tracking-production-authorized'):
        private(RUN / marker, '')


def database():
    sh('docker', 'pull', '-q', 'postgres:16', stdout=subprocess.DEVNULL)
    sh('docker', 'run', '-d', '--name', 'mushroomprocess-bridge-postgres', '--restart', 'unless-stopped', '-p', '127.0.0.1:5432:5432', '-v', 'pg:/var/lib/postgresql/data',
       '-e', 'POSTGRES_PASSWORD=synthetic', '-e', 'POSTGRES_DB=mushroomprocess_bridge', 'postgres:16', stdout=subprocess.DEVNULL)
    ready()
    sql('CREATE TABLE queue(kind text, key text, done boolean NOT NULL DEFAULT false, PRIMARY KEY(kind, key))')


def ready():
    for _ in range(60):
        if not subprocess.run(['docker', 'exec', 'mushroomprocess-bridge-postgres', 'psql', '-h', '127.0.0.1', '-U', 'postgres', '-d', 'mushroomprocess_bridge', '-c', 'SELECT 1'],
                              env=dict(os.environ, PGPASSWORD='synthetic'), capture_output=True).returncode:
            return
        time.sleep(1)
    sys.exit('The synthetic database did not start')


def sql(text):
    return sh('docker', 'exec', 'mushroomprocess-bridge-postgres', 'psql', '-U', 'postgres', '-d', 'mushroomprocess_bridge', '-v', 'ON_ERROR_STOP=1', '-Atc', text,
              capture_output=True).stdout


def setup():
    EFFECTS.mkdir(exist_ok=True)
    EFFECTS.chmod(0o777)
    (EFFECTS / 'effects.log').touch()
    (EFFECTS / 'effects.log').chmod(0o666)
    sh('python3', '-m', 'venv', REPO / '.commerce-venv')
    sh(PYTHON, '-m', 'pip', 'install', '-q', 'psycopg[binary]==3.3.6')
    (MP / 'integrations/shipping').mkdir(parents=True, exist_ok=True)
    sh('cp', '-a', REPO / '.commerce-venv', MP / '.shipping-venv')
    fixture = Path('/usr/local/lib/commerce-fixture.py')
    fixture.write_text(Path(__file__).read_text())
    (REPO / 'scripts/commerce_stock_publish_local.py').write_text(
        f'import subprocess, sys\nsys.exit(subprocess.call([sys.executable, "-B", "{fixture}", "authorize", sys.argv[2], sys.argv[4]]))\n')
    private(REPO / '.env', ''.join(f'{k}={v}\n' for k, v in ENV.items()))
    for name, text in {'notifications': '{"enabled": true}', 'stock': '{"catalog_mode": "dynamic_reviewed"}', 'order-operator': '{"enabled": true}'}.items():
        private(ETC / f'commerce-{name}.json', text)
    ETC.chmod(0o755)
    sh('chown', '-R', 'dankmushrooms:', HOME)
    database()
    # As in production, the operator unit was there before this installer, which therefore leaves it alone.
    sh('install', '-m', '0644', REPO / 'config/systemd/rootedops-order-operator.service', SYSTEMD)
    deploy('install', '--in-place-upgrade', '--dotenv', REPO / '.env', '--roles', *ROLES)
    for name in ('label', 'tracking'):
        for kind in ('service', 'timer'):
            sh('install', '-m', '0644', REPO / f'config/systemd/dank-usps-{name}@.{kind}', SYSTEMD)
    for base, kind in WORKERS.items():
        python = MP / '.shipping-venv/bin/python' if base.startswith('dank') else PYTHON
        override(base + '.service', f'[Service]\nEnvironment=FIXTURE_DSN={DSN}\nReadWritePaths={EFFECTS}\nExecStart=\nExecStart={python} -B {fixture} work {kind}\n')
        override(base + '.timer', '[Timer]\nOnActiveSec=2s\nOnUnitInactiveSec=4s\nAccuracySec=1s\n')
    for base, port in DAEMONS.items():
        override(base + '.service', f'[Service]\nExecStart=\nExecStart={PYTHON} -B {fixture} listen {port}\n')
    for name in ('requests', 'metadata'):
        override(f'rootedops-catalog-{name}@.service', f'[Service]\nExecStart=\nExecStart={PYTHON} -B {fixture} endpoint\n')
    override('rootedops-tax-metadata@.service', f'[Service]\nExecStart=\nExecStart={PYTHON} -B {fixture} endpoint\n')
    sh('systemctl', 'daemon-reload')
    activate()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['setup', 'activate', 'database', 'ready', 'work', 'listen', 'endpoint', 'authorize'])
    parser.add_argument('values', nargs='*')
    args = parser.parse_args()
    values = [int(v) if v.isdigit() else v for v in args.values]
    globals()[args.command](*values)
