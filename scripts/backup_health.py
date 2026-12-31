#!/usr/bin/env python3
"""Operational checks around the nightly backup (#394): dependencies, outages and recovery.

Artifact integrity is checked elsewhere. This records whether applications work,
in a private diagnostics directory that survives staging cleanup. It stores
service names, states, codes and URLs without credentials or query strings.
"""
import argparse
import json
import os
from pathlib import Path
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import external_mounts
import recovery_bundle

CLEAN_EXITS = {0, 130, 137, 143}
WORDPRESS = ('rootedpsyche-wordpress', 'dank-wordpress')


def diagnostics():
    path = Path(os.environ['BACKUP_DIAGNOSTICS_RUN'])
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    return path


def record(event, **fields):
    line = dict(time=time.strftime('%Y-%m-%dT%H:%M:%S%z'), event=event, **fields)
    with os.fdopen(os.open(diagnostics() / 'events.jsonl', os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600), 'a') as stream:
        stream.write(json.dumps(line, sort_keys=True) + '\n')


def alert(message):
    print('ALERT: ' + message, file=sys.stderr, flush=True)


def inventory(backup):
    return json.loads((backup / recovery_bundle.MANIFEST).read_text())


def inspect(names):
    return {r['Name'].lstrip('/'): r for r in external_mounts.inspect(names)} if names else {}


def summary(raw):
    state = raw.get('State', {})
    return {'running': bool(state.get('Running')), 'restarting': bool(state.get('Restarting')),
            'health': (state.get('Health') or {}).get('Status'), 'exit_code': state.get('ExitCode', 0),
            'oom_killed': bool(state.get('OOMKilled')),
            'error': external_mounts.classify(1, state['Error']) if state.get('Error') else None,
            'restart_policy': (raw.get('HostConfig', {}).get('RestartPolicy') or {}).get('Name'),
            'restarts': raw.get('RestartCount', 0)}


def outage(state):
    """Why a container is unexpectedly down, or None. A clean `docker stop` is deliberate."""
    if state['restarting']:
        return 'restart-loop'
    if state['running']:
        return 'unhealthy' if state['health'] == 'unhealthy' else None
    if state['restart_policy'] == 'no':
        return None  # one-shot initialization
    if state['error']:
        return 'start-failed-' + state['error']
    if state['oom_killed']:
        return 'out-of-memory'
    if state['exit_code'] not in CLEAN_EXITS:
        return 'exit-%s' % state['exit_code']
    return None


def expected_down():
    return set(os.environ.get('BACKUP_EXPECTED_DOWN_SERVICES', '').replace(',', ' ').split())


def parse_probes(text):
    probes = []
    for item in text.split():
        url, _, codes = item.partition('|')
        if not url.startswith(('http://', 'https://')):
            raise ValueError('BACKUP_HTTP_PROBES entries must be http(s) URLs')
        probes.append((url, {int(c) for c in codes.split(',')} if codes else set(range(200, 400))))
    return probes


def configured_probes(raws):
    probes = parse_probes(os.environ.get('BACKUP_HTTP_PROBES', ''))
    for raw in raws.values():
        service = (raw.get('Config', {}).get('Labels') or {}).get('com.docker.compose.service')
        if service not in WORDPRESS or not raw.get('State', {}).get('Running'):
            continue
        for binding in (raw.get('NetworkSettings', {}).get('Ports') or {}).get('80/tcp') or []:
            if binding.get('HostPort'):
                probes.append(('http://127.0.0.1:%s/' % binding['HostPort'], set(range(200, 400))))
                break
    return probes


def redacted(url):
    parts = urllib.parse.urlsplit(url)
    return urllib.parse.urlunsplit((parts.scheme, parts.hostname or '', parts.path, '', ''))


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def http_status(url):
    try:
        with urllib.request.build_opener(NoRedirect()).open(url, timeout=15) as response:
            return response.status
    except urllib.error.HTTPError as error:
        error.close()
        return error.code
    except (OSError, ValueError):
        return None


def probe_failures(probes):
    failures = {}
    for url, accepted in probes:
        status = http_status(url)
        record('endpoint', url=redacted(url), status=status, ok=status in accepted)
        if status not in accepted:
            failures['endpoint ' + redacted(url)] = 'http-%s' % (status or 'unreachable')
    return failures


