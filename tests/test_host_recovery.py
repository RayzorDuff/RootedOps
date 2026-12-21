import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
import host_recovery as recovery

class HostRecoveryTests(unittest.TestCase):
 def test_generated_wordpress_disables_cron_and_preserves_source_configuration(self):
    import yaml,copy
    for filename,name in [('docker-compose.wordpress.yml','rootedpsyche-wordpress'),
                          ('docker-compose.dank-wordpress.yml','dank-wordpress')]:
        source=ROOT/'docker'/filename
        original=yaml.safe_load(source.read_text());before=copy.deepcopy(original)
        generated=recovery.transform(original,source.parent,'isolated-fixture')
        old=original['services'][name]['environment']['WORDPRESS_CONFIG_EXTRA']
        new=generated['services'][name]['environment']['WORDPRESS_CONFIG_EXTRA']
        self.assertEqual(new,"define('DISABLE_WP_CRON', true);\n"+old)
        self.assertEqual(original,before)
        recovery.disable_test_wordpress_cron(generated['services'][name])
        self.assertEqual(generated['services'][name]['environment']['WORDPRESS_CONFIG_EXTRA'],new)
    with self.assertRaises(ValueError):
        recovery.disable_test_wordpress_cron({'environment':[]})

 def test_all_required_compose_variables_have_example_definitions(self):
    import re
    required=set(re.findall(r'\$\{([A-Z][A-Z0-9_]*)\}',(ROOT/'docker/docker-compose.yml').read_text()))
    self.assertEqual(required-set(recovery.template()),set())

 def test_test2_public_urls_do_not_point_at_other_test_environment(self):
    from unittest.mock import patch
    hosts=recovery.hosts_for_suffix('-test2')
    with patch.dict(recovery.HOSTS,hosts,clear=True):
        env=recovery.environment()
    for key,service in {'NC_PUBLIC_URL':'nocodb','ERPNEXT_PUBLIC_URL':'erpnext',
        'DOCUMENSO_PUBLIC_URL':'documenso','LISTMONK_PUBLIC_URL':'listmonk',
        'LIBRECHAT_PUBLIC_URL':'librechat','LIBRECHAT_KIDS_PUBLIC_URL':'kids-ai'}.items():
        self.assertEqual(env[key],'https://'+hosts[service])
    for key in ('WEBHOOK_URL','N8N_EDITOR_BASE_URL'):
        self.assertEqual(env[key],'https://'+hosts['n8n']+'/')
    for key in ('MP_APP_LOTS_URL','MP_APP_PRODUCTS_URL'):
        self.assertTrue(env[key].startswith('https://'+hosts['appsmith']+'/app/'))
    self.assertEqual(env['MINECRAFT_BEDWARS_HOST'],'minecraft-test2.dankmushrooms.net')
    self.assertEqual(env['DOCUMENSO_PRIVATE_URL'],'http://documenso:3000')
    self.assertEqual(env['NOCODB_PRIVATE_URL'],'http://nocodb:8080')
    self.assertEqual(env['LISTMONK_PRIVATE_URL'],'http://listmonk:9000/api')

 def test_erp_shell_initializers_receive_one_complete_script(self):
    import yaml,subprocess
    config=yaml.safe_load((ROOT/'docker/docker-compose.yml').read_text())
    for name in ('erpnext-apps-init','erpnext-configurator'):
        service=config['services'][name]
        self.assertEqual(service['entrypoint'],['bash','-lc'])
        self.assertIsInstance(service['command'],list)
        self.assertEqual(len(service['command']),1)
        script=service['command'][0]
        self.assertTrue(script.startswith('set -e\n'))
        self.assertIn('rootedops_commerce',script)
        subprocess.run(['bash','-n','-c',script],check=True)
    self.assertIn('erpnext_assets',config['volumes'])
    for name in ('erpnext-configurator','erpnext-bootstrap','erpnext-backend','erpnext-websocket','erpnext-queue-short','erpnext-queue-long','erpnext-scheduler'):
        self.assertIn('erpnext_assets:/home/frappe/frappe-bench/sites/assets',config['services'][name]['volumes'])
    self.assertIn('erpnext_assets:/home/frappe/frappe-bench/sites/assets:ro',config['services']['erpnext-frontend']['volumes'])
    apps_init_script=config['services']['erpnext-apps-init']['command'][0]
    self.assertIn('/out-apps/$$app',apps_init_script)
    self.assertNotIn('/out-apps/$app',apps_init_script)
    cfg_script=config['services']['erpnext-configurator']['command'][0]
    self.assertIn('sites/assets/rootedops_payroll',cfg_script)
    self.assertIn('sites/assets/rootedops_commerce',cfg_script)
    subprocess.run(['bash','-n',str(ROOT/'docker/erpnext-bootstrap.sh')],check=True)

 def test_app_fetch_supports_exact_commit_and_tag_without_overwriting(self):
    import subprocess
    with tempfile.TemporaryDirectory() as directory:
        root=Path(directory);source=root/'source';source.mkdir()
        def git(*args):return subprocess.check_output(['git',*args],text=True,stderr=subprocess.DEVNULL).strip()
        git('init','-q',str(source));git('-C',str(source),'config','user.name','Synthetic CI')
        git('-C',str(source),'config','user.email','synthetic@example.invalid')
        (source/'version').write_text('original');git('-C',str(source),'add','version');git('-C',str(source),'commit','-qm','original')
        original=git('-C',str(source),'rev-parse','HEAD');git('-C',str(source),'tag','reviewed-version')
        (source/'version').write_text('later');git('-C',str(source),'commit','-qam','later')
        for number,ref in enumerate((original,'reviewed-version')):
            target=root/str(number)
            result=subprocess.run(['bash',str(ROOT/'docker/fetch-frappe-app.sh'),str(target),source.as_uri(),ref],capture_output=True)
            self.assertEqual(result.returncode,0,result.stderr.decode())
            self.assertEqual(git('-C',str(target),'rev-parse','HEAD'),original)
            self.assertEqual((target/'version').read_text(),'original')
            retry=subprocess.run(['bash',str(ROOT/'docker/fetch-frappe-app.sh'),str(target),source.as_uri(),ref],capture_output=True)
            self.assertNotEqual(retry.returncode,0)
            self.assertEqual((target/'version').read_text(),'original')

 def test_distinct_generated_secrets_and_crypto_shapes(self):
    import base64
    a,b=recovery.environment(),recovery.environment()
    self.assertEqual(a['MP_BRIDGE_DB_NAME'],'mushroomprocess_test')
    self.assertEqual(a['MP_BRIDGE_DB_USER'],'mushroomprocess_test')
    passwords=[v for k,v in a.items() if k.endswith('_DB_PASSWORD')]
    self.assertEqual(len(passwords),len(set(passwords)))
    self.assertNotEqual(a['N8N_ENCRYPTION_KEY'],b['N8N_ENCRYPTION_KEY'])
    self.assertEqual(len(bytes.fromhex(a['LIBRECHAT_CREDS_IV'])),16)
    self.assertEqual(len(base64.b64decode(a['TYMESLOT_DATA_ENCRYPTION_KEY'])),32)
    for key in ('ECWID_SECRET_TOKEN','CLOVER_ACCESS_TOKEN','OPENROUTER_KEY','ERPNEXT_API_SECRET',
                'MP_SHIPPING_USPS_CLIENT_SECRET','WOO_CATALOG_CONSUMER_SECRET',
                'COMMERCE_CATALOG_REQUESTS_TOKEN','COMMERCE_CATALOG_METADATA_TOKEN',
                'COMMERCE_ORDER_OPERATOR_TOKEN','COMMERCE_ORDER_DECISION_TOKEN',
                'OMNIGENT_DEVICE_CLIENT_SECRET','MAILFLOW_GOOGLE_CLIENT_SECRET',
                'RCLONE_REMOTE','REMOTE_BACKUP_ROOT','RCLONE_CONFIG_FILE'):
        self.assertEqual(a[key],'',key)
    for key,expected in {
        'MP_SYNC_ECWID_ENABLED':'false','MP_SYNC_SNAPSHOT_ENABLED':'false',
        'MP_SYNC_ERP_ENABLED':'false','MP_SYNC_WOO_ENABLED':'false',
        'MP_WOO_RECURRING_CLI_ENABLED':'false','MP_SHIPPING_USPS_ENABLED':'false',
        'MP_SHIPPING_USPS_PRODUCTION_AUTHORIZED':'false','COMMERCE_POSTAGE_ENABLED':'false',
        'DANK_WP_CUSTOMER_WEBHOOK_ENABLED':'0','DANK_MP_WOO_ENABLED':'0',
        'DANK_MP_CASH_ENABLED':'0','OMNIGENT_DEVICE_GRANT_ENABLED':'false',
    }.items():
        self.assertEqual(a[key],expected,key)

 def test_board_mounts_forbid_fallback_dir_creation_and_prepare_uses_isolated_fixtures(self):
    import json,yaml
    from unittest.mock import patch
    wp=yaml.safe_load((ROOT/'docker/docker-compose.wordpress.yml').read_text())
    binds=[m for m in wp['services']['rootedpsyche-wordpress']['volumes'] if isinstance(m,dict) and m.get('type')=='bind']
    self.assertEqual(len(binds),2)
    for mount in binds:
        self.assertTrue(mount['read_only'])
        self.assertFalse(mount['bind']['create_host_path'])
    with tempfile.TemporaryDirectory() as d:
        root=Path(d);output=root/'test-deploy';rallly=root/'rallly'
        rallly.mkdir()
        (rallly/'docker-compose.yml').write_text(yaml.safe_dump({
            'services':{'web':{'image':'lukevella/rallly:fixture','ports':['3000:3000']}},
            'volumes':{'acme-data':None},
        }))
        with patch.object(recovery,'upstream'), \
             patch.object(recovery.subprocess,'check_output',return_value='0'*40+'\n'):
            recovery.prepare(output,rallly_path=rallly,hostname_suffix='-test3',link_env=False)
        env=dict(line.split('=',1) for line in (output/'.env').read_text().splitlines() if '=' in line)
        self.assertEqual(env['ROOTEDPSYCHE_BOARD_MEETINGS_HOST_PATH'],str(output/'board-fixtures/meetings'))
        self.assertEqual(env['ROOTEDPSYCHE_BOARD_SUPPLEMENTS_HOST_PATH'],str(output/'board-fixtures/supplements'))
        self.assertTrue((output/'board-fixtures/meetings/README.txt').is_file())
        self.assertTrue((output/'listmonk-uploads').is_dir())
        self.assertEqual(env['MP_SYNC_WOO_BASE_URL'],'https://shop-test3.dankmushrooms.net')
        self.assertEqual(env['MP_REGULATED_BUSINESS_URL'],'https://www-test3.rootedpsyche.org')
        receipt=json.loads((output/'receipt.json').read_text())
        self.assertEqual(receipt['credential_isolation']['rclone_and_gdrive'],'absent-disabled')
        self.assertEqual(receipt['credential_isolation']['payments_and_usps'],'absent-disabled')

 def test_start_refuses_restored_target_and_records_failure_diagnostics(self):
    import json,subprocess
    from unittest.mock import patch
    with tempfile.TemporaryDirectory() as d:
        output=Path(d)/'deploy';output.mkdir()
        (output/'TEST_ENVIRONMENT').write_text('rootedops-full-test\n')
        (output/'DOCUMENSO_CERT_READY').write_text('ready\n')
        (output/'RESTORE_STARTED').write_text('started\n')
        with self.assertRaisesRegex(ValueError,'Refusing empty-install start'):
            recovery.start(output)
        (output/'RESTORE_STARTED').unlink()
        with patch.object(recovery,'validate'), \
             patch.object(recovery.subprocess,'run',side_effect=subprocess.CalledProcessError(2,['docker','compose'])):
            with self.assertRaisesRegex(RuntimeError,'startup-failure.json'):
                recovery.start(output)
        diag=json.loads((output/'startup-failure.json').read_text())
        self.assertEqual(diag['status'],'failed')
        self.assertEqual(diag['step'],'dank-wordpress-mu-preflight')
        self.assertEqual((output/'startup-failure.json').stat().st_mode&0o777,0o600)

 def test_linode_bootstrap_syntax_and_help(self):
    import subprocess
    subprocess.run(['bash','-n',str(ROOT/'linode_bootstrap.sh')],check=True)
    help_out=subprocess.check_output(['bash',str(ROOT/'linode_bootstrap.sh'),'--help'],text=True)
    self.assertIn('--hostname-suffix=-test3',help_out)
 def test_hostname_suffix_generation(self):
    default=recovery.hosts_for_suffix('-test')
    second=recovery.hosts_for_suffix('-test2')
    production=recovery.hosts_for_suffix('')
    self.assertEqual(default['erpnext'],'erp-test.dankmushrooms.net')
    self.assertEqual(second['erpnext'],'erp-test2.dankmushrooms.net')
    self.assertEqual(second['tymeslot'],'schedule-test2.rootedpsyche.org')
    self.assertEqual(production['erpnext'],'erp.dankmushrooms.net')
    self.assertEqual(production['rootedpsyche-wordpress'],'www.rootedpsyche.org')
    for suffix in ('test2','-bad_name','-','-Test'):
        with self.assertRaises(ValueError): recovery.hosts_for_suffix(suffix)
    with tempfile.TemporaryDirectory() as d:
        import json
        path=Path(d);(path/'receipt.json').write_text(json.dumps({'hostname_suffix':'-test2','hosts':second}))
        self.assertEqual(recovery.deployment_hosts(path),second)
 def test_private_write_refuses_overwrite(self):
    with tempfile.TemporaryDirectory() as directory:
        path=Path(directory)/'private/.env';recovery.private_write(path,'secret')
        self.assertEqual(path.stat().st_mode&0o777,0o600)
        with self.assertRaises(FileExistsError):recovery.private_write(path,'replacement')
        self.assertEqual(path.read_text(),'secret')
 def test_render_isolates_and_resolves_build_and_mount_paths(self):
    source=Path('/arbitrary/home/RootedOps/docker')
    config={'services':{'app':{'container_name':'production','build':{'context':'..'},'environment':{'FLAG':False},'ports':['8080:80'],'volumes':['../data:/data:rw','state:/state']}},'volumes':{'state':None}}
    result=recovery.transform(config,source,'test')
    app=result['services']['app']
    self.assertNotIn('container_name',app)
    self.assertEqual(app['ports'],['127.0.0.1:8080:80'])
    self.assertEqual(app['build']['context'],'/arbitrary/home/RootedOps')
    self.assertTrue(app['volumes'][0].startswith('/arbitrary/home/RootedOps/data:'))
    self.assertEqual(app['environment']['FLAG'],'false')
    self.assertTrue(result['networks']['default']['internal'])
    self.assertEqual(config['services']['app']['container_name'],'production')
 def test_all_declared_hosts_have_matching_vhosts(self):
    import re
    for name,host in recovery.HOSTS.items():
        path=ROOT/'nginx'/(name+'.conf')
        self.assertTrue(path.is_file(),str(path))
        self.assertIn(host,re.findall(r'server_name\s+([^;]+);',path.read_text())[0].split())
 def test_source_recovery_retains_required_tree_and_grav_retirement(self):
    import yaml
    for path in ('linode_bootstrap.sh','backup/backup-stack.sh','erpnext/apps/rootedops_commerce/pyproject.toml','.github/workflows/commerce-foundation.yml'):
        self.assertTrue((ROOT/path).is_file(),path)
    self.assertNotIn('grav',yaml.safe_load((ROOT/'docker/docker-compose.yml').read_text())['services'])
    self.assertFalse((ROOT/'nginx/grav.conf').exists())

