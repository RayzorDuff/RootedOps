#!/usr/bin/env python3
"""Fresh-host full-stack test preparation for #22. Never reads production .env."""
import argparse
import base64
import copy
import fcntl
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import sys
import time
import yaml

ROOT=Path(__file__).resolve().parents[1]
RALLLY_REV='26927f4703b8b72f7df2947756e6a04ea9360f9b'
# Reviewed compatible upstream pins for clean isolated TestN ERPNext builds (#239).
# Existing production Compose keeps ERPNEXT_IMAGE_TAG without silent base upgrades.
ERPNEXT_BASE_IMAGE_PIN='frappe/erpnext:version-16@sha256:84fe6a72aad9f0c43dd3244c6e8c49365cee34c8f193b5d42ab2121a757b0a00'
ERPNEXT_HRMS_PIN='e1cfb4c16c6370ef857a32c7898effe4c5387c2d'
ERPNEXT_ESS_PIN='8c96161273541dce6a420489c32f402992f6634f'
# The templates remain -test; generated hostnames come from the deployment suffix.
DEFAULT_HOSTS={'erpnext':'erp-test.dankmushrooms.net','appsmith':'appsmith-test.dankmushrooms.net',
 'n8n':'n8n-test.dankmushrooms.net','nocodb':'nocodb-test.dankmushrooms.net',
 'documenso':'documenso-test.dankmushrooms.net','listmonk':'listmonk-test.dankmushrooms.net',
 'librechat':'ai-test.dankmushrooms.net','kids-ai':'kids-ai-test.dankmushrooms.net',
 'qr':'qr-test.dankmushrooms.net','dank-wordpress':'shop-test.dankmushrooms.net',
 'authentik':'auth-test.dankmushrooms.net','mailflow':'mail-test.dankmushrooms.net','omnigent':'omnigent-test.dankmushrooms.net',
 'rootedpsyche-wordpress':'www-test.rootedpsyche.org',
 'tymeslot':'schedule-test.rootedpsyche.org','rallly':'poll-test.rootedpsyche.org'}
HOSTS=DEFAULT_HOSTS.copy()


def hosts_for_suffix(suffix):
    if suffix and not re.fullmatch(r'-[a-z0-9]+(?:-[a-z0-9]+)*',suffix):
        raise ValueError('Hostname suffix must be empty or begin with - followed by lowercase letters/digits')
    return {name:host.replace('-test.',suffix+'.',1) for name,host in DEFAULT_HOSTS.items()}


def deployment_hosts(output):
    receipt=json.loads((output/'receipt.json').read_text())
    generated=hosts_for_suffix(receipt.get('hostname_suffix','-test'))
    legacy={key:host.replace('.dankmushrooms.net','.danks.store') for key,host in generated.items()}
    recorded=receipt.get('hosts')
    # Existing receipts predate the domain migration. Never silently retarget
    # their APIs/sites when upgrading source; newly generated receipts name hosts.
    if recorded is None:return legacy
    if not isinstance(recorded,dict) or not recorded or any(
        key not in generated or value not in (generated[key],legacy[key])
        for key,value in recorded.items()):
        raise ValueError('Invalid deployment receipt host inventory')
    return recorded

EXTERNAL=('ECWID_','CLOVER_','AIRTABLE_','REPORT_','GIVEBUTTER_','ERPNEXT_API_',
 'DOCUMENSO_API_TOKEN','NOCODB_API_TOKEN','LISTMONK_API_TOKEN','OPENROUTER_KEY','GITHUB_MCP_TOKEN',
 'TYMESLOT_GOOGLE_','SIGNATUREGATE_PAPER_DRIVE_FOLDER_ID',
 'MP_SHIPPING_USPS_','WOO_CATALOG_','WOO_AUTHORIZATION','COMMERCE_WOO_',
 'COMMERCE_CATALOG_','COMMERCE_ORDER_','COMMERCE_POSTAGE_','COMMERCE_LIVE_',
 'ERP_AUTHORIZATION','MP_SYNC_ERP_AUTHORIZATION','MP_SYNC_WOO_AUTHORIZATION',
 'OMNIGENT_DEVICE_CLIENT_SECRET','MAILFLOW_GOOGLE_',
 'RCLONE_REMOTE','REMOTE_BACKUP_ROOT','RCLONE_CONFIG_FILE')


def private_write(path,text):
    path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,'w') as stream:stream.write(text)


def template():
    # Template parsing is literal; never source a downloaded backup as shell code.
    values={}
    for line in (ROOT/'.env.example').read_text().splitlines():
        if line and not line.startswith('#') and '=' in line:
            key,value=line.split('=',1);values[key]=value.strip('"')
    return values