def consumer_failures(services, raws):
    """Containers that bind a declared external mount can still read it."""
    failures = {}
    for spec in external_mounts.declarations():
        for row in services:
            raw = raws.get(row['container'])
            if not raw or row['service'] != spec['consumer_service'] or not raw['State'].get('Running'):
                continue
            if any(external_mounts.within(m.get('Source', ''), spec['mountpoint']) for m in raw.get('Mounts', [])):
                try:
                    external_mounts.check_container(spec, row['container'])
                except external_mounts.MountError as error:
                    failures[row['container']] = error.code
    return failures


def preflight(backup):
    manifest = inventory(backup)
    try:
        identity = external_mounts.check_binds(manifest['binds'], remote=True)
    except external_mounts.MountError as error:
        record('mount_failure', phase='preflight', code=error.code, detail=error.detail)
        alert('external mount check failed before the backup: ' + str(error))
        return 1
    record('mounts_ok', phase='preflight', mounts=sorted(identity))
    (diagnostics() / 'mounts.json').write_text(json.dumps(identity))
    services = manifest['services']
    raws = inspect([r['container'] for r in services])
    before = {name: summary(raw) for name, raw in raws.items()}
    (diagnostics() / 'services-before.json').write_text(json.dumps(before, indent=2, sort_keys=True))
    ignored, failures = expected_down(), {}
    for row in services:
        name = row['container']
        reason = outage(before[name])
        if reason and not ({name, row['service']} & ignored):
            failures[name] = reason
        elif not before[name]['running']:
            record('stopped_before_backup', service=name, declared=bool({name, row['service']} & ignored))
    failures.update(consumer_failures([r for r in services if r['container'] not in failures], raws))
    failures.update(probe_failures(configured_probes(raws)))
    for name, reason in sorted(failures.items()):
        record('preexisting_outage', service=name, reason=reason)
        alert('%s is already failing (%s); nothing was stopped. Repair it, or declare deliberate downtime '
              'in BACKUP_EXPECTED_DOWN_SERVICES' % (name, reason))
    return 1 if failures else 0


def confirm(backup, phase):
    identity = json.loads((diagnostics() / 'mounts.json').read_text())
    try:
        external_mounts.confirm_binds(inventory(backup)['binds'], identity)
    except external_mounts.MountError as error:
        record('mount_failure', phase=phase, code=error.code, detail=error.detail)
        alert('external mount check failed %s: %s' % (phase, error))
        return 1
    return 0


def wait_ready(rows, timeout, stability):
    """Running, healthy where a healthcheck exists, and still so a little later."""
    deadline = time.time() + timeout
    names = [r['container'] for r in rows]
    while True:
        raws = inspect(names)
        states = {n: summary(raws[n]) for n in names}
        waiting = {n: ('restart-loop' if s['restarting'] else 'not-running' if not s['running'] else 'health-' + s['health'])
                   for n, s in states.items()
                   if s['restarting'] or not s['running'] or s['health'] not in (None, 'healthy')}
        if not waiting:
            if not stability or not names:
                return {}, raws
            time.sleep(stability)
            later = inspect(names)
            for name in names:
                after = summary(later[name])
                if not after['running'] or after['restarts'] != states[name]['restarts'] or after['health'] == 'unhealthy':
                    waiting[name] = 'exited-after-start'
            return waiting, later
        if time.time() >= deadline:
            return waiting, raws
        time.sleep(min(2, max(0.1, deadline - time.time())))


def verified_marker():
    return diagnostics() / 'recovery-verified'