class FullRestoreGuards(unittest.TestCase):
 def test_noninteractive_commands_close_stdin_without_discarding_sql_input(self):
    import subprocess
    from unittest.mock import patch
    import full_restore,commerce_restore
    with tempfile.TemporaryDirectory() as directory:
        path=Path(directory)
        for full in (True,False):
            obj=full_restore.Recovery(path/'test',path,['erpnext']) if full else commerce_restore.Restore(path/'test',path,{})
            with patch.object(subprocess,'run') as run:
                obj.dc(*(('core','run','--rm') if full else ('run','--rm')))
                self.assertEqual(run.call_args.kwargs['stdin'],subprocess.DEVNULL)
                obj.dc(*(('core','exec','-T') if full else ('exec','-T')),input=b'synthetic SQL')
                self.assertNotIn('stdin',run.call_args.kwargs)
                self.assertEqual(run.call_args.kwargs['input'],b'synthetic SQL')

 def test_compose_failure_does_not_expose_credential_arguments(self):
    import subprocess
    from unittest.mock import patch
    import full_restore,commerce_restore
    with tempfile.TemporaryDirectory() as directory:
        secret='synthetic-private-test-password'
        for full in (True,False):
            path=Path(directory)
            selected=full_restore.Recovery(path/'test',path,['erpnext']) if full else commerce_restore.Restore(path/'test',path,{})
            args=('core','exec') if full else ('exec',)
            with patch.object(subprocess,'run',side_effect=subprocess.CalledProcessError(1,['docker','exec','MYSQL_PWD='+secret])):
                with self.assertRaises(RuntimeError) as caught:selected.dc(*args,'-e','MYSQL_PWD='+secret)
            self.assertNotIn(secret,str(caught.exception))
            self.assertTrue(caught.exception.__suppress_context__)

 def test_redaction_acknowledgement_never_ignores_missing_or_changed_payloads(self):
    import hashlib
    import full_restore
    with tempfile.TemporaryDirectory() as directory:
        root=Path(directory);(root/'db').mkdir()
        payload=root/'db/mushroomprocess-bridge-postgres.sql.gz';payload.write_bytes(b'synthetic')
        manifest='0'*64+'  meta/.env\n'+hashlib.sha256(payload.read_bytes()).hexdigest()+'  db/'+payload.name+'\n'
        (root/'SHA256SUMS').write_text(manifest)
        selected=full_restore.Recovery(root/'test',root,['mushroomprocess'],allow_removed_secret_metadata=True)
        selected.verify_checksums()
        self.assertEqual(selected.removed_secret_metadata,['meta/.env'])
        self.assertEqual((root/'SHA256SUMS').read_text(),manifest)
        payload.write_bytes(b'tampered')
        with self.assertRaisesRegex(ValueError,'checksum mismatch'):selected.verify_checksums()
        payload.unlink()
        with self.assertRaisesRegex(ValueError,'Missing or unsafe'):selected.verify_checksums()
        (root/'SHA256SUMS').write_text('0'*64+'  meta/.env\n')
        with self.assertRaisesRegex(ValueError,'Selected payload'):selected.verify_checksums()

 def test_selected_recovery_requires_only_private_allowlisted_keys(self):
    import full_restore
    with tempfile.TemporaryDirectory() as directory:
        root=Path(directory)
        self.assertEqual(full_restore.Recovery(root/'test',root,['mushroomprocess','erpnext']).encryption_source(),{})
        keys=root/'keys';keys.write_text('N8N_ENCRYPTION_KEY=synthetic\n');keys.chmod(0o600)
        selected=full_restore.Recovery(root/'test',root,['n8n'],key_file=keys)
        self.assertEqual(selected.encryption_source(),{'N8N_ENCRYPTION_KEY':'synthetic'})
        keys.write_text('N8N_ENCRYPTION_KEY=synthetic\nCLOVER_ACCESS_TOKEN=unwanted\n')
        with self.assertRaisesRegex(ValueError,'exactly'):selected.encryption_source()
        keys.chmod(0o644)
        with self.assertRaisesRegex(ValueError,'private permissions'):selected.encryption_source()
        with self.assertRaises(ValueError):full_restore.Recovery(root/'test',root,key_file=keys)

 def test_component_selection_omits_unrelated_data_and_pending_queues(self):
    import full_restore
    with tempfile.TemporaryDirectory() as directory:
        root=Path(directory);backup=root/'backup';backup.mkdir()
        (backup/'volumes').mkdir();(backup/'bind_mounts').mkdir()
        for name in ('erpnext_apps.tgz','erpnext_sites.tgz','erpnext_logs.tgz','erpnext_redis_queue_data.tgz','rootedpsyche-wordpress-html.tgz','rallly-selfhosted_db-data.tgz'):
            (backup/'volumes'/name).touch()
        (backup/'bind_mounts/production-routing.tgz').touch()
        selected=full_restore.Recovery(root/'test',backup,['erpnext'])
        self.assertEqual({p.name for p in selected.archives('volumes','*.tgz')},{'erpnext_apps.tgz','erpnext_sites.tgz'})
        self.assertEqual(selected.bind_archives(),[])
        full=full_restore.Recovery(root/'test',backup)
        self.assertEqual(len(full.archives('volumes','*.tgz')),6)
        self.assertEqual(len(full.bind_archives()),1)
        with self.assertRaises(ValueError):full_restore.Recovery(root/'test',backup,[])
        with self.assertRaises(ValueError):full_restore.Recovery(root/'test',backup,['unknown'])

 def test_missing_selected_archive_or_source_site_refuses_before_mutation(self):
    from unittest.mock import patch
    import full_restore
    with tempfile.TemporaryDirectory() as directory:
        root=Path(directory);env=root/'test';backup=root/'backup';env.mkdir();backup.mkdir()
        (env/'TEST_ENVIRONMENT').write_text('rootedops-full-test\n')
        (backup/'SHA256SUMS').touch();(backup/'db').mkdir();(backup/'volumes').mkdir()
        selected=full_restore.Recovery(env,backup,['erpnext'])
        with patch.object(full_restore.subprocess,'run') as run:
            with self.assertRaisesRegex(ValueError,'Missing selected'):selected.run('erp.example.invalid')
            run.assert_not_called()
            for name in full_restore.COMPONENT_FILES['erpnext']:
                (backup/('db' if name.endswith('.sql.gz') else 'volumes')/name).touch()
            with self.assertRaisesRegex(ValueError,'source-site required'):selected.run(None)
            run.assert_not_called()
        self.assertFalse((env/'RESTORE_STARTED').exists())

 def test_erp_archive_rejects_missing_source_and_target_collisions(self):
    import tarfile
    import full_restore

    with tempfile.TemporaryDirectory() as directory:
        root=Path(directory)
        output=root/'test'
        output.mkdir()
        (output/'.env').write_text('ERPNEXT_SITE_NAME=erp-target.example.invalid\n')
        backup=root/'backup'
        (backup/'volumes').mkdir(parents=True)
        sites=backup/'volumes/erpnext_sites.tgz'
        source='erp-source.example.invalid'
        recovery=full_restore.Recovery(output,backup)
        with tarfile.open(sites,'w:gz') as archive:
            archive.addfile(tarfile.TarInfo('./'+source+'/site_config.json'))
        with self.assertRaisesRegex(ValueError,'exactly one'):
            recovery.validate_erp_sites('erp.old.example.invalid')
        with self.assertRaisesRegex(ValueError,'must differ'):
            recovery.validate_erp_sites('erp-target.example.invalid')
        recovery.validate_erp_sites(source)
        with tarfile.open(sites,'w:gz') as archive:
            archive.addfile(tarfile.TarInfo('./'+source+'/site_config.json'))
            archive.addfile(tarfile.TarInfo('./erp-target.example.invalid/private/file'))
        with self.assertRaisesRegex(ValueError,'already exists'):
            recovery.validate_erp_sites(source)

 def test_erp_archive_can_retain_only_the_generated_test_name(self):
    import json
    import tarfile
    import full_restore

    with tempfile.TemporaryDirectory() as directory:
        root=Path(directory)
        (root/'volumes').mkdir()
        site='erp-test3.dankmushrooms.net'
        (root/'.env').write_text('ERPNEXT_SITE_NAME='+site+'\n')
        receipt={'mode':'isolated-full-test','hostname_suffix':'-test3','hosts':{'erpnext':site}}
        (root/'receipt.json').write_text(json.dumps(receipt))
        with tarfile.open(root/'volumes/erpnext_sites.tgz','w:gz') as archive:
            archive.addfile(tarfile.TarInfo('./'+site+'/site_config.json'))
        recovery=full_restore.Recovery(root,root,retain_test_site=True)
        recovery.validate_erp_sites(site)
        with self.assertRaisesRegex(ValueError,'matching generated test site'):
            recovery.validate_erp_sites('erp.danks.store')
        (root/'.env').write_text('ERPNEXT_SITE_NAME=erp.danks.store\n')
        with self.assertRaisesRegex(ValueError,'matching generated test site'):
            recovery.validate_erp_sites('erp.danks.store')

 def test_selected_run_never_restores_other_services_or_copies_external_keys(self):
    import gzip,json
    from types import SimpleNamespace
    from unittest.mock import Mock
    import full_restore
    with tempfile.TemporaryDirectory() as directory:
        root=Path(directory);env=root/'test';backup=root/'backup';env.mkdir()
        for name in ('db','volumes','meta','bind_mounts'):(backup/name).mkdir(parents=True)
        (env/'.env').write_text('MP_BRIDGE_DB_NAME=mushroomprocess_test\nMP_BRIDGE_DB_USER=tester\nMP_BRIDGE_DB_PASSWORD=generated-test-password\nCLOVER_ACCESS_TOKEN=\nN8N_ENCRYPTION_KEY=generated-key\n')
        (backup/'meta/.env').write_text('MP_BRIDGE_DB_PASSWORD=old-source-password\nCLOVER_ACCESS_TOKEN=synthetic-source-token\nN8N_ENCRYPTION_KEY=synthetic-preserved-key\nAPPSMITH_ENCRYPTION_PASSWORD=synthetic-password\nAPPSMITH_ENCRYPTION_SALT=synthetic-salt\n')
        with gzip.open(backup/'db/mushroomprocess-bridge-postgres.sql.gz','wb') as f:f.write(b'-- synthetic empty dump\n')
        for name in ('erpnext-all-databases.sql.gz','rootedpsyche-wordpress-all-databases.sql.gz'):(backup/'db'/name).touch()
        for name in ('n8n_data.tgz','appsmith_stacks.tgz','rallly-selfhosted_db-data.tgz'):(backup/'volumes'/name).touch()
        keys=env/'decryption.keys';keys.write_text('N8N_ENCRYPTION_KEY=synthetic-preserved-key\nAPPSMITH_ENCRYPTION_PASSWORD=synthetic-password\nAPPSMITH_ENCRYPTION_SALT=synthetic-salt\n');keys.chmod(0o600)
        selected=full_restore.Recovery(env,backup,['mushroomprocess','n8n','appsmith'],key_file=keys)
        selected.preflight=Mock();selected.dc=Mock(return_value=SimpleNamespace(stdout=''))
        selected.ready=Mock();selected.sql=Mock();selected.volume=Mock()
        selected.run(None)
        self.assertEqual({c.args[3] for c in selected.volume.call_args_list},{'n8n_data.tgz','appsmith_stacks.tgz'})
        self.assertEqual([c.args[1] for c in selected.sql.call_args_list],['mushroomprocess-bridge-postgres.sql.gz'])
        self.assertEqual([c.args for c in selected.dc.call_args_list], [
            ('core','up','-d','--no-deps','mushroomprocess-bridge-postgres'),
            ('core','exec','-T','mushroomprocess-bridge-postgres','psql','-v','ON_ERROR_STOP=1',
             '-U','tester','-d','mushroomprocess_test','-c',full_restore.CARRIER_RESTORE_FENCE),
        ])
        values=full_restore.read_env(env/'.env')
        self.assertEqual(values['MP_BRIDGE_DB_PASSWORD'],'generated-test-password')
        self.assertEqual(values['CLOVER_ACCESS_TOKEN'],'')
        self.assertEqual(values['N8N_ENCRYPTION_KEY'],'synthetic-preserved-key')
        self.assertEqual(list((env/'restored-bind-mounts').iterdir()),[])
        report=json.loads((env/'restore-receipt.json').read_text())
        self.assertEqual(report['selected_components'],['appsmith','mushroomprocess','n8n'])
        self.assertFalse(report['apps_started'])

 def test_existing_host_is_refused_before_any_restore_mutation(self):
    from unittest.mock import patch
    import full_restore
    with tempfile.TemporaryDirectory() as directory:
        root=Path(directory);env=root/'test';backup=root/'backup';env.mkdir();backup.mkdir()
        (env/'TEST_ENVIRONMENT').write_text('rootedops-full-test\n')
        (backup/'SHA256SUMS').write_text('')
        recovery=full_restore.Recovery(env,backup)
        with patch.object(full_restore.subprocess,'run') as run, patch.object(full_restore.subprocess,'check_output',return_value='existing-container\n'):
            with self.assertRaisesRegex(ValueError,'new host'):
                recovery.run(None)
            self.assertFalse((env/'RESTORE_STARTED').exists())
            self.assertTrue(all(call.args[0][0]=='sha256sum' for call in run.call_args_list))
