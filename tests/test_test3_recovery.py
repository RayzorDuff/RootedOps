"""Clean-host retry, network isolation and optional identity/mail restore gates."""
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
import host_recovery as host
import full_restore as restore


class RegenerationTests(unittest.TestCase):
    def test_receipts_preserve_legacy_hosts_and_new_test3_origins_are_exact(self):
        from commerce_staging_targets import targets
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);output=self.fixture(root)
            (output/'.env').write_text('ERPNEXT_SITE_NAME=erp-test.danks.store\n')
            self.assertEqual(targets(output)['shop'],'https://shop-test.danks.store')
            hosts=host.hosts_for_suffix('-test3')
            (output/'receipt.json').write_text(json.dumps({'hostname_suffix':'-test3','hosts':hosts}))
            (output/'.env').write_text('ERPNEXT_SITE_NAME=erp-test3.dankmushrooms.net\n')
            self.assertEqual(targets(output)['shop'],'https://shop-test3.dankmushrooms.net')
            hosts['erpnext']='erp-test3.dankmushrooms.net.evil.invalid'
            (output/'receipt.json').write_text(json.dumps({'hostname_suffix':'-test3','hosts':hosts}))
            with self.assertRaisesRegex(ValueError,'host inventory'):targets(output)

    def fixture(self,root):
        output=root/'deployment';output.mkdir()
        (output/'TEST_ENVIRONMENT').write_text('rootedops-full-test\n')
        (output/'receipt.json').write_text(json.dumps({'mode':'isolated-full-test','hostname_suffix':'-test'}))
        (output/'.env').write_text('original-private-configuration')
        (root/'.env').symlink_to(output/'.env')
        return output

    def prepare(self,output,**kwargs):
        self.fixture_content=kwargs
        output.mkdir()
        (output/'rallly').mkdir()
        (output/'TEST_ENVIRONMENT').write_text('rootedops-full-test\n')
        (output/'receipt.json').write_text(json.dumps({'mode':'isolated-full-test','hostname_suffix':kwargs['hostname_suffix']}))
        for name in ('.env','README.txt','rallly/.env','rallly/compose.yml','core.yml'):
            (output/name).write_text(str(output)+'/private-generated-path')

    def test_failed_validation_restores_original_then_retry_commits_consistent_paths(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);output=self.fixture(root)
            with patch.object(host,'ROOT',root), patch.object(host.subprocess,'check_output',return_value=''), patch.object(host,'prepare',side_effect=self.prepare), patch.object(host,'validate',side_effect=[ValueError('synthetic compose failure'),None]):
                with self.assertRaisesRegex(ValueError,'synthetic compose failure'):host.regenerate(output,'-test3')
                self.assertEqual((output/'.env').read_text(),'original-private-configuration')
                self.assertEqual((root/'.env').resolve(),output/'.env')
                host.regenerate(output,'-test3')
            self.assertEqual(json.loads((output/'receipt.json').read_text())['hostname_suffix'],'-test3')
            self.assertEqual((output/'core.yml').read_text(),str(output)+'/private-generated-path')
            self.assertEqual(len(list(root.glob('deployment-prior-*'))),2)
            self.assertEqual(len(list(root.glob('deployment-failed-*'))),1)
            self.assertFalse(self.fixture_content['link_env'])

    def test_interrupted_swap_with_missing_output_recovers_before_retry(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);output=self.fixture(root);prior=root/'deployment-prior-interrupted'
            output.rename(prior)
            (root/'deployment-regeneration.json').write_text(json.dumps({'output':str(output),'prior':str(prior)}))
            with patch.object(host,'ROOT',root), patch.object(host.subprocess,'check_output',return_value=''), patch.object(host,'prepare',side_effect=self.prepare), patch.object(host,'validate'):
                host.regenerate(output,'-test3')
            self.assertEqual((prior/'.env').read_text(),'original-private-configuration')
            self.assertEqual((root/'.env').resolve(),output/'.env')

    def test_guard_refuses_every_initialization_marker_containers_and_volumes(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);output=self.fixture(root)
            with patch.object(host,'ROOT',root), patch.object(host.subprocess,'check_output',return_value='') as docker:
                for marker in ('RESTORE_STARTED','restore-receipt.json','startup-receipt.json','backup-image-receipt.json'):
                    (output/marker).touch()
                    with self.assertRaises(ValueError):host.regeneration_guard(output)
                    (output/marker).unlink()
                for answers in (['stopped-container'],['','orphan-volume']):
                    docker.side_effect=answers
                    with self.assertRaisesRegex(ValueError,'without containers or volumes'):host.regeneration_guard(output)

    def test_failure_before_swap_preserves_old_configuration(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);output=self.fixture(root)
            with patch.object(host,'ROOT',root), patch.object(host.subprocess,'check_output',return_value=''), patch.object(host,'prepare',side_effect=ValueError('upstream ownership')):
                with self.assertRaisesRegex(ValueError,'upstream ownership'):host.regenerate(output,'-test3')
            self.assertEqual((output/'.env').read_text(),'original-private-configuration')

    def test_every_generated_network_is_internal_and_service_aliases_survive(self):
        source={'services':{'backend':{'networks':{'mailflow':{'aliases':['backend']}}}},'networks':{'mailflow':{'external':True,'name':'production'},'identity':{'driver':'bridge'}}}
        result=host.transform(source,ROOT/'docker','test')
        self.assertEqual(result['networks'],{n:{'internal':True} for n in ('default','mailflow','identity')})
        self.assertEqual(result['services']['backend']['networks'],source['services']['backend']['networks'])
        self.assertEqual(host.hosts_for_suffix('-test3')['authentik'],'auth-test3.dankmushrooms.net')
        self.assertEqual(host.hosts_for_suffix('-test3')['mailflow'],'mail-test3.dankmushrooms.net')
        self.assertEqual(host.hosts_for_suffix('-test3')['omnigent'],'omnigent-test3.dankmushrooms.net')