def environment():
    env=template()
    for key in env:
        if any(term in key for term in ('PASSWORD','SECRET','TOKEN','ENCRYPTION','CREDS_')):
            env[key]=secrets.token_hex(32 if not key.endswith('_IV') else 16)
        if key.startswith(EXTERNAL):env[key]=''
    env.update(NC_PUBLIC_URL='https://'+HOSTS['nocodb'],ERPNEXT_INSTALL_COMMERCE='1',
       DOCUMENSO_PUBLIC_URL='https://'+HOSTS['documenso'],
       LISTMONK_PUBLIC_URL='https://'+HOSTS['listmonk'],
       LIBRECHAT_PUBLIC_URL='https://'+HOSTS['librechat'],
       LIBRECHAT_KIDS_PUBLIC_URL='https://'+HOSTS['kids-ai'],
       MP_APP_LOTS_URL='https://'+HOSTS['appsmith']+'/app/mushroomprocess/your-lots-page-id',
       MP_APP_PRODUCTS_URL='https://'+HOSTS['appsmith']+'/app/mushroomprocess/products',
       MP_REGULATED_BUSINESS_URL='https://'+HOSTS['rootedpsyche-wordpress'],
       MINECRAFT_BEDWARS_HOST=HOSTS['erpnext'].replace('erp','minecraft',1),
       MP_BRIDGE_DB_NAME='mushroomprocess_test',MP_BRIDGE_DB_USER='mushroomprocess_test',
       ERPNEXT_BASE_IMAGE=ERPNEXT_BASE_IMAGE_PIN,
       ERPNEXT_HRMS_BRANCH=ERPNEXT_HRMS_PIN,
       ERPNEXT_ESS_BRANCH=ERPNEXT_ESS_PIN,
       ERPNEXT_SITE_NAME=HOSTS['erpnext'],ERPNEXT_PUBLIC_URL='https://'+HOSTS['erpnext'],
       N8N_HOST=HOSTS['n8n'],N8N_EDITOR_BASE_URL='https://'+HOSTS['n8n']+'/',
       WEBHOOK_URL='https://'+HOSTS['n8n']+'/',TYMESLOT_PUBLIC_HOST=HOSTS['tymeslot'],
       TYMESLOT_ENABLE_GOOGLE_AUTH='false',COMPOSE_PROFILES='',
       ROOTEDOPS_AUTHENTIK_PUBLIC_HOST=HOSTS['authentik'],
       OMNIGENT_DOMAIN=HOSTS['omnigent'],OMNIGENT_PUBLIC_HOST=HOSTS['omnigent'],
       OMNIGENT_OIDC_ISSUER='https://'+HOSTS['authentik']+'/application/o/omnigent/',
       OMNIGENT_OIDC_ORIGIN_HOST=HOSTS['authentik'],
       OMNIGENT_OIDC_CLIENT_ID='',OMNIGENT_OIDC_CLIENT_SECRET='',
       OMNIGENT_OIDC_ALLOWED_DOMAINS='',
       OMNIGENT_DEVICE_GRANT_ENABLED='false',OMNIGENT_DEVICE_CLIENT_SECRET='',
       MAILFLOW_APP_URL='https://'+HOSTS['mailflow'],
       MAILFLOW_GOOGLE_CLIENT_ID='',MAILFLOW_GOOGLE_CLIENT_SECRET='',MAILFLOW_GOOGLE_REDIRECT_URI='',
       MP_SYNC_ECWID_ENABLED='false',MP_SYNC_SNAPSHOT_ENABLED='false',
       MP_SYNC_ERP_ENABLED='false',MP_SYNC_WOO_ENABLED='false',
       MP_WOO_RECURRING_CLI_ENABLED='false',
       MP_SYNC_WOO_BASE_URL='https://'+HOSTS['dank-wordpress'],
       MP_SHIPPING_USPS_ENABLED='false',MP_SHIPPING_USPS_PRODUCTION_AUTHORIZED='false',
       MP_SHIPPING_USPS_TRACKING_ENABLED='false',MP_SHIPPING_USPS_PICKUP_ENABLED='false',
       MP_SHIPPING_USPS_PICKUP_PRODUCTION_AUTHORIZED='false',
       MP_SHIPPING_USPS_ADDRESS_VALIDATION_ENABLED='false',
       COMMERCE_EDITORIAL_ENABLED='0',COMMERCE_POSTAGE_ENABLED='false',
       COMMERCE_POSTAGE_AUTO_SUBMIT='false',
       DANK_WP_CUSTOMER_WEBHOOK_ENABLED='0',DANK_MP_WOO_ENABLED='0',
       DANK_MP_CASH_ENABLED='0',DANK_MP_WOO_CUTOFF='',
       BACKUP_PREFIX='rootedops-test',
       SCHEDULING_SMTP_USER='test@example.invalid',SCHEDULING_SMTP_PASSWORD=secrets.token_hex(16),
       DOCUMENSO_SMTP_HOST='mailpit',DOCUMENSO_SMTP_PORT='1025',DOCUMENSO_SMTP_USERNAME='',
       DOCUMENSO_SMTP_PASSWORD='',DOCUMENSO_SMTP_FROM_ADDRESS='test@example.invalid')
    env['TYMESLOT_SECRET_KEY_BASE']=base64.b64encode(secrets.token_bytes(64)).decode()
    env['TYMESLOT_DATA_ENCRYPTION_KEY']=base64.b64encode(secrets.token_bytes(32)).decode()
    return env


def upstream(path):
    if not path.exists():
        subprocess.run(['git','clone','https://github.com/lukevella/rallly-selfhosted.git',str(path)],check=True)
        subprocess.run(['git','-C',str(path),'checkout','--detach',RALLLY_REV],check=True)
    actual=subprocess.check_output(['git','-C',str(path),'rev-parse','HEAD'],text=True).strip()
    if actual!=RALLLY_REV:raise ValueError('Unexpected Rallly revision; use the pinned upstream checkout')


def disable_test_wordpress_cron(service):
    """Suppress request-triggered cron only in generated isolated test services."""
    environment=service.setdefault('environment',{})
    if not isinstance(environment,dict):
        raise ValueError('Expected a WordPress test environment mapping')
    extra=environment.get('WORDPRESS_CONFIG_EXTRA','')
    if not isinstance(extra,str):
        raise ValueError('Expected WordPress test configuration text')
    guard="define('DISABLE_WP_CRON', true);"
    if guard not in extra:
        environment['WORDPRESS_CONFIG_EXTRA']=guard+'\n'+extra


