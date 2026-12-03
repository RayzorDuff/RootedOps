"""Synthetic only: no Docker, QEMU, SSH, Test3 or external providers."""
import copy
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import recovery_orchestrator as o
import recovery_worker as w


def candidate(name='c', machine='a' * 32):
    return {'id': name, 'machine_id': machine, 'backup': '/readonly/backup',
            'environment': '/private/environment', 'repository': '/reviewed/repository',
            'worker_state': '/private/worker', 'source_site': 'erp-test.example',
            'manifest_sha256': 'b' * 64, 'inventory_sha256': 'c' * 64,
            'transport': {'kind': 'local'},
            'application_checks': [{'script': 'scripts/synthetic_acceptance.py'}]}


def fixture(root, candidates=None):
    run = o.private_dir(root / 'run')
    plan = {'format': 1, 'scope': 'isolated-rehearsal', 'authorized': True,
            'run_id': 'd' * 32, 'repository': '/reviewed/repository',
            'source': {'revision': 'e' * 40, 'files': {}},
            'candidates': candidates or [candidate()]}
    o.write(run / 'plan.json', plan)
    o.write(run / 'state.json', {'run_id': plan['run_id'], 'plan_seal': o.seal(plan),
            'created': o.now(), 'status': 'prepared', 'completed': [], 'attempts': {},
            'candidate': None, 'phase': None, 'controller': None, 'last_failure': None,
            'next_action': 'start'})
    return run, plan


