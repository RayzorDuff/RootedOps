"""Interruption races and scoped adapter contracts; all fixtures synthetic."""
import copy
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from test_recovery_orchestrator import candidate, fixture, FakeTransport
import recovery_orchestrator as o
import recovery_worker as w
import recovery_application_acceptance as a


class ReviewTests(unittest.TestCase):
    def test_preconstructed_controller_refreshes_under_lock(self):
        with tempfile.TemporaryDirectory() as d:
            run, plan = fixture(Path(d))
            FakeTransport.launches, FakeTransport.failures = [], {}
            stale = o.Controller(run, FakeTransport, poll=0)
            with patch.object(o, 'repository_seal', return_value=plan['source']):
                o.Controller(run, FakeTransport, poll=0).execute()
                before = list(FakeTransport.launches)
                stale.execute()
            self.assertEqual(before, FakeTransport.launches)
            self.assertEqual(stale.state['status'], 'passed')

    def test_receipt_does_not_complete_until_mutation_lock_released(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d); c = candidate(); c['worker_state'] = str(root / 'worker')
            req = {'candidate': c, 'phase': 'identity', 'attempt': 1, 'run_id': 'a'*32,
                   'plan_seal': 'b'*64, 'source': {}, 'action': 'run'}
            with patch.object(w, 'machine_id', return_value=c['machine_id']), \
                 patch.object(w, 'OWNERS', root / 'owners'), patch.object(w, 'perform', return_value={}):
                w.worker(req)
                with o.locked(root / 'owners' / (c['machine_id'] + '.lock')):
                    self.assertEqual(w.worker({**req, 'action':'inspect'})['status'], 'running')
                self.assertEqual(w.worker({**req, 'action':'inspect'})['status'], 'complete')

    def test_durable_guest_slot_survives_controller_failure_and_blocks_other_run(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d); c = candidate(); c['transport'] = {'kind':'qga', 'socket':'/qga.sock',
                'container_id':'f'*64, 'read_only_mounts':['/source']}; c['shutdown'] = True
            run, plan = fixture(root, [c]); controller = o.Controller(run, FakeTransport)
            with patch.object(o, 'GUEST_SLOTS', root / 'slot'):
                with self.assertRaises(RuntimeError):
                    with controller.guest_slot(c): raise RuntimeError('controller killed')
                self.assertTrue((root / 'slot/owner.json').exists())
                with controller.guest_slot(c): pass  # same run may reconcile
                controller.plan = {**plan, 'run_id':'e'*32}
                with self.assertRaisesRegex(o.Blocked, 'another_guest_reserved'):
                    with controller.guest_slot(c): self.fail('must not enter')

    def test_guest_timeouts_and_shutdown_are_explicit(self):
        c = candidate(); p = {'format':1, 'scope':'isolated-rehearsal','authorized':True,'candidates':[c]}
        c['guest_start_timeout'] = 3600; o.validate_plan(p)
        c['guest_start_timeout'] = 0
        with self.assertRaises(o.Blocked): o.validate_plan(p)
        c['guest_start_timeout'] = 1800
        c['transport'] = {'kind':'qga','socket':'/qga.sock','container_id':'f'*64,'read_only_mounts':['/source']}
        with self.assertRaisesRegex(o.Blocked, 'verified_shutdown'): o.validate_plan(p)

    def test_restore_timeout_preserves_images_and_is_not_readiness(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d); c = candidate(); c['environment'] = str(root)
            (root / 'prepared-image').write_text('preserve')
            req = {'candidate':c, 'phase':'restore','source':{}}
            with patch.object(w, 'probe', return_value={}), patch.object(w, 'command', return_value=1) as command:
                with self.assertRaisesRegex(o.Blocked, 'restore_failed_preserve_partial_target'):
                    w.perform(req, root, root, root / 'diagnostic.log')
                self.assertEqual(command.call_count, 1)
            self.assertEqual((root / 'prepared-image').read_text(), 'preserve')

    def test_readiness_wait_is_bounded_and_never_retries_mutating_acceptance(self):
        import recovery_http_acceptance as h
        with patch.object(h, 'check', side_effect=[(75, {}), (0, {'status':'passed'})]) as probe, \
             patch.object(h.time, 'monotonic', side_effect=[0,0,0,1]), patch.object(h.time, 'sleep'):
            self.assertEqual(h.wait_check(['http://127.0.0.1'], True, 30)[0], 0)
            self.assertEqual(probe.call_count, 2)
        with patch.object(h, 'check') as probe:
            self.assertEqual(h.wait_check(['http://127.0.0.1'], False, 30)[0], 1)
            probe.assert_not_called()

    def test_restart_policy_cannot_restart_guest_after_reboot(self):
        from test_recovery_orchestrator import GuestTransportTests
        t, data = GuestTransportTests().transport()
        data['HostConfig']['RestartPolicy'] = {'Name':'always'}
        with patch.object(o.subprocess,'check_output', return_value=json.dumps([data]).encode()):
            with self.assertRaisesRegex(o.Blocked, 'automatic_restart'): t.container_state()


    def test_host_capacity_refusal_precedes_guest_dispatch(self):
        with tempfile.TemporaryDirectory() as d:
            run, plan = fixture(Path(d)); controller = o.Controller(run, FakeTransport)
            c = candidate(); c['transport'] = {'kind':'qga','container_id':'f'*64}
            transport = FakeTransport(plan, c)
            with patch.object(transport,'container_state',return_value={'status':'created','running':False}), \
                 patch.object(o.subprocess,'check_output',return_value=b'[{"HostConfig":{"Memory":0}}]'), \
                 patch.object(transport,'launch',create=True) as launch:
                with self.assertRaisesRegex(o.Blocked,'insufficient_host_capacity'):
                    controller.launch(c,transport,'c:launch')
                launch.assert_not_called()
                self.assertNotIn('c:launch',controller.state['attempts'])


    def test_duplicate_guest_endpoints_are_rejected_before_prepare(self):
        c = candidate(); c['transport'] = {'kind':'qga','socket':'/qga.sock',
            'container_id':'f'*64,'read_only_mounts':['/source']}; c['shutdown']=True
        other = copy.deepcopy(c); other.update(id='b',machine_id='b'*32)
        p = {'format':1,'scope':'isolated-rehearsal','authorized':True,'candidates':[c,other]}
        with self.assertRaisesRegex(o.Blocked,'distinct_guest_endpoints'): o.validate_plan(p)

    def test_completed_earlier_guest_does_not_steal_later_guest_reservation(self):
        from unittest.mock import MagicMock
        with tempfile.TemporaryDirectory() as d:
            root = Path(d); c = candidate(); c['transport'] = {'kind':'qga','socket':'/qga.sock',
                'container_id':'f'*64,'read_only_mounts':['/source']}; c['shutdown']=True
            run, plan = fixture(root,[c]); transport = MagicMock()
            transport.container_state.return_value={'running':False}
            controller = o.Controller(run,lambda *args:transport)
            controller.complete('c:shutdown',{'status':'passed','phase':'shutdown'})
            slot = o.private_dir(root/'slot')
            later = {'run_id':plan['run_id'],'plan_seal':o.seal(plan),'container_id':'e'*64}
            o.write(slot/'owner.json',later)
            with patch.object(o,'GUEST_SLOTS',slot):
                with controller.guest_slot(c): pass
            self.assertEqual(o.read(slot/'owner.json'),later)

    def test_live_docker_port_bindings_are_checked_independently_of_yaml(self):
        from test_recovery_orchestrator import TargetProbeTests
        fixture = TargetProbeTests(); fixture.setUp()
        def capture(argv):
            if argv[0]=='ip': return '[]'
            if argv==['docker','ps','-aq']: return 'synthetic-container'
            return '[{"NetworkSettings":{"Networks":{},"Ports":{"80/tcp":[{"HostIp":"0.0.0.0"}]}}}]'
        try:
            with patch.object(w,'capture',side_effect=capture):
                with self.assertRaisesRegex(o.Blocked,'isolation_changed'): fixture.probe()
        finally: fixture.tearDown()

    def test_http_availability_cannot_be_an_application_gate(self):
        c = candidate(); c['application_checks']=[{'script':'scripts/recovery_http_acceptance.py'}]
        with self.assertRaisesRegex(o.Blocked,'not_application_acceptance'):
            o.validate_plan({'format':1,'scope':'isolated-rehearsal','authorized':True,'candidates':[c]})