def transform(config,source, project):
    config=copy.deepcopy(config);config['name']=project
    config.pop('x-erpnext-image',None)
    # Keep service network membership and aliases, including optional mail/identity.
    # Replace every network definition so none can retain external egress/access.
    networks={'default',*config.get('networks',{})}
    config['networks']={name:{'internal':True} for name in networks}
    for name,service in list(config['services'].items()):
        # Compose may tokenize multiline initializer commands during rendering.
        # Bash must receive the entire script as its single -lc argument.
        if name in ('erpnext-apps-init','erpnext-configurator'):
            if service.get('entrypoint')!=['bash','-lc']:
                raise ValueError('Unexpected ERP initializer entrypoint: '+name)
            cmd=service.get('command')
            script=cmd if isinstance(cmd,str) else cmd[0] if isinstance(cmd,list) and len(cmd)==1 and isinstance(cmd[0],str) else None
            if not script or not script.strip():
                raise ValueError('Expected one ERP initializer script: '+name)
            service['entrypoint']=['bash','-lc',script]
            service['command']=[]
        service.pop('container_name',None)
        service.pop('labels',None)
        if name in ('rootedpsyche-wordpress','dank-wordpress'):
            disable_test_wordpress_cron(service)
        if isinstance(service.get('environment'),dict):
            service['environment']={k:('true' if v is True else 'false' if v is False else v) for k,v in service['environment'].items()}
        if 'build' in service:
            build=service['build'];build['context']=str((source/str(build['context'])).resolve())
        ports=[]
        for port in service.get('ports',[]):
            port=str(port)
            if not port.startswith('127.0.0.1:'):port='127.0.0.1:'+port
            ports.append(port)
        if ports:service['ports']=ports
        mounts=[]
        for mount in service.get('volumes',[]):
            if isinstance(mount,str):
                parts=mount.split(':')
                if parts[0].startswith('.'):
                    parts[0]=str((source/parts[0]).resolve())
                    mount=':'.join(parts)
                mounts.append(mount)
            else:
                if mount.get('type')=='bind' and str(mount.get('source','')).startswith('.'):
                    mount['source']=str((source/mount['source']).resolve())
                mounts.append(mount)
        if mounts:service['volumes']=mounts
    return config