class FakeTransport:
    launches = []
    failures = {}
    running_observations = 0

    def __init__(self, plan, c):
        self.plan, self.c = plan, c
        self.running = True

    def invoke(self, action, phase, attempt):
        if action == 'run':
            self.launches.append((self.c['id'], phase, attempt))
            return {'worker_pid': 123}
        if self.running_observations:
            type(self).running_observations -= 1
            return {'status': 'running'}
        result = {'run_id': self.plan['run_id'], 'plan_seal': o.seal(self.plan),
                  'candidate': self.c['id'], 'machine_id': self.c['machine_id'],
                  'phase': phase, 'attempt': attempt, 'status': 'passed', 'exit_code': 0,
                  'resources': {'free_disk_bytes': 25 * 1024**3}}
        category = self.failures.get((phase, attempt))
        if category:
            result.update(status='failed', exit_code=1, classification=category)
        return {'status': 'complete', 'receipt': result}

    def shutdown(self):
        self.running = False

    def container_state(self):
        return {'running': self.running, 'exit_code': 0, 'oom': False}


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.run, self.plan = fixture(self.root)
        FakeTransport.launches, FakeTransport.failures = [], {}
        FakeTransport.running_observations = 0
        self.source = patch.object(o, 'repository_seal', return_value=self.plan['source'])
        self.source.start()

    def tearDown(self):
        self.source.stop()
        self.tmp.cleanup()

    def controller(self, factory=FakeTransport):
        return o.Controller(self.run, factory, poll=0)

    def test_qga_shutdown_sends_powerdown_and_does_not_wait_for_reply(self):
        c=candidate()
        c['transport']={'kind':'qga','socket':'/private/test.sock'}
        transport=o.Transport({},c)
        class Channel:
            def __init__(self):
                self.requests=[]
                self.reads=0

            def sendall(self,message):
                self.requests.append(json.loads(message.lstrip(b'\xff')))

            def readline(self,size):
                self.reads+=1
                if self.reads>1:
                    raise AssertionError('guest-shutdown has no success response')
                token=self.requests[0]['arguments']['id']
                return json.dumps({'return':token}).encode()+b'\n'

        channel=Channel()
        with patch.object(o.socket,'socket') as factory:
            sock=factory.return_value.__enter__.return_value
            sock.makefile.return_value=channel
            sock.sendall.side_effect=channel.sendall
            transport.shutdown()
        self.assertEqual(channel.requests[-1],
                         {'execute':'guest-shutdown','arguments':{'mode':'powerdown'}})
        self.assertEqual(channel.reads,1)

    def test_sequential_success_has_distinct_acceptance_gates(self):
        c = self.controller(); c.execute()
        r = c.report()
        self.assertEqual(r['status'], 'passed')
        self.assertEqual(r['completed_phases'], ['c:' + p for p in o.PHASES])
        self.assertIn('c:images', r['completed_phases'])
        self.assertIn('c:audit', r['completed_phases'])
        self.assertIn('c:application', r['completed_phases'])
        self.assertFalse(r['incomplete_gates'])

    def test_completed_phases_are_never_dispatched_again(self):
        self.controller().execute()
        before = list(FakeTransport.launches)
        self.controller().execute()
        self.assertEqual(FakeTransport.launches, before)

    def test_image_failure_blocks_restore_and_application(self):
        FakeTransport.failures[('images', 1)] = 'image_preparation_failed'
        c = self.controller(); c.execute()
        self.assertEqual(c.report()['last_failure_classification'], 'image_preparation_failed')
        self.assertFalse(any(p == 'restore' for _, p, _ in FakeTransport.launches))

    def test_database_failure_never_auto_retries_partial_restore(self):
        FakeTransport.failures[('restore', 1)] = 'restore_failed_preserve_partial_target'
        c = self.controller(); c.execute()
        before = list(FakeTransport.launches)
        self.controller().execute()
        self.assertEqual(before, FakeTransport.launches)
        self.assertNotIn('c:audit', c.state['completed'])

    def test_readiness_delay_retries_only_three_times_and_keeps_attempts(self):
        for i in (1, 2):
            FakeTransport.failures[('readiness', i)] = 'service_starting'
        c = self.controller(); c.execute()
        self.assertEqual(c.state['status'], 'passed')
        self.assertEqual([a for _, p, a in FakeTransport.launches if p == 'readiness'], [1, 2, 3])
        self.assertTrue((self.run / 'c:readiness.attempt-1.json').exists())
        self.assertTrue((self.run / 'c:readiness.attempt-2.json').exists())

    def test_readiness_retry_exhaustion_blocks_application(self):
        for i in (1, 2, 3):
            FakeTransport.failures[('readiness', i)] = 'service_starting'
        c = self.controller(); c.execute()
        self.assertEqual(c.state['last_failure'], 'service_starting')
        self.assertFalse(any(p == 'application' for _, p, _ in FakeTransport.launches))

    def test_resource_failure_is_not_retried(self):
        FakeTransport.failures[('identity', 1)] = 'insufficient_resources'
        c = self.controller(); c.execute()
        self.assertEqual(FakeTransport.launches, [('c', 'identity', 1)])
        self.assertEqual(c.state['last_failure'], 'insufficient_resources')

    def test_lost_dispatch_reply_is_not_replayed(self):
        class Lost(FakeTransport):
            def invoke(self, action, phase, attempt):
                if action == 'run':
                    raise OSError('connection lost after dispatch')
                return {'status': 'absent'}
        c = self.controller(Lost); c.execute()
        self.assertEqual(c.state['attempts']['c:identity'], 1)
        c = self.controller(Lost); c.execute()
        self.assertEqual(c.state['last_failure'], 'interrupted_phase_requires_review')

    def test_fresh_dispatch_waits_for_worker_startup_metadata_without_redispatch(self):
        class SlowStart(FakeTransport):
            absent=2
            def invoke(self,action,phase,attempt):
                if action=='inspect' and phase=='identity' and self.absent:
                    type(self).absent-=1
                    return {'status':'absent'}
                return super().invoke(action,phase,attempt)
        c=self.controller(SlowStart);c.execute()
        self.assertEqual(c.state['status'],'passed',c.state.get('last_failure'))
        self.assertEqual([x for x in FakeTransport.launches if x[1]=='identity'],[('c','identity',1)])

    def test_missing_fresh_worker_metadata_times_out_without_mutating_replay(self):
        class Missing(FakeTransport):
            def invoke(self,action,phase,attempt):
                if action=='inspect':return {'status':'absent'}
                return super().invoke(action,phase,attempt)
        clock=iter(range(0,600,10))
        with patch.object(o.time,'monotonic',side_effect=lambda:next(clock)):
            c=self.controller(Missing);c.execute()
        self.assertEqual(c.state['last_failure'],'interrupted_phase_requires_review')
        self.assertEqual(FakeTransport.launches,[('c','identity',1)])
        # A resumed uncertain attempt remains blocked, without a new grace or run.
        c=self.controller(Missing);c.execute()
        self.assertEqual(FakeTransport.launches,[('c','identity',1)])

    def test_orphan_worker_is_observed_not_duplicated(self):
        c = self.controller()
        c.state['attempts']['c:identity'] = 1; c.save()
        FakeTransport.running_observations = 2
        c.execute()
        self.assertFalse(any(p == 'identity' for _, p, _ in FakeTransport.launches))
        self.assertEqual(c.state['status'], 'passed')

    def test_failed_audit_blocks_all_application_changes(self):
        FakeTransport.failures[('audit', 1)] = 'data_integrity_failure'
        c = self.controller(); c.execute()
        self.assertFalse(any(p in ('readiness', 'application') for _, p, _ in FakeTransport.launches))

    def test_corrupt_missing_and_changed_completed_receipts_block_resume(self):
        self.controller().execute()
        path = self.run / 'c:images.json'
        original = path.read_text()
        for content in ('{', '{"status":"passed"}'):
            path.write_text(content)
            c = self.controller(); c.execute()
            self.assertEqual(c.state['status'], 'blocked')
        path.write_text(original)
        path.unlink()
        c = self.controller(); c.execute()
        self.assertEqual(c.state['status'], 'blocked')

    def test_receipt_with_wrong_target_identity_is_refused(self):
        class Wrong(FakeTransport):
            def invoke(self, *args):
                value = super().invoke(*args)
                if 'receipt' in value:
                    value['receipt']['machine_id'] = 'f' * 32
                return value
        c = self.controller(Wrong); c.execute()
        self.assertEqual(c.state['last_failure'], 'receipt_identity_mismatch')

    def test_changed_plan_blocks_before_dispatch(self):
        p = o.read(self.run / 'plan.json'); p['candidates'][0]['source_site'] = 'other'
        o.write(self.run / 'plan.json', p)
        with self.assertRaises(o.Blocked):
            self.controller()
        self.assertFalse(FakeTransport.launches)

    def test_changed_repository_blocks_before_dispatch(self):
        with patch.object(o, 'repository_seal', return_value={'revision': 'other'}):
            c = self.controller(); c.execute()
            self.assertEqual(c.state['last_failure'], 'repository_changed')
        self.assertFalse(FakeTransport.launches)

    def test_dirty_repository_exception_is_saved_as_durable_blocker(self):
        with patch.object(o, 'repository_seal', side_effect=o.Blocked('repository_changed')):
            c = self.controller(); c.execute()
        self.assertEqual(o.read(self.run / 'state.json')['last_failure'], 'repository_changed')
        self.assertFalse(FakeTransport.launches)

    def test_corrupt_controller_state_cannot_invent_or_skip_phases(self):
        state = o.read(self.run / 'state.json')
        state['completed'] = ['../private']
        o.write(self.run / 'state.json', state)
        with self.assertRaisesRegex(o.Blocked, 'corrupt_controller_state'):
            self.controller()

    def test_stop_at_boundary_preserves_completed_work(self):
        o.write(self.run / 'STOP', {'requested': o.now()})
        c = self.controller(); c.execute()
        self.assertEqual(c.state['status'], 'stopped')
        self.assertFalse(FakeTransport.launches)
        (self.run / 'STOP').unlink()
        self.controller().execute()
        self.assertTrue(FakeTransport.launches)

    def test_duplicate_controller_and_target_locks(self):
        with o.locked(self.run / 'controller.lock'):
            with self.assertRaises(o.Blocked):
                self.controller().execute()
        root = o.private_dir(self.run.parent / 'targets')
        with o.locked(root / ('a' * 32)):
            c = self.controller(); c.execute()
            self.assertEqual(c.state['last_failure'], 'controller_or_target_busy')

    def test_multiple_candidates_advance_only_after_complete_acceptance(self):
        p = o.read(self.run / 'plan.json'); p['candidates'].append(candidate('b', 'f' * 32))
        o.write(self.run / 'plan.json', p)
        state = o.read(self.run / 'state.json'); state['plan_seal'] = o.seal(p)
        o.write(self.run / 'state.json', state)
        c = self.controller(); c.execute()
        launches = FakeTransport.launches
        self.assertLess(launches.index(('c', 'evidence', 1)), launches.index(('b', 'identity', 1)))
        self.assertEqual(c.state['status'], 'passed')

    def test_failed_first_candidate_never_launches_second(self):
        self.test_multiple_candidates_advance_only_after_complete_acceptance()
        # New run with same plan but no completed phases.
        state = o.read(self.run / 'state.json'); state.update(completed=[], attempts={}, receipt_seals={})
        for path in self.run.glob('c:*.json'):
            path.unlink()
        for path in self.run.glob('b:*.json'):
            path.unlink()
        o.write(self.run / 'state.json', state)
        FakeTransport.launches = []
        FakeTransport.failures[('restore', 1)] = 'restore_failed_preserve_partial_target'
        self.controller().execute()
        self.assertFalse(any(name == 'b' for name, _, _ in FakeTransport.launches))

    def test_private_state_and_receipts(self):
        self.controller().execute()
        self.assertEqual(self.run.stat().st_mode & 0o777, 0o700)
        for p in self.run.iterdir():
            self.assertEqual(p.stat().st_mode & 0o077, 0)

    def test_shutdown_requires_verified_container_exit(self):
        c = self.controller()
        target = candidate(); target.update(shutdown=True)
        transport = FakeTransport(self.plan, target)
        c.shutdown(target, transport, 'c:shutdown')
        self.assertIn('c:shutdown', c.state['completed'])
        self.assertFalse(transport.running)


