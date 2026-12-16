"""One private participant per runtime, behind an authenticated TLS ingress."""
from datetime import datetime, timezone
import fcntl
import hmac
import json
import os
from pathlib import Path
import re
import ssl
import subprocess
import sys
import tempfile
from wsgiref.simple_server import make_server

from commerce_catalog_tax import apply_woo_change, read_woo
from commerce_catalog_reconcile import PARTIES, collect, policy_digest, prepare, private_json, require


def publish(path, data):
    """Replace a private configuration on the same filesystem, durably."""
    raw = json.dumps(data, sort_keys=True).encode()
    require(len(raw) <= 2_000_000)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    try:
        os.replace(stream.name, path)
        fd = os.open(path.parent, os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        Path(stream.name).unlink(missing_ok=True)


class Participant:
    def __init__(self, config):
        self.party = config['party']
        self.runtime = Path(config['runtime'])
        self.state = Path(config['state'])
        self.source = config['source']
        self.probe = config['probe']
        require(isinstance(self.probe, list) and self.probe and Path(self.probe[0]).is_absolute())
        self.key = ('commerce_' if self.party == 'erp' else '') + 'channel_tax_policy'
        require(self.party in PARTIES and not self.state.stat().st_mode & 0o077)
        require(self.runtime.is_absolute() and self.runtime.stat().st_uid == os.geteuid())

    def validate(self, packet, base, action):
        day = datetime.now(timezone.utc).date().isoformat()
        expected, _, changes, _ = prepare(base, collect(self.source, {}), day)
        require(action in ('stage', 'project') or not changes)
        require(self.source['site_key'] == base['site_key'])
        require(packet == dict(expected, job=policy_digest(expected), previous=policy_digest(base)))
        require(policy_digest({k: v for k, v in packet.items() if k not in ('job', 'previous')}) == packet['job'])

        return changes

    def execute(self, action, body):
        job = body['job']
        require(re.fullmatch('[a-f0-9]{64}', job))
        path = self.state / (job + '.json')
        with (self.state / 'lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            pending = self.state / 'pending.json'
            current = private_json(self.runtime)
            history = current.get(self.key + '_history', {})
            if action == 'recover':
                return self._recover(body, current, history, pending)
            if pending.exists():
                require(private_json(pending)['job'] == job)
            if action == 'stage' and not path.exists():
                current_digest = policy_digest(current[self.key])
                # Reject stale policy base; live authoritative validation permits legitimate disable->re-enable.
                require(body.get('previous') == current_digest)
                if body.get('digest') in history:
                    require(history[body['digest']] == body.get('policy'))
                self.validate(body, current[self.key], action)
                prior = {
                    'has_catalog_job': 'catalog_job' in current,
                    'catalog_job': current.get('catalog_job'),
                    'has_catalog_active': 'catalog_active' in current,
                    'catalog_active': current.get('catalog_active'),
                }
                if self.party == 'checkout':
                    prior['has_mappings'] = 'mappings' in current
                    prior['mappings'] = current.get('mappings')
                publish(pending, dict(job=job))
                publish(path, dict(packet=body, before=policy_digest(current), prior=prior))
            record = private_json(path)
            packet = record['packet']
            previous = packet['previous']
            require(job == packet['job'])
            if action == 'stage':
                require(body == packet)
            elif action == 'project':
                require(self.party == 'woo' and set(body) == {'job', 'change'})
            elif action == 'activate':
                require(body == dict(job=job, previous=previous))
            else:
                require(action == 'observed' and body == dict(job=job))
            active = current.get('catalog_job') == job
            if not active:
                require(record['before'] == policy_digest(current))
                require(previous == policy_digest(current[self.key]))
                if packet['digest'] in history:
                    require(history[packet['digest']] == packet['policy'])
            base = history[previous] if active else current[self.key]
            changes = self.validate(packet, base, action)
            if action == 'project':
                change = body['change']
                require(not active and change in changes.values())
                def draft(parent, item):
                    row = read_woo(self.source, parent, item)
                    require(row['status'] == 'draft')
                    return row

                apply_woo_change(change, draft,
                                 lambda p, i, data: read_woo(self.source, p, i, body=data))
                return dict(verified=job)
            if action == 'stage':
                return dict(staged=job, compatible=True, retained=previous)
            if action == 'activate' and not active:
                require(previous not in history or history[previous] == base)
                candidate = dict(current, catalog_job=job, catalog_active=packet['active'])
                candidate[self.key + '_history'] = {**history, previous: base}
                candidate[self.key] = packet['policy']
                if self.party == 'checkout':
                    candidate['mappings'] = packet['active']
                if self.party == 'woo':
                    require(current['policy_sha256'] == previous and current['site_key'] == base['site_key'])
                    candidate['policy_sha256'] = packet['digest']
                require(policy_digest(private_json(self.runtime)) == record['before'])
                publish(self.runtime, candidate)
            live = private_json(self.runtime)
            require(live['catalog_job'] == job and live[self.key + '_history'][previous] == base)
            digest = policy_digest(live[self.key])
            mappings = live['mappings' if self.party == 'checkout' else 'catalog_active']
            require(digest == packet['digest'] and mappings == packet['active'])
            if self.party == 'woo':
                require(live['policy_sha256'] == digest and live['site_key'] == base['site_key'])
            if action == 'activate':
                return dict(active=job)
            # Fixed local command only. No request data is passed to the process.
            result = subprocess.run(self.probe, check=True, timeout=5, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            observed = json.loads(result.stdout)
            require(observed['catalog_job'] == job and observed['policy_sha256'] == digest)
            require(policy_digest(observed['catalog_active']) == policy_digest(mappings))
            pending.unlink(missing_ok=True)
            return dict(job=job, party=self.party, digest=observed['policy_sha256'],
                        active_sha256=policy_digest(observed['catalog_active']))

    def _recover(self, body, current, history, pending):
        """Clear an interrupted staged job or perform an authorized rollback to previous."""
        job = body['job']
        previous = body.get('previous', '')
        require(re.fullmatch('[a-f0-9]{64}', previous))
        rollback = body.get('rollback', False) is True
        if pending.exists():
            require(private_json(pending)['job'] == job)
        record_path = self.state / (job + '.json')
        is_active = current.get('catalog_job') == job
        if not is_active:
            pending.unlink(missing_ok=True)
            record_path.unlink(missing_ok=True)
            return dict(recovered=job, active_digest=policy_digest(current[self.key]), rolled_back=False)
        require(rollback and previous in history)
        prior_policy = history[previous]
        require(policy_digest(prior_policy) == previous)
        prior = private_json(record_path).get('prior') if record_path.exists() else None
        restored = dict(current)
        restored[self.key] = prior_policy
        if isinstance(prior, dict):
            for field in ('catalog_job', 'catalog_active'):
                if prior.get('has_' + field):
                    restored[field] = prior[field]
                else:
                    restored.pop(field, None)
            if self.party == 'checkout':
                if prior.get('has_mappings'):
                    restored['mappings'] = prior['mappings']
                else:
                    restored.pop('mappings', None)
        else:
            restored.pop('catalog_job', None)
            restored.pop('catalog_active', None)
        if self.party == 'woo':
            restored['policy_sha256'] = previous
        publish(self.runtime, restored)
        pending.unlink(missing_ok=True)
        record_path.unlink(missing_ok=True)
        return dict(recovered=job, active_digest=previous, rolled_back=True)


def application(config):
    adapter = Participant(config)
    auth = config['authorization'].encode()
    require(len(auth) >= 40)

    def handle(env, respond):
        status, result = '404 Not Found', {}
        if hmac.compare_digest(env.get('HTTP_AUTHORIZATION', '').encode(), auth):
            try:
                route = env['PATH_INFO']
                if env['REQUEST_METHOD'] == 'GET' and re.fullmatch('/catalog/v1/observed/[a-f0-9]{64}', route):
                    result = adapter.execute('observed', dict(job=route.split('/')[-1]))
                else:
                    require(env['REQUEST_METHOD'] == 'POST' and route in (
                        '/catalog/v1/stage', '/catalog/v1/activate', '/catalog/v1/project', '/catalog/v1/recover'))
                    size = int(env['CONTENT_LENGTH'])
                    require(0 < size <= 1_048_576)
                    result = adapter.execute(route.split('/')[-1], json.loads(env['wsgi.input'].read(size)))
                status = '200 OK'
            except Exception:
                status, result = '409 Conflict', dict(error='catalog_unavailable')
        respond(status, [('Content-Type', 'application/json'), ('Cache-Control', 'no-store')])
        return [json.dumps(result).encode()]
    return handle


def build_server(settings):
    bind = settings.get('bind', '127.0.0.1')
    use_tls = bool(settings.get('tls_cert') or settings.get('tls_key'))
    if use_tls:
        require(bool(settings.get('tls_cert')) and bool(settings.get('tls_key')))
    else:
        require(bind in ('127.0.0.1', '::1'))
    server = make_server(bind, settings['port'], application(settings))
    if use_tls:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(certfile=settings['tls_cert'], keyfile=settings['tls_key'])
        if settings.get('tls_client_ca'):
            context.verify_mode = ssl.CERT_REQUIRED
            context.load_verify_locations(cafile=settings['tls_client_ca'])
        server.socket = context.wrap_socket(server.socket, server_side=True)
    return server


if __name__ == '__main__':
    os.umask(0o077)
    settings = private_json(sys.argv[1])
    with build_server(settings) as server:
        server.serve_forever()