def prepare(output,rallly_path=None,hostname_suffix="-test",link_env=True):
    global HOSTS
    HOSTS=hosts_for_suffix(hostname_suffix)
    output=output.resolve()
    if output.exists():raise ValueError('Destination exists; never overwrite test credentials')
    if link_env and os.path.lexists(ROOT/'.env'):raise ValueError('Use a clean checkout without a runtime .env (including dangling symlinks)')
    # Fail before writing credentials if required source/build context disappeared.
    required=['docker/documenso.Dockerfile','docker/erpnext-custom.Dockerfile','docker/erpnext-assets.sh','docker/erpnext-entrypoint.sh',
              'erpnext/apps/rootedops_commerce/pyproject.toml','backup/restore-stack.sh']
    for name in required:
        if not (ROOT/name).is_file():raise ValueError('Missing source dependency: '+name)
    rallly_path=(rallly_path or ROOT/'docker/scheduling/rallly-selfhosted').resolve()
    upstream(rallly_path)
    env=environment()
    output.mkdir(parents=True,mode=0o700)
    # Credential-free test installations never mount production Google Drive paths
    # or let Docker create fallback directories under /mnt/ (#148).
    board_fixtures=output/'board-fixtures'
    board_meetings=board_fixtures/'meetings'
    board_supplements=board_fixtures/'supplements'
    for directory in (board_fixtures,board_meetings,board_supplements):
        directory.mkdir(mode=0o755,exist_ok=True)
        directory.chmod(0o755)
    for directory in (board_meetings,board_supplements):
        marker=directory/'README.txt'
        marker.write_text('Google Drive / rclone remote storage is intentionally disabled in credential-free test environments (#148).\n')
        marker.chmod(0o644)
    listmonk_uploads=output/'listmonk-uploads'
    listmonk_uploads.mkdir(mode=0o755)
    listmonk_uploads.chmod(0o755)
    env['ROOTEDPSYCHE_BOARD_MEETINGS_HOST_PATH']=str(board_meetings)
    env['ROOTEDPSYCHE_BOARD_SUPPLEMENTS_HOST_PATH']=str(board_supplements)
    private_write(output/'.env','\n'.join(k+'='+str(v) for k,v in env.items())+'\n')
    private_write(output/'TEST_ENVIRONMENT','rootedops-full-test\n')
    certs=output/'certs';certs.mkdir(mode=0o700)
    secret_env=dict(os.environ,DOCUMENSO_TEST_SIGNING_PASSWORD=env['DOCUMENSO_SIGNING_PASSPHRASE'])
    subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-keyout',str(certs/'test.key'),'-out',str(certs/'test.crt'),'-days','30','-subj','/CN=RootedOps TEST ONLY'],check=True,capture_output=True)
    subprocess.run(['openssl','pkcs12','-export','-out',str(certs/'cert.p12'),'-inkey',str(certs/'test.key'),'-in',str(certs/'test.crt'),'-passout','env:DOCUMENSO_TEST_SIGNING_PASSWORD'],env=secret_env,check=True,capture_output=True)
    # Parent is private; allow the container's unprivileged UID to read the mounted P12.
    (certs/'cert.p12').chmod(0o644)
    private_write(output/'DOCUMENSO_CERT_READY','TEST signing certificate only; never production legal signatures.\n')
    if link_env:os.symlink(output/'.env',ROOT/'.env')
    sources=[('core',ROOT/'docker/docker-compose.yml','rootedops-full-test'),
             ('rootedpsyche',ROOT/'docker/docker-compose.wordpress.yml','rootedpsyche-test'),
             ('dank',ROOT/'docker/docker-compose.dank-wordpress.yml','dank-store-test'),
             ('tymeslot',ROOT/'docker/scheduling/tymeslot.compose.yml','tymeslot-test')]
    for name,path,project in sources:
        config=transform(yaml.safe_load(path.read_text()),path.parent,project)
        if name=='core':
            # Issue #22: use the pinned upstream release image; building floating main
            # under the legacy Node 20 Dockerfile breaks on upstream Node/npm changes.
            config['services']['documenso'].pop('build',None)
            config['services']['documenso']['image']='ghcr.io/documenso/documenso:v2.20.0'
            config['services']['documenso']['volumes'][0]=str(output/'certs/cert.p12')+':/opt/documenso/cert.p12:ro'
            config['services']['listmonk']['volumes']=[str(listmonk_uploads)+':/listmonk/uploads:rw']
            config['services'].pop('minecraft-bedwars',None) # explicit off; no automatic world creation
            config['services']['mailpit']={'image':'axllent/mailpit:v1.27','restart':'unless-stopped'}
        if name=='core':
            config['services']['erpnext-db']['healthcheck']['test']=['CMD-SHELL','healthcheck.sh --connect --innodb_initialized']
        if name=='tymeslot':
            config['services']['tymeslot']['environment'].update(SMTP_HOST='mailpit',SMTP_PORT='1025')
            config['services']['mailpit']={'image':'axllent/mailpit:v1.27','restart':'unless-stopped'}
        private_write(output/(name+'.yml'),yaml.safe_dump(config,sort_keys=False))
    # Rallly keeps its own credential file and pinned upstream compose/config.
    rallly=output/'rallly';rallly.mkdir(mode=0o700)
    r_env={'DOMAIN':HOSTS['rallly'],'PROXY_MODE':'external','WEB_PORT':'127.0.0.1:3003',
        'SECRET_PASSWORD':secrets.token_hex(32),'POSTGRES_PASSWORD':secrets.token_hex(32),
        'S3_ACCESS_KEY_ID':'GK'+secrets.token_hex(12),'S3_SECRET_ACCESS_KEY':secrets.token_hex(32),
        'GARAGE_RPC_SECRET':secrets.token_hex(32),'SMTP_HOST':'mailpit','SMTP_PORT':'1025',
        'SMTP_SECURE':'false',
        'SUPPORT_EMAIL':'support@example.invalid',
        'POSTGRES_VERSION':'18','POSTGRES_DATA_MOUNT':'/var/lib/postgresql'}
    private_write(rallly/'.env','\n'.join(k+'='+v for k,v in r_env.items())+'\n')
    config=transform(yaml.safe_load((rallly_path/'docker-compose.yml').read_text()),rallly_path,'rallly-test')
    config['services'].pop('traefik',None)
    config['volumes'].pop('acme-data',None)
    config['services']['web']['env_file']=[str(rallly/'.env')]
    config['services']['web']['ports']=['127.0.0.1:3003:3000']
    config['services']['mailpit']={'image':'axllent/mailpit:v1.27','restart':'unless-stopped'}
    private_write(rallly/'compose.yml',yaml.safe_dump(config,sort_keys=False))
    receipt={'schema_version':1,'source_commit':subprocess.check_output(['git','-C',str(ROOT),'rev-parse','HEAD'],text=True).strip(),
       'mode':'isolated-full-test','hostname_suffix':hostname_suffix,'hosts':HOSTS,'rallly_revision':RALLLY_REV,
       'erpnext_pins':{'base_image':ERPNEXT_BASE_IMAGE_PIN,'hrms':ERPNEXT_HRMS_PIN,'employee_self_service':ERPNEXT_ESS_PIN,'assets_layout':'image-baked-symlink'},
       'minecraft':'disabled',
       'outbound':'internal Docker networks; no production SMTP/OAuth/payment credentials',
       'credential_isolation':{
           'local_secrets':'generated',
           'external_oauth':'absent-disabled',
           'payments_and_usps':'absent-disabled',
           'rclone_and_gdrive':'absent-disabled',
           'external_email':'mailpit-sink-only',
           'ai_providers':'absent-disabled',
           'board_storage_mode':'isolated-empty-readonly-fixture',
       },
       'acceptance':'pending operator clean-host startup, restore and reboot validation'}
    private_write(output/'receipt.json',json.dumps(receipt,indent=2)+'\n')
    private_write(output/'README.txt','Issue #22 full-stack TEST configuration.\nNo services started. Credentials are private.\nRun: python3 scripts/host_recovery.py validate '+str(output)+'\nThen: python3 scripts/host_recovery.py start '+str(output)+'\nExternal integrations require operator configuration; see docs/operations/backup-and-recovery.md.\n')
    print('Prepared full-stack test configuration; no credentials printed or services started.')


def projects(output):
    for name in ('core','rootedpsyche','dank','tymeslot'):
        yield output/'.env',output/(name+'.yml'),[]
    yield output/'rallly/.env',output/'rallly/compose.yml',['--profile','bundled-db','--profile','bundled-storage']


def regeneration_guard(output):
    if output.is_symlink() or (output/'TEST_ENVIRONMENT').read_text().strip()!='rootedops-full-test':
        raise ValueError('Regeneration requires an existing isolated test deployment')
    receipt=json.loads((output/'receipt.json').read_text())
    if receipt.get('mode')!='isolated-full-test' or not receipt.get('hostname_suffix'):
        raise ValueError('Refusing regeneration of a production-named deployment')
    for marker in ('RESTORE_STARTED','restore-receipt.json','startup-receipt.json','backup-image-receipt.json'):
        if (output/marker).exists():raise ValueError('Regeneration forbidden after initialization/image preparation: '+marker)
    # This operation is for the clean recovery host only. Include stopped
    # containers and orphaned/unlabelled volumes, not just Compose ps output.
    for args in (['docker','ps','-aq'],['docker','volume','ls','-q']):
        if subprocess.check_output(args,text=True).strip():
            raise ValueError('Regeneration requires a host without containers or volumes')
    link=ROOT/'.env'
    if os.path.lexists(link) and (not link.is_symlink() or link.resolve()!=output/'.env'):
        raise ValueError('Repository .env must be absent or point to this test deployment')


