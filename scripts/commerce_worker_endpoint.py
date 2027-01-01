#!/usr/bin/env python3
"""Run one commerce worker once when n8n asks (#405, #406).

systemd starts one short-lived process per connection, as for the catalog endpoint. n8n
owns the schedule and shows the result. The worker, its settings, its authorization and its
durable state are the ones the host timer uses, so a run gives the same result either way.

  GET  /v1/health   configuration and authorization state; starts nothing
  POST /v1/run      one bounded run; the body must be empty or {}

Every call needs ``Authorization: Bearer <token>``. ``X-Correlation-Id`` names the n8n
execution in the host journal. Answers: 200 with status idle, ok, attention or off; 409 while
another run holds the worker's lock; 502 when the run failed or took too long; 503 without a
current authorization. Answers hold order numbers and states, never customer data.
"""
import argparse
import fcntl
import hmac
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
COMMERCE = ROOT / 'integrations/commerce'
sys.path[:0] = [str(COMMERCE), str(ROOT / 'scripts')]
from commerce_catalog_endpoint import MAX_BODY, environment_value, serve_connection  # noqa: E402

SERVICES = {
    'notifications': {
        'token': 'COMMERCE_NOTIFICATIONS_TOKEN',
        'policy': 'commerce-notifications.json',
        'settings': ('settings.env',),
        'required': ('COMMERCE_LIVE_MP_DSN', 'WOO_AUTHORIZATION'),
        # Below the unit's RuntimeMaxSec, and the n8n timeout lies between them.
        'seconds': 120,
    },
    # Customer changes waiting in the inbox, delivered to ERPNext one at a time by the existing worker.
    'customer-sync': {
        'token': 'COMMERCE_CUSTOMER_SYNC_TOKEN',
        'policy': 'inbox.json',
        'settings': ('inbox.env', 'erp-worker.env'),
        'required': ('COMMERCE_INBOX_DSN', 'COMMERCE_STAGING_ONLY', 'ERP_AUTHORIZATION'),
        'optional': ('COMMERCE_ERP_LOCAL_TLS',),
        # Start no new delivery after 45 s; one delivery may take 90 s and the final count 15 s.
        'seconds': 150,
    },
}
CUSTOMER_LIMIT, CUSTOMER_START, CUSTOMER_DELIVERY, CUSTOMER_COUNT = 25, 45, 90, 15
QUIET = {'status': {'duplicate', 'sent', 'recorded', 'reconciled_delivered'},
         'completion': {'waiting', 'completed', 'retry', 'off'}, 'review': {'already_completed'}}
MAX_LISTED = 50


def notifications_result(output):
    """Reduce one run's summary to what an operator acts on. An unknown state asks for attention."""
    if output.get('ok') is not True or not isinstance(output.get('dispatched'), list):
        raise ValueError('Unexpected worker output')
    if output.get('busy'):
        return {'status': 'busy'}
    if output.get('enabled') is not True:
        return {'status': 'off', 'detail': 'The notification policy is not enabled'}
    attention, counts = [], {}
    for row in output['dispatched']:
        states = {key: str(row[key]) for key in QUIET if row.get(key) is not None}
        for value in states.values():
            counts[value] = counts.get(value, 0) + 1
        if not states or any(value not in QUIET[key] for key, value in states.items()):
            attention.append({key: str(row[key])[:120] for key in
                              ('order_id', 'milestone', 'status', 'completion', 'review', 'reason') if row.get(key)})
    emails = sum(row.get('email_sent') is True for row in output['dispatched'])
    changed = emails or any(counts.get(name) for name in ('sent', 'recorded', 'reconciled_delivered', 'completed'))
    return {'status': 'attention' if attention else 'ok' if changed else 'idle', 'emails_sent': emails,
            'counts': counts, 'attention_total': len(attention), 'attention': attention[:MAX_LISTED]}


