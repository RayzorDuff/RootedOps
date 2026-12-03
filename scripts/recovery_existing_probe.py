#!/usr/bin/env python3
"""Run the existing MailFlow/Woo probe in an explicitly pinned offline container.

Used by recovery_application_acceptance with bridge=true. No copied application
logic; probe source is hash-pinned and fed unchanged on stdin. stdout is private.
"""
import argparse
import json
from pathlib import Path
import subprocess
from recovery_orchestrator import Blocked, digest, read


def run(a):
    context = json.loads(a.context)
    if Path('/etc/machine-id').read_text().strip() != context['machine_id']:
        raise Blocked('wrong_probe_target')
    if (a.environment / 'TEST_ENVIRONMENT').read_text().strip() != 'rootedops-full-test':
        raise Blocked('unmarked_probe_target')
    if not json.loads((a.environment / 'receipt.json').read_text())['hostname_suffix'].startswith(('-test', '-recovery')):
        raise Blocked('unmarked_probe_target')
    if digest(a.probe) != a.probe_sha256:
        raise Blocked('existing_probe_changed')
    for family in ('-4', '-6'):
        if json.loads(subprocess.check_output(['ip', family, '-j', 'route', 'show', 'default'])):
            raise Blocked('probe_target_has_default_route')
    data = json.loads(subprocess.check_output(['docker', 'inspect', a.container_id]))[0]
    if data['Id'] != a.container_id or not data['State']['Running']:
        raise Blocked('wrong_probe_container')
    for name in data['NetworkSettings']['Networks']:
        if name != 'none' and not json.loads(subprocess.check_output(['docker', 'network', 'inspect', name]))[0]['Internal']:
            raise Blocked('probe_container_not_offline')
    argv = ['docker', 'exec', '-i']
    if a.app == 'mailflow':
        if a.probe.name != 'mailflow_recovery_probe.mjs':
            raise Blocked('wrong_existing_probe')
        argv += ['-e', 'ROOTEDOPS_TEST_MAILFLOW_PROBE=isolated-test3', a.container_id,
                 'node', '--input-type=module']
    else:
        if a.probe.name != 'dank_wordpress_runtime_acceptance.php':
            raise Blocked('wrong_existing_probe')
        argv += ['--user', 'www-data', '-e', 'ROOTEDOPS_TEST_ACCEPTANCE=test3',
                 '-e', 'DANK_MP_WOO_ENABLED=1', '-e', 'DANK_MP_WOO_CUTOFF=1', a.container_id, 'php']
    with a.probe.open('rb') as source:
        return subprocess.run(argv, stdin=source).returncode


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--app', choices=('mailflow', 'wordpress-commerce'), required=True)
    p.add_argument('--container-id', required=True)
    p.add_argument('--environment', type=Path, required=True)
    p.add_argument('--probe', type=Path, required=True)
    p.add_argument('--probe-sha256', required=True)
    p.add_argument('--context', required=True)
    p.add_argument('--receipt', type=Path, required=True)  # bridge consumes stdout
    return run(p.parse_args())


if __name__ == '__main__':
    raise SystemExit(main())