class GuardTests(unittest.TestCase):
    def test_stale_reused_and_zombie_process_identity(self):
        identity = o.process_identity(os.getpid())
        self.assertTrue(o.active(identity))
        self.assertFalse(o.active({**identity, 'start_ticks': '0'}))
        self.assertFalse(o.active({**identity, 'boot_id': 'previous-boot'}))
        self.assertFalse(o.active({**identity, 'pid': 99999999}))

    def test_plan_rejects_production_duplicate_machine_and_relaxed_resources(self):
        p = {'format': 1, 'scope': 'isolated-rehearsal', 'authorized': True, 'candidates': [candidate()]}
        for mutate in (
            lambda x: x.update(scope='production'),
            lambda x: x['candidates'].append(candidate('b')),
            lambda x: x['candidates'][0].update(min_free_bytes=1),
            lambda x: x['candidates'][0].update(application_checks=[]),
            lambda x: x['candidates'][0].update(readiness_checks=[{'script': 'scripts/check.py'}]),
            lambda x: x['candidates'][0].update(shutdown=True),
            lambda x: x['candidates'][0].update(transport={'kind': 'ssh'}),
        ):
            q = copy.deepcopy(p); mutate(q)
            with self.assertRaises(o.Blocked):
                o.validate_plan(q)

    def test_source_checksum_and_missing_payload_guards(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d); payload = root / 'data'; payload.write_bytes(b'original')
            (root / 'SHA256SUMS').write_text(o.digest(payload) + '  data\n')
            w.verify_inputs(root)
            payload.write_bytes(b'changed')
            with self.assertRaises(o.Blocked): w.verify_inputs(root)
            payload.unlink()
            with self.assertRaises(o.Blocked): w.verify_inputs(root)

    def test_manifest_path_traversal_refused(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d); (root / 'SHA256SUMS').write_text('a' * 64 + '  ../private\n')
            with self.assertRaises(o.Blocked): w.input_files(root)

    def test_atomic_receipt_creation_never_overwrites_prior_evidence(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'receipt.json'
            o.write(path, {'status': 'failed'}, exclusive=True)
            with self.assertRaises(o.Blocked): o.write(path, {'status': 'passed'}, exclusive=True)
            self.assertEqual(o.read(path)['status'], 'failed')

    def test_worker_wrong_machine_refuses_before_any_phase(self):
        c = candidate()
        request = {'candidate': c, 'phase': 'identity', 'attempt': 1, 'run_id': 'a' * 32,
                   'plan_seal': 'b' * 64, 'source': {}, 'action': 'run'}
        with patch.object(w, 'machine_id', return_value='f' * 32), patch.object(w, 'perform') as perform:
            with self.assertRaises(o.Blocked): w.worker(request)
            perform.assert_not_called()

    def test_worker_enforces_phase_order_private_diagnostics_and_no_replay(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d); c = candidate(); c['worker_state'] = str(root / 'state')
            request = {'candidate': c, 'phase': 'identity', 'attempt': 1, 'run_id': 'a' * 32,
                       'plan_seal': 'b' * 64, 'source': {}, 'action': 'run'}
            with patch.object(w, 'machine_id', return_value=c['machine_id']), \
                 patch.object(w, 'OWNERS', root / 'owners'), \
                 patch.object(w, 'perform', return_value={'checks': 1}) as perform:
                w.worker(request)
                with self.assertRaises(o.Blocked): w.worker(request)
                self.assertEqual(perform.call_count, 1)
                bad = {**request, 'phase': 'restore'}
                with self.assertRaises(o.Blocked): w.worker(bad)
                other = {**request, 'run_id': 'c' * 32}
                with self.assertRaises(o.Blocked): w.worker(other)
                report = w.worker({**request, 'action': 'inspect'})
                self.assertEqual(report['receipt']['status'], 'passed')
                log = Path(report['receipt']['diagnostic'])
                self.assertEqual(log.stat().st_mode & 0o777, 0o600)
                self.assertEqual(log.parent.stat().st_mode & 0o777, 0o700)

    def test_worker_failure_retains_private_trace_not_public_error(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d); run = o.private_dir(root / 'run')
            request = {'candidate': candidate(), 'phase': 'identity', 'attempt': 1,
                       'run_id': 'a' * 32, 'plan_seal': 'b' * 64}
            with patch.object(w, 'perform', side_effect=ValueError('PRIVATE-SECRET')):
                w.execute_phase(request, root, run, 'identity', 1)
            receipt = o.read(run / 'identity-1/receipt.json')
            self.assertNotIn('PRIVATE-SECRET', json.dumps(receipt))
            self.assertIn('PRIVATE-SECRET', (run / 'identity-1/diagnostic.log').read_text())

    def test_prepared_plan_pins_complete_tracked_repository_and_hooks(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d); repo = root / 'repo'; (repo / 'scripts').mkdir(parents=True)
            for f in (*o.REQUIRED, 'synthetic_acceptance.py'):
                (repo / 'scripts' / f).write_text('# synthetic\n')
            subprocess.run(['git', 'init', '-q', str(repo)], check=True)
            subprocess.run(['git', '-C', str(repo), 'add', '.'], check=True)
            subprocess.run(['git', '-C', str(repo), '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
                            'commit', '-qm', 'synthetic'], check=True)
            config = root / 'config.json'
            config.write_text(json.dumps({'scope': 'production', 'candidates': [candidate()]}))
            with self.assertRaises(o.Blocked):
                o.prepare(config, repo, root / 'state', True)
            config.write_text(json.dumps({'candidates': [candidate()]}))
            run = o.prepare(config, repo, root / 'state', True)
            p = o.read(run / 'plan.json')
            self.assertIn('scripts/full_restore.py', p['source']['files'])
            self.assertEqual(p['source'], o.repository_seal(repo))
            (repo / 'scripts/full_restore.py').write_text('# modified\n')
            with self.assertRaises(o.Blocked): o.repository_seal(repo)



class ProcessInterruptionTests(unittest.TestCase):
    def test_killed_controller_reconciles_live_worker_without_replaying_images(self):
        # Real processes and flock; phase work is synthetic, no external services.
        ctx = multiprocessing.get_context('fork')
        with tempfile.TemporaryDirectory() as d:
            root = Path(d); c = candidate(); c['worker_state'] = str(root / 'worker')
            run, plan = fixture(root, [c])

            def work(request, directory, worker_run, diagnostic):
                with (root / 'executed').open('a') as f:
                    f.write(request['phase'] + '\n')
                if request['phase'] == 'images':
                    time.sleep(2)
                return {'checks': 1}

            def detached_worker(request):
                # Production Popen uses close_fds=True. The fork test transport
                # explicitly closes only the inherited controller-side lock FDs.
                locks = {str(run / 'controller.lock'), str(root / 'targets' / c['machine_id'])}
                for fd in Path('/proc/self/fd').iterdir():
                    try:
                        if os.readlink(fd) in locks:
                            os.close(int(fd.name))
                    except OSError:
                        pass
                w.worker(request)

            class RealTransport:
                children = []
                def __init__(self, plan, target): self.plan, self.c = plan, target
                def invoke(self, action, phase, attempt):
                    request = {'action': action, 'phase': phase, 'attempt': attempt,
                               'candidate': self.c, 'source': self.plan['source'],
                               'run_id': self.plan['run_id'], 'plan_seal': o.seal(self.plan)}
                    if action == 'run':
                        child = ctx.Process(target=detached_worker, args=(request,)); child.start()
                        self.children.append(child)
                        return {'worker_pid': child.pid}
                    return w.worker(request)

            with patch.object(o, 'repository_seal', return_value=plan['source']), \
                 patch.object(w, 'machine_id', return_value=c['machine_id']), \
                 patch.object(w, 'OWNERS', root / 'owners'), patch.object(w, 'perform', work):
                first = ctx.Process(target=lambda: o.Controller(run, RealTransport, poll=.01).execute())
                first.start()
                deadline = time.monotonic() + 10
                process_path = root / 'worker' / plan['run_id'] / 'images-1/process.json'
                while not process_path.exists() and time.monotonic() < deadline:
                    time.sleep(.01)
                self.assertTrue(process_path.exists())
                worker = o.read(process_path)
                self.assertTrue(o.active(worker), (worker, o.process_identity(worker['pid'])))
                first_identity = o.process_identity(first.pid)
                os.kill(first.pid, signal.SIGKILL)
                while o.active(first_identity):
                    time.sleep(.01)
                self.assertTrue(o.active(worker))
                controller = o.Controller(run, RealTransport, poll=.01)
                self.assertEqual(controller.report()['status'], 'controller_interrupted')
                self.assertTrue(controller.report()['operator_intervention_required'])
                controller.execute(resume=True)
                self.assertEqual(controller.state['status'], 'passed')
                self.assertEqual((root / 'executed').read_text().splitlines().count('images'), 1)
                first.join(3)
                for child in RealTransport.children:
                    child.join(2)


class HTTPAdapterTests(unittest.TestCase):
    def test_external_urls_and_redirects_are_not_successful_acceptance(self):
        import recovery_http_acceptance as h
        self.assertEqual(h.check(['https://example.com'])[0], 1)
        self.assertIsNone(h.NoRedirect().redirect_request(None, None, 302, '', {}, 'https://example.com'))

    def test_transient_readiness_failure_and_application_failure_are_distinct(self):
        import recovery_http_acceptance as h
        import urllib.error
        with patch.object(h.urllib.request, 'build_opener') as opener:
            opener.return_value.open.side_effect = urllib.error.HTTPError('http://127.0.0.1', 503, '', {}, None)
            self.assertEqual(h.check(['http://127.0.0.1'], True)[0], 75)
            self.assertEqual(h.check(['http://127.0.0.1'], False)[0], 1)

class TargetProbeTests(unittest.TestCase):
    def setUp(self):
        import types
        self.tmp = tempfile.TemporaryDirectory(); self.root = Path(self.tmp.name)
        self.output = self.root / 'environment'; self.output.mkdir()
        self.backup = self.root / 'backup'; self.backup.mkdir()
        (self.output / 'TEST_ENVIRONMENT').write_text('rootedops-full-test')
        (self.output / 'receipt.json').write_text('{"hostname_suffix":"-test-isolated"}')
        cfg = self.output / 'core.yml'
        cfg.write_text('networks:\n  default:\n    internal: true\nservices: {}\n')
        (self.backup / 'SHA256SUMS').write_text('synthetic manifest')
        (self.backup / 'inventory.json').write_text('{}')
        self.c = candidate(); self.c.update(environment=str(self.output), backup=str(self.backup),
             manifest_sha256=o.digest(self.backup / 'SHA256SUMS'), inventory_sha256=o.digest(self.backup / 'inventory.json'))
        self.capture = patch.object(w, 'capture', side_effect=lambda argv: '[]' if argv[0] == 'ip' else '')
        self.patches = [self.capture, patch.object(w, 'machine_id', return_value=self.c['machine_id']),
            patch.object(w, 'repository_seal', return_value={}),
            patch.object(w.os, 'statvfs', return_value=types.SimpleNamespace(f_flag=os.ST_RDONLY)),
            patch.object(w.shutil, 'disk_usage', return_value=types.SimpleNamespace(free=30 * 1024**3)),
            patch.dict(sys.modules, {'recovery_bundle': types.SimpleNamespace(MANIFEST='inventory.json'),
                'host_recovery': types.SimpleNamespace(projects=lambda output: [('core', cfg, [])])})]
        for p in self.patches: p.start()

    def tearDown(self):
        for p in reversed(self.patches): p.stop()
        self.tmp.cleanup()

    def probe(self): return w.probe(self.c, {}, self.root / 'run')

    def test_valid_offline_marked_target_passes_and_reports_capacity(self):
        self.assertEqual(self.probe()['free_disk_bytes'], 30 * 1024**3)

    def test_mutable_recovery_mount_is_refused(self):
        import types
        with patch.object(w.os, 'statvfs', return_value=types.SimpleNamespace(f_flag=0)):
            with self.assertRaisesRegex(o.Blocked, 'recovery_inputs_not_read_only'): self.probe()

    def test_ipv6_default_route_is_also_refused(self):
        with patch.object(w, 'capture', side_effect=lambda a: '[{"dst":"default"}]' if '-6' in a else '[]'):
            with self.assertRaisesRegex(o.Blocked, 'target_has_default_route'): self.probe()

    def test_actual_external_docker_network_is_refused(self):
        def capture(argv):
            if argv[0] == 'ip': return '[]'
            if argv == ['docker', 'ps', '-aq']: return 'synthetic-container'
            if argv[:3] == ['docker', 'network', 'inspect']: return '[{"Internal":false}]'
            return '[{"NetworkSettings":{"Networks":{"external":{}}}}]'
        with patch.object(w, 'capture', side_effect=capture):
            with self.assertRaisesRegex(o.Blocked, 'isolation_changed'): self.probe()

    def test_wrong_manifest_and_source_site_marker_refused(self):
        (self.backup / 'SHA256SUMS').write_text('changed')
        with self.assertRaisesRegex(o.Blocked, 'source_checksum_changed'): self.probe()
        self.c['manifest_sha256'] = o.digest(self.backup / 'SHA256SUMS')
        (self.output / 'receipt.json').write_text('{"hostname_suffix":""}')
        with self.assertRaisesRegex(o.Blocked, 'target_not_marked_isolated'): self.probe()

    def test_memory_and_disk_guards(self):
        import types
        with patch.object(w.shutil, 'disk_usage', return_value=types.SimpleNamespace(free=19 * 1024**3)):
            with self.assertRaisesRegex(o.Blocked, 'insufficient_resources'): self.probe()
        self.c['min_available_memory'] = 10**30
        with self.assertRaisesRegex(o.Blocked, 'insufficient_resources'): self.probe()

    def test_partial_restore_marker_prevents_command_execution(self):
        (self.output / 'RESTORE_STARTED').write_text('preserve')
        request = {'candidate': self.c, 'phase': 'restore', 'source': {}}
        with patch.object(w, 'probe', return_value={}), patch.object(w, 'command') as command:
            with self.assertRaisesRegex(o.Blocked, 'unsafe_partially_restored_target'):
                w.perform(request, self.root, self.root, self.root / 'log')
            command.assert_not_called()
        self.assertEqual((self.output / 'RESTORE_STARTED').read_text(), 'preserve')


class GuestTransportTests(unittest.TestCase):
    def transport(self):
        c = candidate(); c['transport'] = {'kind': 'qga', 'socket': '/private/qga.sock',
            'container_id': 'f' * 64, 'read_only_mounts': ['/source', '/assets', '/base']}
        t = o.Transport({'run_id': 'a' * 32, 'source': {}}, c)
        data = {'Id': 'f' * 64, 'HostConfig': {'NetworkMode': 'none'},
                'State': {'Running': True, 'Status': 'running', 'ExitCode': 0, 'OOMKilled': False},
                'Mounts': [{'Destination': x, 'RW': False} for x in c['transport']['read_only_mounts']]}
        return t, data

    def test_guest_identity_network_and_readonly_binds_are_enforced(self):
        t, data = self.transport()
        with patch.object(o.subprocess, 'check_output', side_effect=lambda *a, **k: json.dumps([data]).encode()):
            self.assertTrue(t.container_state()['running'])
            data['Mounts'][0]['RW'] = True
            with self.assertRaises(o.Blocked): t.container_state()
            data['Mounts'][0]['RW'] = False
            data['NetworkSettings'] = {'Networks': {'bridge': {}}}
            with self.assertRaises(o.Blocked): t.container_state()
            data['NetworkSettings'] = {'Networks': {'none': {}}}
            data['HostConfig']['NetworkMode'] = 'host'
            with self.assertRaises(o.Blocked): t.container_state()

    def test_qga_reaps_only_its_own_short_query(self):
        import base64
        t, _ = self.transport(); calls = []
        def rpc(action, args=None):
            calls.append((action, args))
            if action == 'guest-exec': return {'pid': 123456}
            return {'exited': True, 'exitcode': 0,
                    'out-data': base64.b64encode(b'{"status":"absent"}').decode()}
        with patch.object(t, 'qga', side_effect=rpc), patch.object(t, 'container_state', return_value={'running': True}):
            self.assertEqual(t.invoke('inspect', 'images', 1), {'status': 'absent'})
        self.assertEqual(calls[-1], ('guest-exec-status', {'pid': 123456}))
        self.assertFalse(any(x[1] == {'pid': 1190} for x in calls))

    def test_local_transport_cannot_shutdown_host(self):
        t = o.Transport({}, candidate())
        with self.assertRaisesRegex(o.Blocked, 'host_shutdown_forbidden'): t.shutdown()

    def test_failed_guest_exit_never_counts_as_graceful_shutdown(self):
        with tempfile.TemporaryDirectory() as d:
            run, plan = fixture(Path(d))
            c = o.Controller(run)
            transport = FakeTransport(plan, candidate())
            with patch.object(transport, 'container_state', side_effect=[
                {'running': True, 'exit_code': 0, 'oom': False},
                {'running': False, 'exit_code': 137, 'oom': True}]), patch.object(o.time, 'sleep'):
                with self.assertRaisesRegex(o.Blocked, 'graceful_shutdown_not_verified'):
                    c.shutdown(candidate(), transport, 'c:shutdown')
            self.assertNotIn('c:shutdown', c.state['completed'])

class ProtocolTests(unittest.TestCase):
    def test_qga_synchronizes_stream_before_sending_command(self):
        import socket
        import threading
        with tempfile.TemporaryDirectory() as d:
            path = str(Path(d) / 'qga.sock')
            try:
                server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            except PermissionError:
                self.skipTest('Work sandbox forbids Unix sockets; exercised by Linux CI')
            server.bind(path); server.listen(1)
            observed = []
            def serve():
                conn, _ = server.accept()
                with conn:
                    f = conn.makefile('rb')
                    request = json.loads(f.readline().lstrip(b'\xff'))
                    observed.append(request['execute'])
                    conn.sendall(b'\xff' + json.dumps({'return': request['arguments']['id']}).encode() + b'\n')
                    request = json.loads(f.readline()); observed.append(request['execute'])
                    conn.sendall(b'{"return":{}}\n')
            thread = threading.Thread(target=serve); thread.start()
            c = candidate(); c['transport'] = {'kind': 'qga', 'socket': path}
            try:
                self.assertEqual(o.Transport({}, c).qga('guest-ping'), {})
            finally:
                thread.join(2); server.close()
            self.assertEqual(observed, ['guest-sync-delimited', 'guest-ping'])

    def test_local_dispatch_returns_while_private_worker_continues(self):
        # Actual Popen transport; the worker fixture performs no recovery work.
        with tempfile.TemporaryDirectory() as d:
            root = Path(d); (root / 'scripts').mkdir()
            (root / 'scripts/recovery_worker.py').write_text('''import json, pathlib, sys, time
r = json.load(sys.stdin)
p = pathlib.Path(r['candidate']['worker_state'])
if r['action'] == 'run':
    p.write_text('running')
    time.sleep(.3)
    p.write_text('complete')
else:
    print(json.dumps({'status': p.read_text() if p.exists() else 'absent'}))
''')
            c = candidate(); c.update(repository=str(root), worker_state=str(root / 'progress'))
            t = o.Transport({'run_id': 'a' * 32, 'source': {}}, c)
            started = time.monotonic()
            launch = t.invoke('run', 'images', 1)
            self.assertIn('worker_pid', launch)
            self.assertIsNone(t.children[0].poll())
            self.assertEqual(t.children[0].wait(timeout=3), 0)
            self.assertEqual(t.invoke('inspect', 'images', 1), {'status': 'complete'})


if __name__ == '__main__':
    unittest.main()