def regenerate(output,hostname_suffix='-test',rallly_path=None):
    """Build privately before swapping; journal permits safe interrupted retry."""
    import fcntl
    output=output.absolute()
    if output.is_symlink():raise ValueError('Deployment symlinks are forbidden')
    output=output.resolve()
    if not hostname_suffix:raise ValueError('Regeneration requires a nonempty test hostname suffix')
    hosts_for_suffix(hostname_suffix)
    journal=output.parent/(output.name+'-regeneration.json')
    lock=output.parent/(output.name+'-regeneration.lock')
    with lock.open('a') as stream:
        lock.chmod(0o600)
        fcntl.flock(stream,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if journal.exists():
            transaction=json.loads(journal.read_text())
            prior=Path(transaction['prior'])
            if transaction['output']!=str(output) or prior.parent!=output.parent or not prior.name.startswith(output.name+'-prior-'):
                raise ValueError('Invalid regeneration journal; inspect manually')
            # A crash may leave old output renamed but the staged replacement
            # not yet installed. Retain the archive while restoring the old view.
            if not output.exists() and prior.is_dir():shutil.copytree(prior,output,symlinks=True)
            regeneration_guard(output)
            journal.unlink()
        regeneration_guard(output)
        owner=output.stat()
        token=secrets.token_hex(8)
        stage=output.parent/(output.name+'-staging-'+token)
        prior=output.parent/(output.name+'-prior-'+token)
        try:
            prepare(stage,rallly_path=rallly_path,hostname_suffix=hostname_suffix,link_env=False)
            # Generated absolute binds/env paths must refer to the final directory.
            for path in (stage/'.env',stage/'README.txt',stage/'rallly/.env',stage/'rallly/compose.yml',*stage.glob('*.yml')):
                path.write_text(path.read_text().replace(str(stage),str(output)))
            if os.geteuid()==0:
                for path in [stage,*stage.rglob('*')]:os.chown(path,owner.st_uid,owner.st_gid,follow_symlinks=False)
            private_write(journal,json.dumps({'output':str(output),'prior':str(prior),'stage':str(stage)})+'\n')
            regeneration_guard(output)
            output.rename(prior)
            stage.rename(output)
            validate(output)
            link=ROOT/'.env'
            if not os.path.lexists(link):link.symlink_to(output/'.env')
            journal.unlink()
        except BaseException:
            # Keep failed credentials/config for diagnosis; never delete private
            # state or overwrite the original archive. Retry starts from old state.
            if prior.exists():
                if output.exists():output.rename(output.parent/(output.name+'-failed-'+token))
                shutil.copytree(prior,output,symlinks=True)
            if journal.exists():journal.unlink()
            raise
    print('Regenerated and validated isolated test configuration; prior private configuration retained at '+str(prior))


def command(env,path,profiles):return ['docker','compose','--env-file',str(env),'-f',str(path),*profiles]


def owned_published_ports(output):
    """Return {(protocol, published_port_str)} bound by running containers with verified deployment provenance.

    Matching only ``com.docker.compose.project`` is insufficient: every matched
    container must also carry ``com.docker.compose.project.config_files`` naming
    this deployment's exact resolved Compose file path.
    """
    owned=set()
    expected_config_by_project={}
    for _,path,_ in projects(output):
        config=yaml.safe_load(path.read_text())
        if config.get('name'):
            expected_config_by_project[config['name']]=str(path.resolve())
    for project,expected_cfg in sorted(expected_config_by_project.items()):
        ids=subprocess.check_output(['docker','ps','-q','--filter','label=com.docker.compose.project='+project],text=True).split()
        if not ids:continue
        for container in json.loads(subprocess.check_output(['docker','inspect',*ids],text=True)):
            labels=(container.get('Config') or {}).get('Labels') or {}
            raw_cfgs=labels.get('com.docker.compose.project.config_files','')
            cfg_paths={str(Path(p.strip()).resolve(strict=False)) for p in raw_cfgs.split(',') if p.strip()}
            if expected_cfg not in cfg_paths:
                continue
            bindings=(container.get('NetworkSettings') or {}).get('Ports') or {}
            for container_port,host_bindings in bindings.items():
                proto=container_port.split('/',1)[1] if '/' in container_port else 'tcp'
                for entry in host_bindings or []:
                    if entry.get('HostIp')=='127.0.0.1' and entry.get('HostPort'):
                        owned.add((proto,str(entry['HostPort'])))
    return owned


def validate(output,allow_running_owned=False):
    if (output/'TEST_ENVIRONMENT').read_text().strip()!='rootedops-full-test':raise ValueError('Not a test environment')
    used=set()
    owned_ports=owned_published_ports(output) if allow_running_owned else set()
    for env,path,profiles in projects(output):
        config=yaml.safe_load(path.read_text())
        if not config.get('networks') or any(n.get('internal') is not True or n.get('external') for n in config['networks'].values()):raise ValueError('External egress forbidden on every network')
        for service in config['services'].values():
            for port in service.get('ports',[]):
                if not str(port).startswith('127.0.0.1:'):raise ValueError('Non-loopback port')
        # Docker performs exact interpolation/format validation without printing secrets.
        subprocess.run(command(env,path,profiles)+['config','--quiet'],check=True)
        resolved=json.loads(subprocess.check_output(command(env,path,profiles)+['config','--format','json']))
        for service in resolved['services'].values():
            entrypoint=service.get('entrypoint') or []
            if entrypoint[:2]==['bash','-lc']:
                # Accepted forms: one shell script in argv[2] with no command,
                # or a two-item entrypoint with a one-element command.
                cmd=service.get('command',[])
                valid=(len(entrypoint)==3 and isinstance(entrypoint[2],str) and not cmd) or (len(entrypoint)==2 and len(cmd)==1)
                if not valid:raise ValueError('Shell initializer must receive exactly one script argument')
            for port in service.get('ports',[]):
                key=(port.get('protocol','tcp'),str(port['published']))
                if key in used:raise ValueError('Duplicate host port: '+str(key))
                used.add(key)
                sock=socket.socket(socket.AF_INET,socket.SOCK_DGRAM if key[0]=='udp' else socket.SOCK_STREAM)
                try:sock.bind(('127.0.0.1',int(key[1])))
                except OSError:
                    if allow_running_owned and key in owned_ports:
                        continue
                    raise
                finally:sock.close()
            for mount in service.get('volumes',[]):
                if mount['type']=='bind':
                    source=Path(mount['source'])
                    no_create=isinstance(mount.get('bind'),dict) and mount['bind'].get('create_host_path') is False
                    # Explicit setup paths and create_host_path:false/remote mounts must exist;
                    # never let Docker invent fallback directories for certs, plugins or rclone mounts (#148).
                    if not source.exists() and (no_create or source.suffix or source.name.endswith('certs') or str(source).startswith('/mnt/')):
                        raise ValueError('Missing bind source: '+str(source))
    print('Compose interpolation, isolation, unique/available ports and bind sources validated.')


def _write_failure_diagnostic(output,step,detail,returncode=None):
    diag={'status':'failed','step':step,'detail':detail,'returncode':returncode,
          'timestamp_utc':time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime()),
          'next_action':'Inspect failed service logs; preserve partial state and volumes, fix the cause, then continue with `host_recovery.py start <output> --resume`.'}
    path=output/'startup-failure.json'
    temporary=path.with_suffix('.new')
    if temporary.exists():temporary.unlink()
    private_write(temporary,json.dumps(diag,indent=2)+'\n')
    temporary.replace(path)