class Endpoint:
    """Routing, authentication and authorization; independent of the socket for tests."""

    def __init__(self, service, credentials_dir, state_dir, run=subprocess.run):
        self.service, self.spec = service, SERVICES[service]
        self.log_name = 'run-' + service
        self.credentials, self.state, self.run = Path(credentials_dir), Path(state_dir), run
        self.settings = {}
        for source in self.spec['settings']:
            for line in (self.credentials / source).read_text().splitlines():
                name, separator, value = line.partition('=')
                if separator and not line.lstrip().startswith('#'):
                    self.settings[name.strip()] = environment_value(value)
        self.token = self.settings.pop(self.spec['token'], '')  # the worker never needs it
        if 'optional' in self.spec:  # files shared with the receiver: pass on only what this worker uses
            allowed = self.spec['required'] + self.spec['optional']
            self.settings = {name: value for name, value in self.settings.items() if name in allowed}

    def problem(self):
        missing = [name for name in self.spec['required'] if not self.settings.get(name)]
        if missing:
            return 'Missing settings: ' + ', '.join(missing)
        from runtime_authorization import require
        try:
            require(self.credentials / 'authorized', self.credentials / self.spec['policy'], (self.service,))
        except (SystemExit, OSError) as exc:
            return str(exc) if isinstance(exc, SystemExit) else 'The policy is missing or unreadable'
        return None

    def handle(self, method, path, headers, body):
        """Return (HTTP status, JSON payload)."""
        if path not in ('/v1/health', '/v1/run'):
            return 404, {'status': 'not_found'}
        presented = headers.get('Authorization') or ''
        if (len(self.token) < 43 or not presented.startswith('Bearer ')
                or not hmac.compare_digest(presented[7:].strip().encode(), self.token.encode())):
            return 401, {'status': 'unauthorized'}
        if (path, method) not in (('/v1/health', 'GET'), ('/v1/run', 'POST')):
            return 405, {'status': 'method_not_allowed'}
        problem = self.problem()
        if path == '/v1/health':
            return 200, {'service': self.service, 'authorized': problem is None, 'problem': problem}
        if len(body) > MAX_BODY or body.strip() not in (b'', b'{}'):
            return 400, {'status': 'bad_request', 'detail': 'A run takes no options'}
        if problem:
            return 503, {'status': 'disabled', 'service': self.service, 'detail': problem}
        from catalog_automation import correlation
        reference = correlation(headers.get('X-Correlation-Id'))
        print(f'{self.log_name} start correlation={reference}', file=sys.stderr)
        result = dict(self.execute(), service=self.service, correlation_id=reference)
        print(f"{self.log_name} {result['status']} correlation={reference}", file=sys.stderr)
        return {'busy': 409, 'error': 502}.get(result['status'], 200), result

    def execute(self):
        try:
            return self.customer_sync() if self.service == 'customer-sync' else self.notifications()
        except subprocess.TimeoutExpired:
            return {'status': 'error', 'error': 'The run took too long and was stopped. The worker checks unfinished '
                                                'work before it repeats anything.'}
        except subprocess.CalledProcessError as exc:
            return {'status': 'error', 'error': f'The worker stopped with exit code {exc.returncode}. '
                                                'The reason is in the host journal.'}
        except (ValueError, IndexError, KeyError, AttributeError, TypeError):
            return {'status': 'error', 'error': 'The worker gave an answer that could not be read'}

    def worker(self, script, *arguments, seconds):
        """Run one worker command and return the JSON of its last line. Its messages stay in the host journal."""
        environment = dict(self.settings, PATH=os.environ.get('PATH', '/usr/bin:/bin'), PYTHONPATH=str(COMMERCE),
                           CREDENTIALS_DIRECTORY=str(self.credentials))
        done = self.run([sys.executable, '-B', str(COMMERCE / script), *arguments], env=environment,
                        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True, timeout=seconds, check=False)
        if done.returncode:
            raise subprocess.CalledProcessError(done.returncode, script)
        return json.loads(done.stdout.strip().splitlines()[-1])

    def notifications(self):
        return notifications_result(self.worker(
            'shipment_notifications.py', 'sync', '--config', str(self.credentials / self.spec['policy']),
            '--ledger', str(self.state / 'ledger.sqlite3'), '--authorization', str(self.credentials / 'authorized'),
            seconds=self.spec['seconds']))

    def customer_sync(self):
        policy = self.credentials / self.spec['policy']
        [site] = json.loads(policy.read_text())['customer_sites']  # exactly one, as the timer names one
        with open(self.state / 'run.lock', 'a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return {'status': 'busy'}
            started, handled = time.monotonic(), 0
            while handled < CUSTOMER_LIMIT and time.monotonic() - started < CUSTOMER_START:
                if self.worker('runtime.py', 'work-customers-once', '--config', str(policy), '--customer-site', site,
                               seconds=CUSTOMER_DELIVERY)['worked'] is not True:
                    break
                handled += 1
            # Counts only. The ERPNext customer link shows which profile needs review.
            states = self.worker('runtime.py', 'status', seconds=CUSTOMER_COUNT)
        waiting = [{'reason': str(reason or 'unknown')[:60], 'count': int(count)}
                   for state, reason, count in states if state == 'dead']
        total = sum(row['count'] for row in waiting)
        return {'status': 'attention' if total else 'ok' if handled else 'idle', 'handled': handled,
                'pending': sum(int(count) for state, _, count in states if state in ('pending', 'leased')),
                'attention_total': total, 'attention': waiting[:MAX_LISTED]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--service', required=True, choices=sorted(SERVICES))
    args = parser.parse_args(argv)
    endpoint = Endpoint(args.service, os.environ['CREDENTIALS_DIRECTORY'], os.environ['STATE_DIRECTORY'])
    with socket.socket(fileno=os.dup(0)) as connection:
        serve_connection(connection, endpoint)
    return 0


if __name__ == '__main__':
    sys.exit(main())