class OptionalRestoreTests(unittest.TestCase):
    def test_required_original_keys_are_group_specific_and_never_exposed(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);recovery=restore.Recovery(root/'test',root/'backup')
            recovery.bundle={'groups':{'authentik':'installed','mailflow':'installed','omnigent':'installed'}}
            keys={'ROOTEDOPS_AUTHENTIK_SECRET_KEY':'synthetic-auth-key','MAILFLOW_ENCRYPTION_KEY':'synthetic-mail-key','MAILFLOW_SESSION_SECRET':'synthetic-session','OMNIGENT_DB_PASSWORD':'synthetic-omnigent-db'}
            recovery.validate_group_keys(keys)
            for key in keys:
                missing=dict(keys);del missing[key]
                with self.assertRaisesRegex(ValueError,'Missing required original recovery keys') as caught:recovery.validate_group_keys(missing)
                self.assertNotIn('synthetic',str(caught.exception))
            recovery.bundle={'groups':{'authentik':'not-installed','mailflow':'not-installed','omnigent':'not-installed'}}
            recovery.validate_group_keys({})

    def run_fixture(self,root,fail=False):
        output=root/'test';backup=root/'backup';output.mkdir()
        for folder in ('meta','db','volumes','bind_mounts'):(backup/folder).mkdir(parents=True)
        (output/'.env').write_text('MAILFLOW_ENCRYPTION_KEY=generated\nMAILFLOW_SESSION_SECRET=generated\nROOTEDOPS_AUTHENTIK_SECRET_KEY=generated\nMAILFLOW_GOOGLE_CLIENT_SECRET=\nOMNIGENT_DB_PASSWORD=generated-db\nOMNIGENT_OIDC_ORIGIN_HOST=auth-test.example.org\nOMNIGENT_OIDC_COOKIE_SECRET=generated-cookie\nOMNIGENT_OIDC_CLIENT_SECRET=\n')
        (backup/'meta/.env').write_text('MAILFLOW_ENCRYPTION_KEY=synthetic-mail\nMAILFLOW_SESSION_SECRET=synthetic-session\nROOTEDOPS_AUTHENTIK_SECRET_KEY=synthetic-auth\nMAILFLOW_GOOGLE_CLIENT_SECRET=production-oauth-must-stay-absent\nOMNIGENT_DB_PASSWORD=synthetic-omnigent-db\nOMNIGENT_OIDC_ORIGIN_HOST=auth.danks.store\nOMNIGENT_OIDC_COOKIE_SECRET=production-cookie-must-not-copy\nOMNIGENT_OIDC_CLIENT_SECRET=production-oidc-must-stay-absent\n')
        for service in restore.OPTIONAL_PG:(backup/'db'/(service+'.sql.gz')).touch()
        recovery=restore.Recovery(output,backup)
        recovery.preflight=Mock();recovery.ready=Mock();recovery.dc=Mock(return_value=SimpleNamespace(stdout=''))
        recovery.sql=Mock(side_effect=RuntimeError('synthetic SQL failure') if fail else None)
        # The real fence runs `sudo ... fence` on a commerce host and stops its workers. A test must never reach it.
        with patch.object(restore,'fence_commerce_workers') as fence:
            if fail:
                with self.assertRaisesRegex(RuntimeError,'synthetic SQL failure'):recovery.run(None)
            else:
                with patch.object(restore,'copy_counts',return_value={}):recovery.run(None)
        fence.assert_called_once_with(recovery.backup)
        return recovery,output

    def test_optional_sql_uses_fixed_database_identities_and_starts_only_databases(self):
        with tempfile.TemporaryDirectory() as d:
            recovery,output=self.run_fixture(Path(d))
            starts=[c.args for c in recovery.dc.call_args_list if c.args[1]=='up']
            self.assertEqual(starts,[('core','up','-d','--no-deps',service) for service in restore.OPTIONAL_PG])
            cleanups=[c.args for c in recovery.dc.call_args_list if c.args[1]=='exec']
            self.assertEqual(len(cleanups),1)
            self.assertEqual(cleanups[0][:4],('core','exec','-T','mailflow-postgres'))
            self.assertIn('TRUNCATE TABLE sessions, kv_store;',cleanups[0][-1])
            for call,(service,(user,database)) in zip(recovery.sql.call_args_list,restore.OPTIONAL_PG.items()):
                self.assertEqual(call.args,('core',service+'.sql.gz',['exec','-T',service,'psql','-v','ON_ERROR_STOP=1','-U',user,'-d',database]))
            env=restore.read_env(output/'.env')
            self.assertEqual(env['MAILFLOW_ENCRYPTION_KEY'],'synthetic-mail')
            self.assertEqual(env['ROOTEDOPS_AUTHENTIK_SECRET_KEY'],'synthetic-auth')
            self.assertEqual(env['MAILFLOW_GOOGLE_CLIENT_SECRET'],'')
            self.assertEqual(env['OMNIGENT_DB_PASSWORD'],'synthetic-omnigent-db')
            self.assertEqual(env['OMNIGENT_OIDC_COOKIE_SECRET'],'generated-cookie')
            self.assertEqual(env['OMNIGENT_OIDC_ORIGIN_HOST'],'auth-test.example.org')
            self.assertEqual(env['OMNIGENT_OIDC_CLIENT_SECRET'],'')
            self.assertFalse(json.loads((output/'restore-receipt.json').read_text())['apps_started'])

    def test_failed_sql_keeps_restore_marker_without_success_receipt(self):
        with tempfile.TemporaryDirectory() as d:
            _,output=self.run_fixture(Path(d),fail=True)
            self.assertTrue((output/'RESTORE_STARTED').exists())
            self.assertFalse((output/'restore-receipt.json').exists())

    def test_selected_commerce_never_imports_optional_databases(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);(root/'db').mkdir()
            for service in restore.OPTIONAL_PG:(root/'db'/(service+'.sql.gz')).touch()
            recovery=restore.Recovery(root/'test',root,['mushroomprocess'])
            self.assertEqual(list(recovery.postgres_targets({})),[])


if __name__=='__main__':unittest.main()
