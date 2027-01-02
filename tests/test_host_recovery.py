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
    # Production Compose preserves existing multi-volume ERP topology without silently
    # introducing a new erpnext_assets volume over live anonymous mounts (#239).
    self.assertNotIn('erpnext_assets',config['volumes'])
    apps_init_script=config['services']['erpnext-apps-init']['command'][0]
    self.assertIn('/out-apps/$$app',apps_init_script)
    self.assertNotIn('/out-apps/$app',apps_init_script)
    cfg_script=config['services']['erpnext-configurator']['command'][0]
    self.assertIn('sites/assets/rootedops_payroll',cfg_script)
    self.assertIn('sites/assets/rootedops_commerce',cfg_script)
    self.assertIn('webserver_host',cfg_script)
    self.assertIn('webserver_port',cfg_script)
    bootstrap_text=(ROOT/'docker/erpnext-bootstrap.sh').read_text()
    self.assertIn('webserver_host',bootstrap_text)
    self.assertIn('webserver_port',bootstrap_text)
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
        self.assertIn('@sha256:',env['ERPNEXT_BASE_IMAGE'])
        self.assertEqual(receipt['erpnext_pins']['assets_layout'],'image-baked-symlink')
        core_cfg=yaml.safe_load((output/'core.yml').read_text())
        self.assertNotIn('erpnext_assets',core_cfg.get('volumes') or {})

 def test_select_hosts_and_resume_port_validation(self):
    import json,socket,yaml
    from unittest.mock import patch
    hosts=recovery.hosts_for_suffix('-test3')
    selected=recovery.select_hosts(hosts,['erpnext','appsmith'])
    self.assertEqual(selected,{'erpnext':'erp-test3.dankmushrooms.net','appsmith':'appsmith-test3.dankmushrooms.net'})
    with self.assertRaisesRegex(ValueError,'Unknown service'):
        recovery.select_hosts(hosts,['not-a-service'])

    # Bind a live ephemeral loopback port and verify validate() rejects it normally,
    # rejects it when unowned under allow_running_owned=True, and accepts it only when
    # owned_published_ports() confirms it belongs to this deployment's running container.
    listener=socket.socket(socket.AF_INET,socket.SOCK_STREAM)
    listener.bind(('127.0.0.1',0))
    listener.listen(1)
    busy_port=listener.getsockname()[1]
    try:
        with tempfile.TemporaryDirectory() as d:
            output=Path(d)/'deploy';output.mkdir()
            (output/'TEST_ENVIRONMENT').write_text('rootedops-full-test\n')
            (output/'.env').write_text('')
            compose_path=output/'core.yml'
            compose_path.write_text(yaml.safe_dump({
                'name':'rootedops-full-test',
                'networks':{'default':{'internal':True}},
                'services':{'app':{'image':'alpine:3.20','ports':[f'127.0.0.1:{busy_port}:80']}},
            }))
            resolved=json.dumps({'services':{'app':{'ports':[{'protocol':'tcp','published':str(busy_port)}],'volumes':[]}}})
            with patch.object(recovery,'projects',return_value=[(output/'.env',compose_path,[])]), \
                 patch.object(recovery.subprocess,'run'), \
                 patch.object(recovery.subprocess,'check_output',return_value=resolved):
                with self.assertRaises(OSError):
                    recovery.validate(output,allow_running_owned=False)
                with patch.object(recovery,'owned_published_ports',return_value=set()):
                    with self.assertRaises(OSError):
                        recovery.validate(output,allow_running_owned=True)
                with patch.object(recovery,'owned_published_ports',return_value={('tcp',str(busy_port))}):
                    recovery.validate(output,allow_running_owned=True)
    finally:
        listener.close()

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

 def test_owned_published_ports_requires_exact_compose_config_provenance(self):
    import json,yaml
    from unittest.mock import patch
    with tempfile.TemporaryDirectory() as d:
        output=Path(d)/'deploy';output.mkdir()
        for fname,pname in (('core.yml','rootedops-full-test'),('rootedpsyche.yml','rootedpsyche-test'),
                            ('dank.yml','dank-store-test'),('tymeslot.yml','tymeslot-test')):
            (output/fname).write_text(yaml.safe_dump({'name':pname,'services':{}}))
        (output/'rallly').mkdir()
        (output/'rallly/compose.yml').write_text(yaml.safe_dump({'name':'rallly-test','services':{}}))
        foreign_container={
            'Config':{'Labels':{'com.docker.compose.project':'rootedops-full-test',
                                'com.docker.compose.project.config_files':'/other/deployment/core.yml'}},
            'NetworkSettings':{'Ports':{'80/tcp':[{'HostIp':'127.0.0.1','HostPort':'18081'}]}},
        }
        owned_container={
            'Config':{'Labels':{'com.docker.compose.project':'rootedops-full-test',
                                'com.docker.compose.project.config_files':str((output/'core.yml').resolve())}},
            'NetworkSettings':{'Ports':{'80/tcp':[{'HostIp':'127.0.0.1','HostPort':'18082'}]}},
        }
        def fake_out(cmd,text=True):
            if cmd[:2]==['docker','ps']:
                return 'cid1 cid2\n' if 'rootedops-full-test' in cmd[-1] else ''
            return json.dumps([foreign_container,owned_container])
        with patch.object(recovery.subprocess,'check_output',side_effect=fake_out):
            ports=recovery.owned_published_ports(output)
        self.assertIn(('tcp','18082'),ports)
        self.assertNotIn(('tcp','18081'),ports)

 def test_start_resume_skips_only_stages_with_verified_live_readback(self):
    import hashlib,json,yaml
    from unittest.mock import patch
    with tempfile.TemporaryDirectory() as d:
        output=Path(d)/'deploy';output.mkdir()
        (output/'TEST_ENVIRONMENT').write_text('rootedops-full-test\n')
        (output/'DOCUMENSO_CERT_READY').write_text('ready\n')
        (output/'receipt.json').write_text(json.dumps({'mode':'isolated-full-test','hostname_suffix':'-test3'})+'\n')
        (output/'.env').write_text('ERPNEXT_SITE_NAME=erp-test3.dankmushrooms.net\n')
        for fname,pname in (('core.yml','rootedops-full-test'),('rootedpsyche.yml','rootedpsyche-test'),
                            ('dank.yml','dank-store-test'),('tymeslot.yml','tymeslot-test')):
            (output/fname).write_text(yaml.safe_dump({'name':pname,'services':{'app':{'restart':'unless-stopped'}}}))
        (output/'rallly').mkdir()
        (output/'rallly/compose.yml').write_text(yaml.safe_dump({'name':'rallly-test','services':{'web':{'restart':'unless-stopped'}}}))
        rsha=hashlib.sha256((output/'receipt.json').read_bytes()).hexdigest()
        # Mark core-build and erpnext-bootstrap completed, but simulate live readback passing ONLY for core-build.
        recovery._write_stage_receipt(output,'core-build',rsha,'completed')
        recovery._write_stage_receipt(output,'erpnext-bootstrap',rsha,'completed')
        executed=[]
        def fake_run(cmd,check=False):
            executed.append(cmd)
        def fake_out(cmd,text=True,stderr=None):
            joined=' '.join(cmd)
            if 'images -q erpnext-backend' in joined:return 'sha256:img\n'
            if 'ps -q erpnext-db' in joined:return 'dbcid\n'
            if 'Health.Status' in joined:return 'healthy\n'
            if 'list-apps' in joined:return 'frappe\nerpnext\n'  # Missing 4 required apps -> readback MUST fail!
            return ''
        with patch.object(recovery,'validate'), \
             patch.object(recovery,'status'), \
             patch.object(recovery.subprocess,'run',side_effect=fake_run), \
             patch.object(recovery.subprocess,'check_output',side_effect=fake_out):
            recovery.start(output,resume=True)
        # core-build had completed receipt + valid image readback -> skipped!
        self.assertFalse(any(c[-1]=='build' for c in executed))
        # erpnext-bootstrap had completed receipt but incomplete 6-app readback -> re-executed!
        self.assertTrue(any('erpnext-bootstrap' in c for c in executed))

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
        from unittest.mock import patch
        selected=full_restore.Recovery(env,backup,['mushroomprocess','n8n','appsmith'],key_file=keys)
        selected.preflight=Mock();selected.dc=Mock(return_value=SimpleNamespace(stdout=''))
        selected.ready=Mock();selected.sql=Mock();selected.volume=Mock()
        with patch.object(full_restore,'fence_commerce_workers') as fence:
            selected.run(None)
        fence.assert_called_once_with(backup)
        self.assertEqual({c.args[3] for c in selected.volume.call_args_list},{'n8n_data.tgz','appsmith_stacks.tgz'})
        self.assertEqual([c.args[1] for c in selected.sql.call_args_list],['mushroomprocess-bridge-postgres.sql.gz'])
        self.assertEqual([c.args for c in selected.dc.call_args_list], [
            ('core','up','-d','--no-deps','mushroomprocess-bridge-postgres'),
            ('core','exec','-T','mushroomprocess-bridge-postgres','psql','-v','ON_ERROR_STOP=1',
             '-U','tester','-d','mushroomprocess_test','-c',full_restore.CARRIER_RESTORE_FENCE),
            ('core','exec','-T','mushroomprocess-bridge-postgres','psql','-v','ON_ERROR_STOP=1',
             '-U','tester','-d','mushroomprocess_test','-c',full_restore.LINK_ORIGIN_FENCE),
        ])
        values=full_restore.read_env(env/'.env')
        self.assertEqual(values['MP_BRIDGE_DB_PASSWORD'],'generated-test-password')
        self.assertEqual(values['CLOVER_ACCESS_TOKEN'],'')
        self.assertEqual(values['N8N_ENCRYPTION_KEY'],'synthetic-preserved-key')
        self.assertEqual(list((env/'restored-bind-mounts').iterdir()),[])
        report=json.loads((env/'restore-receipt.json').read_text())
        self.assertEqual(report['selected_components'],['appsmith','mushroomprocess','n8n'])
        self.assertFalse(report['apps_started'])
        self.assertIn('commerce_link_origins.py', report['link_origins'])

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