def _stage_receipt_path(output,step):
    return output/'start-stages'/(step+'.json')


def _write_stage_receipt(output,step,receipt_sha,status_label,readback=None):
    path=_stage_receipt_path(output,step)
    path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    temporary=path.with_suffix('.new')
    if temporary.exists():temporary.unlink()
    payload={'step':step,'receipt_sha256':receipt_sha,'status':status_label,
             'timestamp_utc':time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime()),
             'readback':readback or {}}
    private_write(temporary,json.dumps(payload,indent=2,sort_keys=True)+'\n')
    temporary.replace(path)


def _stage_verified_complete(output,step,receipt_sha,readback_fn):
    path=_stage_receipt_path(output,step)
    if not path.is_file():return False
    try:
        prior=json.loads(path.read_text())
    except ValueError:
        return False
    if prior.get('status')!='completed' or prior.get('receipt_sha256')!=receipt_sha:
        return False
    try:
        return bool(readback_fn())
    except (subprocess.SubprocessError,OSError,ValueError):
        return False


def _erp_six_apps_verified(core,output):
    site=None
    env_file=output/'.env'
    if env_file.is_file():
        for line in env_file.read_text().splitlines():
            if line.startswith('ERPNEXT_SITE_NAME='):
                site=line.split('=',1)[1].strip().strip('"\'')
                break
    if not site:return False
    out=subprocess.check_output(core+['exec','-T','erpnext-backend','bench','--site',site,'list-apps'],text=True,stderr=subprocess.DEVNULL)
    installed={line.split()[0] for line in out.splitlines() if line.strip()}
    required={'frappe','erpnext','hrms','employee_self_service','rootedops_payroll','rootedops_commerce'}
    return required<=installed


def _project_running_with_provenance(path):
    config=yaml.safe_load(path.read_text())
    project=config.get('name')
    if not project:return False
    expected_cfg=str(path.resolve())
    ids=subprocess.check_output(['docker','ps','-q','--filter','label=com.docker.compose.project='+project],text=True).split()
    if not ids:return False
    inspected=json.loads(subprocess.check_output(['docker','inspect',*ids],text=True))
    running_services=set()
    for c in inspected:
        labels=(c.get('Config') or {}).get('Labels') or {}
        cfgs={str(Path(p.strip()).resolve(strict=False)) for p in labels.get('com.docker.compose.project.config_files','').split(',') if p.strip()}
        if expected_cfg not in cfgs:return False
        if (c.get('State') or {}).get('Status')=='running':
            svc=labels.get('com.docker.compose.service')
            if svc:running_services.add(svc)
    expected_long_running={name for name,svc in config.get('services',{}).items() if svc.get('restart')!='no' and not svc.get('profiles')}
    return bool(expected_long_running) and expected_long_running<=running_services


