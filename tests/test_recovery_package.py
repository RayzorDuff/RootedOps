"""Repository tests only. No Docker, QEMU, systemd or Test3 operations."""
import copy
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch,MagicMock
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import recovery_orchestrator as o
import recovery_application_producer as p
import recovery_acceptance_package as package
import recovery_fixture_worker as fixture
import recovery_worker as w
from test_recovery_orchestrator import candidate


class ProducerTests(unittest.TestCase):
    def test_authentik_compares_original_fingerprints_and_read_only_models(self):
        value={'database':'authentik','models':{'users':2,'groups':1},'signing':[{'certificate':'synthetic-cert','key':'synthetic-key'}]}
        f={'reference':{'models':value['models'],'signing_sha256':[[hashlib.sha256(x.encode()).hexdigest() for x in ('synthetic-cert','synthetic-key')]]}}
        with patch.object(p,'container',return_value='synthetic'),patch.object(p,'run',return_value=json.dumps(value)) as run:
            self.assertTrue(all(p.authentik(f).values()))
            self.assertIn('BEGIN READ ONLY',run.call_args.kwargs['input'])
            f['reference']['signing_sha256'][0][1]='wrong'
            with self.assertRaises(o.Blocked):p.authentik(f)

    def test_wordpress_reuses_verifier_and_requires_actual_cron_flag(self):
        proof='PASS: image, health, configured environment, effective constants, canonical URLs, REST routes and managed plugin hashes'
        with patch.object(p,'pinned_repo',return_value=Path('/source')),patch.object(p,'container',return_value='fixture'), \
             patch.object(p,'run',side_effect=[proof,'{"cron_disabled":true}']) as run:
            self.assertTrue(all(p.wordpress({'environment':'/fixture'}).values()))
            self.assertIn('/source/scripts/dank-wordpress-production.py',run.call_args_list[0].args[0])
        with patch.object(p,'pinned_repo',return_value=Path('/source')),patch.object(p,'container',return_value='fixture'), \
             patch.object(p,'run',side_effect=[proof,'{"cron_disabled":false}']):
            with self.assertRaises(o.Blocked):p.wordpress({'environment':'/fixture'})

    def browser_report(self,app):
        names={key:key+' actual fixture assertion' for key in p.CONTRACTS[app][1]}
        specs=[{'title':name,'tests':[{'expectedStatus':'passed','results':[{'status':'passed'}]}]} for name in names.values()]
        return names,{'stats':{'unexpected':0,'flaky':0,'skipped':0},'suites':[{'specs':specs}]}

    def test_browser_translation_requires_every_named_assertion_without_skips_or_retries(self):
        for app in ('signaturegate','mushroomprocess'):
            names,report=self.browser_report(app)
            self.assertTrue(all(p.browser_assertions(app,report,names).values()))
            for bad in ('skip','retry','missing','error'):
                value=copy.deepcopy(report)
                if bad=='skip':value['stats']['skipped']=1
                if bad=='retry':value['suites'][0]['specs'][0]['tests'][0]['results']*=2
                if bad=='missing':value['suites'][0]['specs'].pop()
                if bad=='error':value['errors']=[{'message':'synthetic failure'}]
                with self.assertRaises(o.Blocked):p.browser_assertions(app,value,names)

    def test_signaturegate_positive_test_cannot_be_relabelled_as_reviewer_denial(self):
        titles,report=self.browser_report('signaturegate')
        titles['reviewer_denied']=titles['authorized_journey']
        with self.assertRaisesRegex(o.Blocked,'distinct_reviewer_denial'):p.browser_assertions('signaturegate',report,titles)

    def test_missing_reviewer_test_is_detected_before_database_or_browser_mutation(self):
        with tempfile.TemporaryDirectory() as d:
            repo=Path(d);(repo/'e2e').mkdir()
            for name in ('playwright.config.mjs','database.mjs'):(repo/'e2e'/name).write_text('synthetic fixture')
            titles,report=self.browser_report('signaturegate');report['suites'][0]['specs'].pop()
            f={'required_titles':titles,'private_environment':{
                'E2E_DATABASE_URL':'postgres://signaturegate_e2e:synthetic@127.0.0.1/signaturegate_e2e',
                'E2E_APPSMITH_URL':'http://127.0.0.1:8080','E2E_ALLOW_RESET':'1','E2E_INSTANCE_TOKEN':'synthetic-token'}}
            with patch.object(p,'pinned_repo',return_value=repo),patch.object(p,'run',return_value=json.dumps(report)) as run:
                with self.assertRaisesRegex(o.Blocked,'tests_not_installed'):p.browser('signaturegate',f,repo)
                self.assertEqual(run.call_count,1)
                self.assertIn('--list',run.call_args.args[0])

    def test_missing_mp_harness_blocks_before_browser_execution(self):
        with tempfile.TemporaryDirectory() as d,patch.object(p,'pinned_repo',return_value=Path(d)),patch.object(p,'run') as run:
            with self.assertRaisesRegex(o.Blocked,'harness_not_installed'):p.browser('mushroomprocess',{},Path(d))
            run.assert_not_called()

    def test_nocodb_requires_record_content_and_invalid_token_denial(self):
        import urllib.error
        good=MagicMock();good.__enter__.return_value=MagicMock(read=lambda:b'{"list":[{"Fixture":"synthetic-1"}]}')
        opener=MagicMock();opener.open.side_effect=[good,urllib.error.HTTPError('',403,'denied',{},None)]
        f={'base_url':'http://127.0.0.1:8080','table_id':'m123','token':'synthetic-private','expected_row':{'Fixture':'synthetic-1'}}
        with patch.object(p,'loopback_opener',return_value=opener):self.assertTrue(all(p.nocodb(f).values()))
        opener.open.side_effect=[good,good]
        with patch.object(p,'loopback_opener',return_value=opener):
            with self.assertRaisesRegex(o.Blocked,'not_enforced'):p.nocodb(f)

    def workflow(self):
        value={'id':'fixture1','active':False,'name':'RootedOps synthetic orchestration acceptance',
               'nodes':[{'name':'Manual','type':'n8n-nodes-base.manualTrigger'}, {'name':'Result','type':'n8n-nodes-base.set','parameters':{'value':'synthetic'}}],
               'connections':{'Manual':{'main':[[{'node':'Result','type':'main','index':0}]]}}}
        f={'workflow_id':'fixture1','workflow_seal':o.seal({k:value[k] for k in ('nodes','connections')})}
        return value,f

    def test_n8n_refuses_external_nodes_credentials_expressions_and_active_workflows(self):
        value,f=self.workflow();p.validate_workflow(value,f)
        for mutate in (lambda v:v.update(active=True),lambda v:v['nodes'][1].update(type='n8n-nodes-base.httpRequest'),
                       lambda v:v['nodes'][1].update(credentials={'secret':'fixture'}),lambda v:v['nodes'][1].update(parameters={'value':'={{$env.SECRET}}'})):
            bad=copy.deepcopy(value);mutate(bad)
            # Even a re-reviewed hash cannot authorize unsafe node semantics.
            f['workflow_seal']=o.seal({k:bad[k] for k in ('nodes','connections')})
            with self.assertRaises(o.Blocked):p.validate_workflow(bad,f)

    def test_n8n_execution_must_have_matching_data_not_only_success_exit(self):
        value,f=self.workflow();f.update(result_node='Result',expected_output={'marker':'synthetic'})
        result={'finished':True,'data':{'resultData':{'runData':{'Result':[{'data':{'main':[[{'json':f['expected_output']}]]}}]}}}}
        with patch.object(p,'container',return_value='fixture'),patch.object(p,'run',side_effect=[json.dumps([value]),json.dumps(result)]):
            self.assertTrue(all(p.n8n(f).values()))
        result['data']['resultData']['runData']['Result'][0]['data']['main'][0][0]['json']={'wrong':True}
        with patch.object(p,'container',return_value='fixture'),patch.object(p,'run',side_effect=[json.dumps([value]),json.dumps(result)]):
            with self.assertRaises(o.Blocked):p.n8n(f)

    def test_startup_rejects_workers_before_mutation(self):
        import recovery_service_startup as startup
        with patch.object(startup,'guard'),patch.object(startup.subprocess,'run') as run:
            with self.assertRaises(o.Blocked):startup.start({'machine_id':'a'*32,'services':['authentik-worker']})
            run.assert_not_called()

    def test_startup_validates_all_projects_before_start_and_uses_no_dependency_build_or_pull(self):
        import recovery_service_startup as startup
        import yaml
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);core=root/'core.yml';dank=root/'dank.yml'
            def config(service,cron):
                return {'networks':{'default':{'internal':True}},'services':{service:{'image':'sha256:'+'f'*64,
                    'pull_policy':'never','environment':{'WORDPRESS_CONFIG_EXTRA':"define('DISABLE_WP_CRON', "+cron+");"}}}}
            core.write_text(yaml.safe_dump(config('erpnext-backend','true')))
            dank.write_text(yaml.safe_dump(config('dank-wordpress','false')))
            f={'machine_id':'a'*32,'environment':str(root),'services':['erpnext-backend','dank-wordpress']}
            with patch.object(startup,'guard'),patch.object(startup,'projects',return_value=[(root/'.env',core,[]),(root/'.env',dank,[])]), \
                 patch.object(startup.subprocess,'run') as run:
                with self.assertRaisesRegex(o.Blocked,'cron_not_disabled'):startup.start(f)
                run.assert_not_called()
                dank.write_text(yaml.safe_dump(config('dank-wordpress','true')))
                result=startup.start(f)
                self.assertEqual(result['checks'],2)
                self.assertEqual(run.call_count,2)
                self.assertTrue(all('--no-deps' in call.args[0] and '--no-build' in call.args[0] and '--no-recreate' in call.args[0] for call in run.call_args_list))