def uncovered_volumes(compose):
    """Declared volumes that recovery neither archives, dumps nor declares disposable (#369)."""
    import recovery_bundle as bundle
    archived={(service,target) for project,service,target,_ in bundle.VOLUME_SPECS if project=='core'}
    users={name:[] for name in compose['volumes']}
    for service,spec in compose['services'].items():
        for mount in spec.get('volumes',[]):
            source,target=mount.split(':')[:2] if isinstance(mount,str) else (mount.get('source'),mount['target'])
            if source in users:users[source].append((service,target))
    return [name for name,mounts in users.items() if not any(
        m in archived or m[0] in bundle.LIVE_DATABASES or m in bundle.DISPOSABLE_MOUNTS for m in mounts)]


class RecoveryCoverageTests(unittest.TestCase):
 # The nightly capture refuses a mount it cannot place. This finds it in the pull request instead.
 def test_every_declared_volume_is_captured(self):
    import yaml
    self.assertEqual([],uncovered_volumes(yaml.safe_load((ROOT/'docker/docker-compose.yml').read_text())))

 def test_a_forgotten_volume_is_found(self):
    compose={'volumes':{'erpnext_sites':None,'erpnext_extra':None},'services':{'erpnext-backend':{
        'volumes':['erpnext_sites:/home/frappe/frappe-bench/sites','erpnext_extra:/extra']}}}
    self.assertEqual(['erpnext_extra'],uncovered_volumes(compose))

 def test_every_erpnext_service_has_a_recorded_image(self):
    import recovery_bundle as bundle
    import yaml
    services={s for s in yaml.safe_load((ROOT/'docker/docker-compose.yml').read_text())['services'] if s.startswith('erpnext-')}
    # One-shot services run the backend's image, which prepare_images assigns to them.
    oneshot={'erpnext-apps-init','erpnext-configurator','erpnext-bootstrap'}
    self.assertEqual(services-oneshot,{s for _,s,_ in bundle.GROUPS['core'] if s.startswith('erpnext-')})