def start(output,resume=False):
    if (output/'RESTORE_STARTED').exists():
        raise ValueError('Refusing empty-install start on a restored environment; use the reviewed service-by-service restore plan instead')
    lock_path=output/'start.lock'
    lock_fd=os.open(lock_path,os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600)
    try:
        try:
            fcntl.flock(lock_fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError('Another host_recovery.py start is already running for '+str(output)) from None
        validate(output,allow_running_owned=resume)
        receipt_path=output/'receipt.json'
        receipt_sha=hashlib.sha256(receipt_path.read_bytes()).hexdigest() if receipt_path.is_file() else 'no-receipt'

        def run_step(step,cmd,readback_fn=None):
            if resume and readback_fn is not None and _stage_verified_complete(output,step,receipt_sha,readback_fn):
                return
            _write_stage_receipt(output,step,receipt_sha,'in_progress')
            try:
                subprocess.run(cmd,check=True)
            except subprocess.CalledProcessError as exc:
                _write_stage_receipt(output,step,receipt_sha,'failed',{'returncode':exc.returncode})
                _write_failure_diagnostic(output,step,f'Step {step!r} exited with status {exc.returncode}',exc.returncode)
                raise RuntimeError(f'Clean-install step {step!r} failed (exit {exc.returncode}); diagnostics written to {output / "startup-failure.json"}') from None
            _write_stage_receipt(output,step,receipt_sha,'completed')

        run_step('dank-wordpress-mu-preflight',['bash',str(ROOT/'scripts/dank-wordpress-mu-preflight.sh'),'--prepare'])
        if not (output/'DOCUMENSO_CERT_READY').exists():raise ValueError('Generate the test signing certificate before startup; see runbook')
        # Builds occur before any application initialization. Heavy full-stack builds need capacity.
        env,path,profiles=next(projects(output))
        core=command(env,path,profiles)
        run_step('core-build',core+['build'],readback_fn=lambda:bool(subprocess.check_output(core+['images','-q','erpnext-backend'],text=True,stderr=subprocess.DEVNULL).strip()))
        def db_healthy():
            cid=subprocess.check_output(core+['ps','-q','erpnext-db'],text=True).strip()
            return bool(cid and subprocess.check_output(['docker','inspect','-f','{{.State.Health.Status}}',cid],text=True).strip()=='healthy')
        run_step('erpnext-dependencies-up',core+['up','-d','erpnext-db','erpnext-redis-cache','erpnext-redis-queue'],readback_fn=db_healthy)
        for _ in range(120):
            if db_healthy():break
            time.sleep(2)
        else:
            _write_failure_diagnostic(output,'erpnext-db-ready','Timed out waiting for erpnext-db healthy status')
            raise RuntimeError('ERP MariaDB readiness failed; applications were not started')
        erp_verified=lambda:_erp_six_apps_verified(core,output)
        for service in ('erpnext-apps-init','erpnext-configurator'):
            run_step(service,core+['run','--rm','--no-deps',service],readback_fn=erp_verified)
        run_step('erpnext-bootstrap',core+['--profile','erpnext-init','run','--rm','--no-deps','erpnext-bootstrap'],readback_fn=erp_verified)
        for env,path,profiles in projects(output):
            run_step('project-up-'+path.stem,command(env,path,profiles)+['up','-d'],readback_fn=lambda p=path:_project_running_with_provenance(p))
        status(output)
        failure_receipt=output/'startup-failure.json'
        if resume and failure_receipt.exists():
            # Archive prior failure receipt privately instead of deleting evidence.
            archived=output/('startup-failure-resolved-'+time.strftime('%Y%m%dT%H%M%SZ',time.gmtime())+'.json')
            failure_receipt.rename(archived)
        print('Startup commands completed. Verify application setup, health and reboot receipt before acceptance.')
    finally:
        os.close(lock_fd)


def dns(expected,exports,live=False,hosts=None):
    ipaddress.ip_address(expected)
    addresses={}
    for path in exports:
        for line in path.read_text().splitlines():
            m=re.match(r'^(\S+)\s+\d+\s+IN\s+(A|AAAA)\s+(\S+)',line)
            if m:addresses.setdefault(m[1].rstrip('.'),[]).append(m[3])
    report={host:{'export_addresses':addresses.get(host,[]),'matches_expected':addresses.get(host)==[expected]} for host in (hosts or HOSTS).values()}
    if live:
        for host,row in report.items():
            try:current=sorted({a[4][0] for a in socket.getaddrinfo(host,None,type=socket.SOCK_STREAM)})
            except socket.gaierror:current=[]
            row['live_addresses']=current
            row['matches_expected']=current==[expected]
    print(json.dumps(report,indent=2))
    return all(r['matches_expected'] for r in report.values())


def status(output):
    result={'projects':{},'manual_checks':['authenticated setup','data inventories','host reboot','restore round-trip']}
    for env,path,profiles in projects(output):
        rows=subprocess.check_output(command(env,path,profiles)+['ps','--all','--format','json'],text=True).strip()
        try:data=json.loads(rows) if rows else []
        except json.JSONDecodeError:data=[json.loads(line) for line in rows.splitlines()]
        if isinstance(data,dict):data=[data]
        result['projects'][path.stem]=[{k:row.get(k) for k in ('Service','State','Health','ExitCode')} for row in data]
    path=output/'startup-receipt.json'
    temporary=path.with_suffix('.new');private_write(temporary,json.dumps(result,indent=2)+'\n');temporary.replace(path)
    print(json.dumps(result,indent=2))


def rendered_vhosts(hosts,private_upstreams=None):
    import http.client
    overrides=private_upstreams or {}
    if set(overrides)-set(hosts):raise ValueError('Unknown private upstream service')
    rendered={}
    for name in hosts:
        source=ROOT/'nginx'/(name+'.conf')
        content=source.read_text().replace('http://localhost:','http://127.0.0.1:')
        for key,default_host in DEFAULT_HOSTS.items():content=content.replace(default_host,hosts.get(key,default_host))
        addresses=set(re.findall(r'proxy_pass\s+http://(127\.0\.0\.1:[0-9]+)',content))
        if not addresses:raise ValueError('Missing private upstream for '+name)
        if name in overrides:
            address=overrides[name]
            if not isinstance(address,str) or not re.fullmatch(r'127\.0\.0\.1:[0-9]+',address) or not 1<=int(address.split(':')[1])<=65535:
                raise ValueError('Private upstream override must be a loopback address/port')
            if len(addresses)!=1:raise ValueError('Ambiguous private upstream replacement')
            content=content.replace(next(iter(addresses)),address);addresses={address}
        for address in addresses:
            connection=http.client.HTTPConnection('127.0.0.1',int(address.split(':')[1]),timeout=5)
            try:
                connection.request('HEAD','/',headers={'Host':hosts[name]})
                response=connection.getresponse()
                if not 200<=response.status<500:raise ValueError('Upstream is not ready')
            except (OSError,http.client.HTTPException,ValueError):
                raise ValueError('Private HTTP upstream preflight failed for '+name) from None
            finally:connection.close()
        rendered[source.name]=content
    return rendered


def select_hosts(hosts,services=None):
    if not services:return hosts
    unknown=sorted(set(services)-set(hosts))
    if unknown:raise ValueError('Unknown service(s): '+', '.join(unknown))
    return {name:hosts[name] for name in services}


def publish(output,expected,email,confirmed,private_upstreams=None,services=None):
    if not confirmed:raise ValueError('Configure initial accounts through SSH tunnels before publishing')
    hosts=select_hosts(deployment_hosts(output),services)
    if not dns(expected,[],live=True,hosts=hosts):raise ValueError('All live A/AAAA records must match the new test host before TLS')
    # Probe every actual HTTP path before writing any vhost or requesting TLS.
    rendered=rendered_vhosts(hosts,private_upstreams)
    for name in hosts:
        source=ROOT/'nginx'/(name+'.conf')
        if name=='dank-wordpress':source=ROOT/'nginx/dank-wordpress.conf'
        if name=='librechat':source=ROOT/'nginx/librechat.conf'
        if name=='kids-ai':source=ROOT/'nginx/kids-ai.conf'
        if not source.exists():raise ValueError('Missing vhost: '+str(source))
        destination=Path('/etc/nginx/sites-available')/source.name
        if destination.exists():raise ValueError('Do not overwrite installed vhosts: '+str(destination))
    import shutil
    for name in hosts:
        source=ROOT/'nginx'/(name+'.conf')
        destination=Path('/etc/nginx/sites-available')/source.name
        destination.write_text(rendered[source.name])
        (Path('/etc/nginx/sites-enabled')/source.name).symlink_to(destination)
    subprocess.run(['nginx','-t'],check=True)
    subprocess.run(['systemctl','reload','nginx'],check=True)
    args=['certbot','--nginx','--non-interactive','--agree-tos','--email',email,'--redirect']
    for host in hosts.values():args+=['-d',host]
    subprocess.run(args,check=True)
    subprocess.run(['certbot','renew','--dry-run'],check=True)


if __name__=='__main__':
    if len(sys.argv)>=2 and sys.argv[1] in ('deploy-plan','deploy-apply','deploy-verify','deploy-activate','deploy-fence'):
        sys.path.insert(0,str(ROOT/'scripts'))
        import deployment_orchestrator
        raise SystemExit(deployment_orchestrator.main([sys.argv[1].removeprefix('deploy-'),*sys.argv[2:]]))
    p=argparse.ArgumentParser(description=__doc__);s=p.add_subparsers(dest='action',required=True)
    for action in ('prepare','regenerate','validate','start','status'):
        q=s.add_parser(action);q.add_argument('output',type=Path)
    s.choices['validate'].add_argument('--allow-running-owned',action='store_true',help='Allow loopback ports already bound by running containers owned by this deployment')
    s.choices['start'].add_argument('--resume',action='store_true',help='Resume after partial clean-install failure; allows ports held by own running containers')
    q=s.add_parser('dns');q.add_argument('--deployment',type=Path,default=ROOT/'.test-deployment');q.add_argument('--expected-ip',required=True);q.add_argument('exports',nargs='*',type=Path);q.add_argument('--live',action='store_true');q.add_argument('--services',nargs='+',default=None,help='Optional subset of service keys to verify')
    q=s.add_parser('publish');q.add_argument('output',type=Path);q.add_argument('--expected-ip',required=True);q.add_argument('--email',required=True);q.add_argument('--accounts-configured',action='store_true');q.add_argument('--services',nargs='+',default=None,help='Optional subset of active services to publish')
    q.add_argument('--private-upstreams',type=Path,help='Optional JSON service-to-loopback relay addresses; every HTTP upstream is probed before publication')
    s.choices['prepare'].add_argument('--hostname-suffix',default='-test')
    s.choices['prepare'].add_argument('--rallly-path',type=Path,default=None)
    s.choices['regenerate'].add_argument('--hostname-suffix',required=True)
    s.choices['regenerate'].add_argument('--rallly-path',type=Path,default=None)
    a=p.parse_args()
    if a.action=='dns':raise SystemExit(0 if dns(a.expected_ip,a.exports,a.live,hosts=select_hosts(deployment_hosts(a.deployment.resolve()),a.services)) else 1)
    if a.action=='publish':publish(a.output.resolve(),a.expected_ip,a.email,a.accounts_configured,json.loads(a.private_upstreams.read_text()) if a.private_upstreams else None,services=a.services)
    elif a.action=='prepare':prepare(a.output.resolve(),rallly_path=a.rallly_path,hostname_suffix=a.hostname_suffix)
    elif a.action=='regenerate':regenerate(a.output.absolute(),hostname_suffix=a.hostname_suffix,rallly_path=a.rallly_path)
    elif a.action=='validate':validate(a.output.resolve(),allow_running_owned=a.allow_running_owned)
    elif a.action=='start':start(a.output.resolve(),resume=a.resume)
    else:globals()[a.action](a.output.resolve())