class AdapterTests(unittest.TestCase):
    context = {'machine_id':'a'*32,'candidate':'c','run_id':'d'*32,'challenge':'fresh'}

    def value(self, app):
        return {'status':'passed','context':self.context,'category':a.CONTRACTS[app][0],
                'external_operations':False,'assertions':dict.fromkeys(a.CONTRACTS[app][1], True)}

    def test_all_application_contracts_reject_incomplete_or_replayed_evidence(self):
        for app in a.CONTRACTS:
            with self.subTest(app=app):
                value = self.value(app)
                self.assertGreater(a.validate_result(app, value, self.context), 1)
                for mutate in (lambda v: v.update(context={}), lambda v:v.update(external_operations=True),
                               lambda v:v.update(assertions={}), lambda v:v.update(status='http-200')):
                    bad = copy.deepcopy(value); mutate(bad)
                    with self.assertRaises(o.Blocked): a.validate_result(app,bad,self.context)

    def test_fixture_contract_cannot_be_native_application_acceptance(self):
        for app in a.CONTRACTS:
            result = a.execute(app, {'execution':'contract-only','fixture':self.value(app)}, self.context, Path('/unused'))
            self.assertEqual(result['status'], 'contract_passed')
            self.assertEqual(result['evidence_kind'], 'synthetic-contract')

    def test_mailflow_bridge_requires_decryption_and_negative_control(self):
        value = {'status':'passed','encrypted_values_verified':6,'decryption_failures':0,
                 'legacy_plaintext_values':0,'tamper_rejected':True,'transaction_read_only':True,
                 'mailbox_provider_contacted':False,'mailbox_content_read':False}
        def output(): return 'TEST3_MAILFLOW_RECOVERY '+json.dumps(value)
        self.assertEqual(a.validate_result('mailflow', a.bridge_result('mailflow',output(),self.context),self.context),3)
        value['tamper_rejected'] = False
        with self.assertRaises(o.Blocked): a.bridge_result('mailflow',output(),self.context)

    def test_wordpress_http_or_partial_success_cannot_pass(self):
        for output in ('HTTP/1.1 200 OK', 'PASS: native Woo delivery/shipping/pickup filter and tax-inclusive ordering'):
            with self.assertRaises(o.Blocked): a.bridge_result('wordpress-commerce',output,self.context)

    def test_external_operations_are_not_dispatchable(self):
        with patch.object(a.subprocess,'run') as run:
            with self.assertRaises(o.Blocked): a.execute('n8n',{'execution':'native','external_operations':True},self.context,Path('/unused'))
            run.assert_not_called()


