#!/usr/bin/env python3
"""Target-side phase worker. JSON protocol only; diagnostics stay owner-only."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import traceback

from recovery_orchestrator import (Blocked, PHASES, active, digest, locked, now,
    private_dir, process_identity, read, repository_seal, seal, write)


OWNERS = Path('/var/lib/rootedops-recovery-owners')


def machine_id():
    return Path('/etc/machine-id').read_text().strip()


def capture(argv):
    p = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True)
    if p.returncode:
        raise Blocked('missing_prerequisite')
    return p.stdout


def input_files(backup):
    paths = []
    for line in (backup / 'SHA256SUMS').read_text().splitlines():
        import re
        m = re.fullmatch(r'([0-9a-fA-F]{64}) [ *](.+)', line)
        if not m:
            raise Blocked('invalid_source_metadata')
        p = (backup / m[2]).resolve()
        if not p.is_relative_to(backup.resolve()) or not p.is_file():
            raise Blocked('invalid_source_metadata')
        paths.append((p, m[1].lower()))
    if not paths or len({str(p) for p, _ in paths}) != len(paths):
        raise Blocked('invalid_source_metadata')
    return paths


def input_stats(backup):
    return {str(p.relative_to(backup)): [p.stat().st_size, p.stat().st_mtime_ns]
            for p, _ in input_files(backup)}


def verify_inputs(backup):
    for p, expected in input_files(backup):
        if digest(p) != expected:
            raise Blocked('source_checksum_changed')


def probe(c, source, run):
    if machine_id() != c['machine_id']:
        raise Blocked('wrong_target_identity')
    if repository_seal(c['repository']) != source:
        raise Blocked('repository_changed')
    output, backup = Path(c['environment']), Path(c['backup'])
    if (output / 'TEST_ENVIRONMENT').read_text().strip() != 'rootedops-full-test':
        raise Blocked('target_not_marked_isolated')
    config = json.loads((output / 'receipt.json').read_text())
    suffix = config.get('hostname_suffix', '')
    if not suffix.startswith(('-test', '-recovery')):
        raise Blocked('target_not_marked_isolated')
    for family in ('-4', '-6'):
        if json.loads(capture(['ip', family, '-j', 'route', 'show', 'default'])):
            raise Blocked('target_has_default_route')
    if not os.statvfs(backup).f_flag & os.ST_RDONLY:
        raise Blocked('recovery_inputs_not_read_only')
    # Use the existing inventory filename contract rather than inventing another.
    from recovery_bundle import MANIFEST
    if digest(backup / 'SHA256SUMS') != c['manifest_sha256'] or digest(backup / MANIFEST) != c['inventory_sha256']:
        raise Blocked('source_checksum_changed')
    if (run / 'input-stats.json').exists() and read(run / 'input-stats.json') != input_stats(backup):
        raise Blocked('source_checksum_changed')
    disk = shutil.disk_usage(output).free
    memory = int(next(x.split()[1] for x in Path('/proc/meminfo').read_text().splitlines()
                      if x.startswith('MemAvailable:'))) * 1024
    if disk < c.get('min_free_bytes', 20 * 1024**3) or memory < c.get('min_available_memory', 512 * 1024**2):
        raise Blocked('insufficient_resources')
    # Existing generated network/port/image policies are independently validated.
    from host_recovery import projects
    import yaml
    for _, path, _ in projects(output):
        cfg = yaml.safe_load(path.read_text())
        if not cfg.get('networks') or any(n.get('internal') is not True or n.get('external')
                                          for n in cfg['networks'].values()):
            raise Blocked('isolation_changed')
        if any(s.get('container_name') for s in cfg['services'].values()) or any(
            not str(p).startswith('127.0.0.1:') for s in cfg['services'].values() for p in s.get('ports', [])):
            raise Blocked('isolation_changed')
    # Verify actual attached networks too; generated YAML alone is insufficient.
    ids = capture(['docker', 'ps', '-aq']).split()
    for cid in ids:
        container = json.loads(capture(['docker', 'inspect', cid]))[0]
        for bindings in container.get('NetworkSettings', {}).get('Ports', {}).values():
            if any(b.get('HostIp') not in ('127.0.0.1', '::1') for b in bindings or []):
                raise Blocked('isolation_changed')
        for name in container.get('NetworkSettings', {}).get('Networks', {}):
            if name == 'none':
                continue
            network = json.loads(capture(['docker', 'network', 'inspect', name]))[0]
            if network.get('Internal') is not True:
                raise Blocked('isolation_changed')
    return {'free_disk_bytes': disk, 'available_memory_bytes': memory}


def command(argv, diagnostic):
    # No command or raw exception is forwarded to the controller/status output.
    with diagnostic.open('ab') as log:
        p = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=log, stderr=log)
    if p.returncode in (-9, 137):
        raise Blocked('resource_exhaustion')
    return p.returncode


def run_checks(c, phase, directory, diagnostic, request=None):
    checks = c.get(phase + '_checks', [])
    verified = 0
    scopes = []
    for i, check in enumerate(checks):
        report = directory / f'check-{i}.json'
        if report.exists():
            raise Blocked('evidence_already_exists')
        script = Path(c['repository']) / check['script']
        interpreter = '/usr/bin/python3' if script.suffix == '.py' else '/bin/bash'
        args = list(check.get('args', []))
        if script.name == 'recovery_application_acceptance.py':
            if request is None:
                raise Blocked('adapter_context_required')
            args += ['--context', json.dumps({'run_id': request['run_id'], 'candidate': c['id'],
                      'machine_id': c['machine_id'], 'source_revision': request['source']['revision'],
                      'plan_seal': request['plan_seal'], 'phase': phase})]
        code = command([interpreter, str(script), *args, '--receipt', str(report)], diagnostic)
        if code == 75 and phase == 'readiness':
            raise Blocked('service_starting')
        if code:
            raise Blocked('application_check_failed')
        value = read(report)
        if value.get('status') != 'passed' or type(value.get('checks')) is not int or value['checks'] < 1:
            raise Blocked('application_receipt_invalid')
        verified += value['checks']
        scopes.append(value.get('scope', 'Reviewed adapter-defined acceptance only'))
    return {'checks': verified, 'scopes': scopes}


def perform(request, directory, run, diagnostic):
    c, phase = request['candidate'], request['phase']
    output, backup, repo = Path(c['environment']), Path(c['backup']), Path(c['repository'])
    resources = probe(c, request['source'], run)
    full = ['/usr/bin/python3', str(repo / 'scripts/full_restore.py'), str(output), str(backup)]
    if phase == 'identity':
        return {'resources': resources}
    if phase == 'inputs':
        verify_inputs(backup)
        from recovery_bundle import validate_bundle
        validate_bundle(backup)
        write(run / 'input-stats.json', input_stats(backup), exclusive=True)
    elif phase == 'clean':
        if (output / 'RESTORE_STARTED').exists() or capture(['docker', 'ps', '-aq']).strip() or capture(['docker', 'volume', 'ls', '-q']).strip():
            raise Blocked('unsafe_partially_restored_target')
    elif phase == 'images':
        if command(full + ['--prepare-images', '--offline-image-cache'], diagnostic):
            raise Blocked('image_preparation_failed')
        from recovery_bundle import verify_images
        verify_images(output, backup)
    elif phase == 'preflight':
        if command(full + ['--source-site', c['source_site'], '--check-only'], diagnostic):
            raise Blocked('restore_prerequisite_failed')
    elif phase == 'restore':
        if (output / 'RESTORE_STARTED').exists():
            raise Blocked('unsafe_partially_restored_target')
        if command(full + ['--source-site', c['source_site']], diagnostic):
            raise Blocked('restore_failed_preserve_partial_target')
        receipt = json.loads((output / 'restore-receipt.json').read_text())
        if receipt.get('selected_components') != 'full-stack' or receipt.get('apps_started') is not False or not receipt.get('restored'):
            raise Blocked('restore_receipt_invalid')
    elif phase == 'audit':
        report = directory / 'data-audit.json'
        argv = ['/usr/bin/python3', str(repo / 'scripts/recovery_acceptance.py'), str(output), str(backup),
                '--source-site', c['source_site'], '--volumes', '--report', str(report)]
        if command(argv, diagnostic):
            raise Blocked('data_integrity_failure')
        data = read(report)
        if data.get('status') != 'passed' or data.get('writers_stopped') is not True or data.get('source_inventory_matched') is not True:
            raise Blocked('data_audit_receipt_invalid')
    elif phase in ('startup', 'readiness', 'application'):
        return {**run_checks(c, phase, directory, diagnostic, request), 'resources': resources}
    elif phase == 'evidence':
        verify_inputs(backup)
        # Raw logs/data stay in place, not bundled into public reports.
        return {'inputs_unchanged': True, 'resources': resources}
    else:
        raise Blocked('unsupported_worker_phase')
    return {'resources': resources}


def worker(request, phase_runner=None):
    c, phase, attempt = request['candidate'], request['phase'], request['attempt']
    if c.get('workload') == 'orchestration-fixture' and phase_runner is None:
        raise Blocked('fixture_requires_dedicated_worker')
    if phase not in PHASES or phase in ('launch', 'shutdown') or not isinstance(attempt, int) or not 1 <= attempt <= 3:
        raise Blocked('invalid_worker_request')
    # Never allow a transport client to run arbitrary phase commands.
    from recovery_orchestrator import validate_plan
    validate_plan({'format': 1, 'scope': 'isolated-rehearsal', 'authorized': True, 'candidates': [c]})
    import re
    if not re.fullmatch('[0-9a-f]{32}', request['run_id']) or not re.fullmatch('[0-9a-f]{64}', request['plan_seal']):
        raise Blocked('invalid_worker_request')
    if machine_id() != c['machine_id']:
        raise Blocked('wrong_target_identity')
    root = private_dir(c['worker_state'])
    run = private_dir(root / request['run_id'])
    binding = {'plan_seal': request['plan_seal'], 'candidate': c, 'source': request['source']}
    # Binding is stable for this run on this machine, across every phase and retry.
    if request['action'] == 'run':
        owners = private_dir(OWNERS)
        with locked(owners / (c['machine_id'] + '.lock')):
            owner = owners / (c['machine_id'] + '.json')
            if owner.exists():
                if read(owner) != {'run_id': request['run_id'], 'plan_seal': request['plan_seal']}:
                    raise Blocked('target_owned_by_another_run')
            else:
                write(owner, {'run_id': request['run_id'], 'plan_seal': request['plan_seal']}, exclusive=True)
            if (run / 'binding.json').exists():
                if read(run / 'binding.json') != binding:
                    raise Blocked('worker_binding_changed')
            else:
                write(run / 'binding.json', binding, exclusive=True)
            execute_phase(request, root, run, phase, attempt, phase_runner)
        return {'status': 'complete'}
    if request['action'] != 'inspect':
        raise Blocked('invalid_worker_request')
    if (run / 'binding.json').exists() and read(run / 'binding.json') != binding:
        raise Blocked('worker_binding_changed')
    directory = run / f'{phase}-{attempt}'
    if (directory / 'receipt.json').exists():
        # A durable receipt can precede release of the mutation lock. Never
        # advance into another phase until that lock is demonstrably available.
        try:
            with locked(private_dir(OWNERS) / (c['machine_id'] + '.lock')):
                return {'status': 'complete', 'receipt': read(directory / 'receipt.json')}
        except Blocked as exc:
            if exc.category != 'controller_or_target_busy':
                raise
            return {'status': 'running'}
    if (directory / 'process.json').exists():
        return {'status': 'running' if active(read(directory / 'process.json')) else 'interrupted'}
    return {'status': 'absent'}


def execute_phase(request, root, run, phase, attempt, phase_runner=None):
    directory = run / f'{phase}-{attempt}'
    if directory.exists():
        raise Blocked('phase_already_dispatched')
    # A second controller cannot advance stages out of order, even after a crash.
    index = PHASES.index(phase)
    if index and phase != 'identity':
        previous = PHASES[index - 1]
        receipts = list(run.glob(previous + '-*/receipt.json'))
        if not any(read(p).get('status') == 'passed' for p in receipts):
            raise Blocked('failed_phase_prerequisite')
    directory = private_dir(directory)
    write(directory / 'process.json', process_identity(os.getpid()), exclusive=True)
    log = directory / 'diagnostic.log'
    log.touch(mode=0o600, exist_ok=False)
    c = request['candidate']
    result = {'run_id': request['run_id'], 'plan_seal': request['plan_seal'],
              'candidate': c['id'], 'machine_id': c['machine_id'], 'phase': phase,
              'attempt': attempt, 'started': now(), 'process': process_identity(os.getpid()),
              'diagnostic': str(log)}
    try:
        result.update((phase_runner or perform)(request, directory, run, log), status='passed', exit_code=0)
    except Exception as exc:
        with log.open('a') as f:
            traceback.print_exc(file=f)
        result.update(status='failed', exit_code=1,
                      classification=exc.category if isinstance(exc, Blocked) else 'missing_prerequisite_or_invalid_metadata')
    result['completed'] = now()
    write(directory / 'receipt.json', result, exclusive=True)


if __name__ == '__main__':
    os.umask(0o077)
    try:
        print(json.dumps(worker(json.load(sys.stdin))))
    except Exception as exc:
        print(json.dumps({'status': 'blocked', 'classification': exc.category if isinstance(exc, Blocked) else 'invalid_worker_state'}))
        raise SystemExit(2) from None