def verify(backup, containers, endpoints, final=False):
    if final:
        verified_marker().unlink(missing_ok=True)
    timeout = float(os.environ.get('BACKUP_READINESS_SECONDS') or 300)
    stability = float(os.environ.get('BACKUP_STABILITY_SECONDS') or 10)
    rows = inventory(backup)['services']
    services = [r for r in rows if r['running'] and (containers is None or r['container'] in containers)]
    # Separately quiesced services (Minecraft) are not part of the recovery inventory.
    known = {r['container'] for r in rows}
    services += [{'container': n, 'service': n, 'running': True} for n in containers or [] if n not in known]
    ignored = expected_down()
    services = [r for r in services if not ({r['container'], r['service']} & ignored)]
    deadline = time.time() + timeout
    failures, raws = wait_ready(services, timeout, stability)
    failures.update(consumer_failures([r for r in services if r['container'] not in failures], raws))
    if endpoints:
        probes = configured_probes(raws)
        while True:
            broken = probe_failures(probes)
            if not broken or time.time() >= deadline:
                break
            time.sleep(min(5, max(0.1, deadline - time.time())))
        failures.update(broken)
    record('verify', services=len(services), endpoints=endpoints, failures=failures)
    for name, reason in sorted(failures.items()):
        alert('%s did not recover (%s). See docs/operations/backup-and-recovery.md#failure-handling-and-rollback'
              % (name, reason))
    if final and not failures:
        verified_marker().touch(mode=0o600)
    return 1 if failures else 0


def assess(backup):
    """Previously running services that are not working now, and why the check is incomplete."""
    residual, incomplete = {}, []
    try:
        services = inventory(backup)['services']
        raws = inspect([r['container'] for r in services])
        ignored = expected_down()
        for row in services:
            state = summary(raws[row['container']])
            if row['running'] and not ({row['container'], row['service']} & ignored):
                reason = outage(state) or (None if state['running'] else 'not-running')
                if not reason and state['health'] not in (None, 'healthy'):
                    reason = 'health-' + state['health']
                if reason:
                    residual[row['container']] = reason
        (diagnostics() / 'services-after.json').write_text(json.dumps(
            {n: summary(r) for n, r in raws.items()}, indent=2, sort_keys=True))
    except (OSError, ValueError, KeyError, external_mounts.MountError) as error:
        record('report_incomplete', reason=type(error).__name__)
        incomplete.append('service states could not be read')
    if not verified_marker().is_file():
        incomplete.append('final recovery verification did not pass')
    return residual, incomplete


def gate(backup):
    """Last check before the snapshot is published or older ones are pruned."""
    residual, incomplete = assess(backup)
    for name, reason in sorted(residual.items()):
        alert('residual outage: %s (%s)' % (name, reason))
    for reason in incomplete:
        alert('recovery is unproven: ' + reason)
    record('gate', residual=residual, incomplete=incomplete)
    return 1 if residual or incomplete else 0


def report(backup, status, not_a_backup=False):
    """Final durable status. Success needs a zero exit, verified recovery and no outage."""
    residual, incomplete = assess(backup)
    success = status == 0 and not (not_a_backup or residual or incomplete)
    if not not_a_backup:
        for name, reason in sorted(residual.items()):
            alert('residual outage: %s (%s)' % (name, reason))
    outcome = 'success' if success else 'not-a-backup' if not_a_backup and status == 0 else 'failed'
    (diagnostics() / 'status.json').write_text(json.dumps(
        {'exit_status': status, 'success': success, 'outcome': outcome, 'residual_outages': residual,
         'incomplete': incomplete, 'finished': time.strftime('%Y-%m-%dT%H:%M:%S%z')}, indent=2) + '\n')
    return 0 if success or status or not_a_backup else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('preflight', 'confirm', 'verify', 'gate', 'report'))
    parser.add_argument('backup', type=Path)
    parser.add_argument('--phase', default='during the backup')
    parser.add_argument('--status', type=int, default=0)
    parser.add_argument('--endpoints', action='store_true')
    parser.add_argument('--final', action='store_true')
    parser.add_argument('--not-a-backup', action='store_true')
    parser.add_argument('--containers', nargs='*')
    args = parser.parse_args()
    try:
        if args.action == 'preflight':
            return preflight(args.backup)
        if args.action == 'confirm':
            return confirm(args.backup, args.phase)
        if args.action == 'verify':
            return verify(args.backup, args.containers, args.endpoints, args.final)
        if args.action == 'gate':
            return gate(args.backup)
        return report(args.backup, args.status, args.not_a_backup)
    except (OSError, ValueError, KeyError, external_mounts.MountError) as error:
        record('check_error', action=args.action, reason=type(error).__name__)
        alert('backup %s check could not complete: %s' % (args.action, type(error).__name__))
        return 1


if __name__ == '__main__':
    sys.exit(main())