class PackageTests(unittest.TestCase):
    def test_bundle_is_tiny_deterministic_and_not_a_full_stack_backup(self):
        with tempfile.TemporaryDirectory() as d:
            root=package.make_bundle(Path(d)/'bundle');w.verify_inputs(root)
            self.assertFalse(o.read(root/'fixture-inventory.json')['full_stack_backup'])
            self.assertLess(sum(p.stat().st_size for p in root.iterdir()),2048)
            with self.assertRaises(o.Blocked):package.make_bundle(root)

    def test_two_guest_preparation_has_no_launch_and_seals_plan_and_source(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);base=root/'disk.qcow2';base.write_text('frozen synthetic image placeholder')
            repo=root/'repository';(repo/'.git').mkdir(parents=True);(repo/'.git/HEAD').write_text('synthetic')
            config={'existing_native_rehearsal_released':True,'bootstrap_contract':'offline-linux-cloudinit-qga-git-python-9p-v1',
                    'base':str(base),'base_sha256':o.digest(base),'qemu_image':'sha256:'+'f'*64}
            calls=[]
            def run(argv,**kwargs):
                calls.append(argv)
                if argv[:3]==['docker','image','inspect']:return config['qemu_image']
                if argv[:2]==['qemu-img','info']:return '{"virtual-size":2147483648,"format":"qcow2"}'
                if argv[:2]==['docker','create']:return ('1' if 'one' in argv[argv.index('--mount')+1] else str(len(calls)%10))*64
                return ''
            with patch.object(package,'repository_seal',return_value={'revision':'a'*40,'files':{}}),patch.object(package,'command',side_effect=run):
                plan=package.prepare_guests(config,root/'output',repo,True)
            value=o.read(plan);o.validate_plan(value)
            self.assertEqual(len({c['machine_id'] for c in value['candidates']}),2)
            self.assertTrue(all(c['workload']=='orchestration-fixture' for c in value['candidates']))
            self.assertFalse(any(a[:2] in (['docker','start'],['docker','run']) for a in calls))
            self.assertTrue(all('-nic' in a for a in calls if a[:2]==['docker','create']))
            for argv in (a for a in calls if a[:2]==['docker','create']):
                self.assertEqual(argv[argv.index('-m')+1], '512')
                self.assertEqual(argv[argv.index('--memory')+1], '2g')
                self.assertEqual(argv[argv.index('--memory-swap')+1], '2g')
            self.assertEqual(o.read(plan.parent/'review.json')['reviewed_plan_sha256'],o.digest(plan))

    def test_preparation_refuses_unreleased_host_or_missing_authorization(self):
        for auth in (False,True):
            with patch.object(package,'command') as run:
                with self.assertRaises(o.Blocked):package.prepare_guests({},'/unused','/unused',auth)
                run.assert_not_called()

    def test_fixture_profile_cannot_dispatch_application_hooks_or_production_worker(self):
        c=candidate();c.update(workload='orchestration-fixture',min_free_bytes=16*1024**2)
        with self.assertRaises(o.Blocked):o.validate_plan({'format':1,'scope':'isolated-rehearsal','authorized':True,'candidates':[c]})
        c['application_checks']=[{'script':'scripts/recovery_fixture_worker.py'}]
        o.validate_plan({'format':1,'scope':'isolated-rehearsal','authorized':True,'candidates':[c]})
        self.assertTrue(o.Transport({},c).argv()[-1].endswith('/recovery_fixture_worker.py'))
        with self.assertRaisesRegex(o.Blocked,'dedicated_worker'):w.worker({'candidate':c,'phase':'restore','attempt':1})

    def test_fixture_data_roundtrip_real_sqlite_and_preserves_partial_state(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);backup=package.make_bundle(root/'bundle');target=root/'target';target.mkdir()
            (target/'ORCHESTRATION_FIXTURE').write_text('synthetic-only-v1')
            c=candidate();c.update(workload='orchestration-fixture',backup=str(backup),environment=str(target),
                manifest_sha256=o.digest(backup/'SHA256SUMS'),inventory_sha256=o.digest(backup/'fixture-inventory.json'),
                min_free_bytes=16*1024**2,fixture_restore_delay=0)
            import types
            with patch.object(fixture,'repository_seal',return_value={}),patch.object(w,'machine_id',return_value=c['machine_id']), \
                 patch.object(w,'capture',return_value='[]'),patch.object(fixture.os,'statvfs',return_value=types.SimpleNamespace(f_flag=os.ST_RDONLY)), \
                 patch.object(fixture.shutil,'disk_usage',return_value=types.SimpleNamespace(free=1024**3)):
                def phase(name):return fixture.perform({'candidate':c,'phase':name,'source':{},'attempt':1},root,root,root/'private.log')
                phase('clean');phase('restore');result=phase('audit')
                self.assertEqual(result['checks'],2);self.assertFalse(result['full_restore_invoked'])
                with self.assertRaises(o.Blocked):phase('clean')
                with sqlite3.connect(target/'synthetic.sqlite') as db:db.execute('DELETE FROM recovery_fixture')
                with self.assertRaisesRegex(o.Blocked,'roundtrip_mismatch'):phase('application')

    def test_native_exercise_requires_explicit_handoff_before_any_systemd_call(self):
        with patch.object(package,'command') as command:
            with self.assertRaises(o.Blocked):package.exercise('/not-a-run',False)
            command.assert_not_called()

    def test_native_exercise_rejects_prelaunch_blocked_run_without_starting_controller(self):
        from types import SimpleNamespace
        controller=SimpleNamespace(plan={'candidates':[{'workload':'orchestration-fixture'}]*2},
                                   state={'status':'blocked','attempts':{}})
        with patch.object(o,'Controller',return_value=controller), patch.object(package,'command') as command:
            with self.assertRaisesRegex(o.Blocked,'exercise_requires_new_prepared_run'):
                package.exercise('/unused',True)
            command.assert_not_called()

    def test_qemu_seed_disables_network_and_partition_growth(self):
        value=package.cloud_seed('a'*32)
        self.assertIn('growpart: {mode: off}',value)
        self.assertIn('network: {config: disabled}',value)
        self.assertIn('bootcmd:',value)
        self.assertIn('mask, apt-daily.timer, apt-daily-upgrade.timer, unattended-upgrades.service',value)
        self.assertIn('HOME=/root, git, config, --global',value)
        self.assertNotRegex(value,r'\[(apt(-get)?|curl),');self.assertNotIn('packages:',value)
        self.assertIn('tcg,thread=multi,tb-size=128',package.qemu_args())

    def test_private_application_hooks_pin_fixture_runner_and_spec(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);value={'applications':{'nocodb':{'synthetic_fixture':True,'token':'synthetic-private'}}}
            hooks=package.application_hooks(value,root/'private','/private/guest','/opt/source')
            hook=o.read(hooks)['application_checks'][0]
            self.assertEqual(hook['script'],'scripts/recovery_application_acceptance.py')
            spec=o.read(hooks.parent/'nocodb-spec.json')
            self.assertEqual(spec['runner_sha256'],o.digest(Path(package.__file__).with_name('recovery_application_producer.py')))
            self.assertEqual(hooks.stat().st_mode&0o777,0o600)
            self.assertIn(o.digest(hooks.parent/'nocodb-spec.json'),hook['args'])

    def test_full_stack_selection_requires_reviewed_synthetic_source(self):
        with patch.object(w,'verify_inputs') as verify:
            with self.assertRaises(o.Blocked):package.select_full_stack({'backup':'/unused','scope':'private-production'},Path('/unused'))
            verify.assert_not_called()

    def test_native_trial_driver_sequences_duplicate_interruption_boundary_and_resume(self):
        import signal
        import types
        from test_recovery_orchestrator import candidate
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);c1=candidate();c1.update(workload='orchestration-fixture')
            c2=candidate('b','b'*32);c2.update(workload='orchestration-fixture')
            plan={'candidates':[c1,c2]};state={'launches':0,'alive':True,'stopped':False}
            class Controller:
                def __init__(self,*args):
                    self.plan=plan
                    n=state['launches']
                    self.state={'attempts':{} if n==0 else {'c:restore':1},'candidate':'c','phase':'restore',
                        'status':'prepared' if n==0 else 'passed' if n==3 else 'stopped' if state['stopped'] else 'running',
                        'controller':{'pid':123+n},'completed':['c:restore'] if state['stopped'] else []}
            class Transport:
                def __init__(self,*args):pass
                def invoke(self,*args):return {'status':'running'}
            def command(argv,**kwargs):
                if argv[0]=='systemd-run':state.update(launches=state['launches']+1,alive=True,stopped=False);return ''
                return str(123+state['launches'])
            original_write=package.write
            def write(path,value,**kwargs):
                if Path(path).name=='STOP':state.update(stopped=True,alive=False)
                original_write(path,value,**kwargs)
            def kill(*args):state['alive']=False
            result={'mutating_replay_detected':False,'sequential_execution_verified':True,'attempts':{'c:readiness':2,'b:readiness':2}}
            with patch.object(o,'Controller',Controller),patch.object(o,'Transport',Transport), \
                 patch.object(o,'active',side_effect=lambda identity:state['alive']), \
                 patch.object(package,'command',side_effect=command),patch.object(package,'write',side_effect=write), \
                 patch.object(package,'report',return_value=result), \
                 patch.object(package.subprocess,'run',return_value=types.SimpleNamespace(returncode=2,stdout='controller_or_target_busy')), \
                 patch.object(package.os,'pidfd_open',return_value=999),patch.object(package.os,'close'), \
                 patch.object(signal,'pidfd_send_signal',side_effect=kill):
                output=package.exercise(root,True,timeout=5)
            self.assertEqual(state['launches'],3)
            self.assertTrue((root/'native-trial/trial-complete.json').exists())
            self.assertTrue(o.read(root/'native-trial/interruption.json')['worker_observed_running'])

    def test_bootstrap_readiness_reaps_only_own_read_only_probe(self):
        c=candidate();c.update(workload='orchestration-fixture',application_checks=[{'script':'scripts/recovery_fixture_worker.py'}])
        transport=o.Transport({},c);calls=[]
        def qga(action,args=None):
            calls.append((action,args))
            return {'pid':998} if action=='guest-exec' else {'exited':True,'exitcode':0}
        with patch.object(transport,'qga',side_effect=qga):self.assertTrue(transport.bootstrap_ready())
        self.assertEqual(calls[-1],('guest-exec-status',{'pid':998}))
        self.assertIn('synthetic-only-v1',calls[0][1]['arg'])
        self.assertTrue(calls[0][1]['arg'][-2].endswith('/ORCHESTRATION_FIXTURE'))

    def test_launch_waits_for_bootstrap_after_agent_ping_without_duplicate_start(self):
        from test_recovery_orchestrator import fixture as run_fixture
        with tempfile.TemporaryDirectory() as d:
            run,plan=run_fixture(Path(d));controller=o.Controller(run,poll=0)
            c=candidate();c['transport']={'kind':'qga','container_id':'f'*64}
            controller.state['attempts']['c:launch']=1
            transport=MagicMock();transport.container_state.return_value={'running':True}
            transport.bootstrap_ready.side_effect=[False,True]
            controller.launch(c,transport,'c:launch')
            self.assertEqual(transport.qga.call_count,2)
            transport.launch.assert_not_called()
            self.assertIn('c:launch',controller.state['completed'])

    def test_launch_reports_observed_oom_while_waiting_without_restarting(self):
        from test_recovery_orchestrator import fixture as run_fixture
        with tempfile.TemporaryDirectory() as d:
            run,_=run_fixture(Path(d))
            controller=o.Controller(run,poll=0)
            c=candidate()
            c['transport']={'kind':'qga','container_id':'f'*64}
            controller.state['attempts']['c:launch']=1
            transport=MagicMock()
            transport.container_state.side_effect=[{'running':True},{'running':False,'oom':True,'exit_code':137}]
            transport.qga.side_effect=OSError
            with self.assertRaisesRegex(o.Blocked,'guest_launch_oom_preserve_guest'):
                controller.launch(c,transport,'c:launch')
            transport.launch.assert_not_called()
            self.assertEqual(controller.state['attempts']['c:launch'],1)
            self.assertNotIn('c:launch',controller.state['completed'])


if __name__=='__main__':unittest.main()