class ERPProbeTests(unittest.TestCase):
    def test_full_synthetic_login_metadata_logout_contract(self):
        import recovery_erpnext_probe as e
        from unittest.mock import MagicMock
        responses = [b'{"message":"Logged In"}', b'{"message":"synthetic@example.invalid"}', b'<html>Desk</html>',
                     b'{"docs":[{"name":"Sales Order","doctype":"DocType","fields":[{"fieldname":"customer"}]}]}',
                     b'{}', b'{"message":"Guest"}']
        opener = MagicMock()
        opener.open.side_effect = [MagicMock(__enter__=lambda self, data=data: MagicMock(read=lambda:data),
                                               __exit__=lambda *args:False) for data in responses]
        with patch.object(e.urllib.request,'build_opener',return_value=opener):
            result = e.probe('http://127.0.0.1:8080',{'synthetic_user':True,
                            'user':'synthetic@example.invalid','password':'synthetic-only'})
        self.assertTrue(all(result.values()))
        self.assertEqual(opener.open.call_count,6)

    def test_erp_external_urls_are_refused_before_authentication(self):
        import recovery_erpnext_probe as e
        with patch.object(e.urllib.request,'build_opener') as opener:
            with self.assertRaises(o.Blocked): e.probe('https://erp.example.invalid',{})
            opener.assert_not_called()


if __name__ == '__main__': unittest.main()
