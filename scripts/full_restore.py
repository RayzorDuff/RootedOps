#!/usr/bin/env python3
"""Fresh-host full or selected commerce restore; internal test networks only."""
import argparse
import gzip
import hashlib
import json
import os
from pathlib import Path
import posixpath
import re
import subprocess
import tarfile
import time
import yaml
from host_recovery import ROOT,projects,command,deployment_hosts
from commerce_restore import CARRIER_RESTORE_FENCE,LINK_ORIGIN_FENCE,fence_commerce_workers,read_env,copy_counts,copy_count_query

# One archive contract is shared with the nightly producer.
from recovery_bundle import (VOLUME_SPECS as VOLUMES, PG,
                             prepare_images, verify_images)

LOCAL_KEYS=('N8N_ENCRYPTION_KEY','APPSMITH_ENCRYPTION_PASSWORD','APPSMITH_ENCRYPTION_SALT',
 'TYMESLOT_DATA_ENCRYPTION_KEY','TYMESLOT_SECRET_KEY_BASE','TYMESLOT_GOOGLE_STATE_SECRET',
 'LIBRECHAT_CREDS_KEY','LIBRECHAT_CREDS_IV','LIBRECHAT_KIDS_CREDS_KEY','LIBRECHAT_KIDS_CREDS_IV',
 'DOCUMENSO_ENCRYPTION_KEY','DOCUMENSO_ENCRYPTION_SECONDARY_KEY','NC_AUTH_JWT_SECRET',
 'ROOTEDOPS_AUTHENTIK_SECRET_KEY','MAILFLOW_ENCRYPTION_KEY','MAILFLOW_SESSION_SECRET')

# These optional schemas have fixed identities in Compose, unlike the core
# databases whose names/users are configurable. Do not require invented env keys.
OPTIONAL_PG={'authentik-postgres':('authentik','authentik'),
             'mailflow-postgres':('mailflow','mailflow'),
             'omnigent-postgres':('omnigent','omnigent')}
GROUP_KEYS={'authentik':('ROOTEDOPS_AUTHENTIK_SECRET_KEY',),
            'mailflow':('MAILFLOW_ENCRYPTION_KEY','MAILFLOW_SESSION_SECRET'),
            'omnigent':('OMNIGENT_DB_PASSWORD',)}

COMMERCE_COMPONENTS=('mushroomprocess','erpnext','appsmith','n8n','dank-wordpress')
COMPONENT_FILES={
 'mushroomprocess':{'mushroomprocess-bridge-postgres.sql.gz'},
 'erpnext':{'erpnext-all-databases.sql.gz','erpnext_sites.tgz','erpnext_apps.tgz'},
 'appsmith':{'appsmith_stacks.tgz'},'n8n':{'n8n_data.tgz'},
 'dank-wordpress':{'dank-wordpress-all-databases.sql.gz','dank-wordpress-html.tgz'}}
COMPONENT_KEYS={'appsmith':{'APPSMITH_ENCRYPTION_PASSWORD','APPSMITH_ENCRYPTION_SALT'},
 'n8n':{'N8N_ENCRYPTION_KEY'}}
REMOVABLE_SECRET_METADATA={'meta/.env','bind_mounts/rallly-selfhosted-env.tgz'}


def write_env(path,values):
    temporary=path.with_suffix('.new')
    fd=os.open(temporary,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,'w') as f:
        for k,v in values.items():
            # Compose dotenv supports single-quoted literal values; reject multiline records.
            if '\n' in v or '\r' in v:raise ValueError('Multiline secret requires manual configuration')
            f.write(k+"='"+v.replace("'","\\'")+"'\n")
    temporary.replace(path)


class Recovery:
 def __init__(self,output,backup,components=None,key_file=None,allow_removed_secret_metadata=False,retain_test_site=False):
    self.output,self.backup=output.resolve(),backup.resolve()
    self.components=None if components is None else frozenset(components)
    if self.components is not None and (not self.components or not self.components<=set(COMMERCE_COMPONENTS)):
        raise ValueError('Select supported commerce components explicitly')
    self.selected_files=None if self.components is None else set().union(*(COMPONENT_FILES[c] for c in self.components))
    self.key_file=Path(key_file) if key_file is not None else None
    self.allow_removed_secret_metadata=allow_removed_secret_metadata
    self.removed_secret_metadata=[]
    self.bundle=None
    self.retain_test_site=retain_test_site
    if retain_test_site and self.components is not None:
        raise ValueError('Retaining the ERP test hostname requires full-stack recovery')
    if self.components is None and (self.key_file or allow_removed_secret_metadata):
        raise ValueError('Secret-minimal options require an explicit component selection')
    self.commands={name:command(self.output/'.env',self.output/(name+'.yml'),[]) for name in ('core','rootedpsyche','dank','tymeslot')}
    self.commands['rallly']=command(self.output/'rallly/.env',self.output/'rallly/compose.yml',['--profile','bundled-db','--profile','bundled-storage'])
 def selected(self,archive):return self.selected_files is None or archive in self.selected_files
 def archives(self,directory,suffix):
    return [p for p in (self.backup/directory).glob(suffix) if self.selected(p.name)]
 def bind_archives(self):
    # Commerce restores no production routing, scheduling secrets or unrelated binds.
    return list((self.backup/'bind_mounts').glob('*.tgz')) if self.components is None else []
 def encryption_source(self):
    if self.components is None:return read_env(self.backup/'meta/.env')
    needed=set().union(*(COMPONENT_KEYS.get(c,set()) for c in self.components))
    if not needed:return {}
    if self.key_file is None:raise ValueError('Provide a private --key-file with only selected original encryption keys')
    if self.key_file.stat().st_mode&0o077:raise ValueError('Encryption key file must have private permissions')
    source=read_env(self.key_file)
    if set(source)!=needed or any(not value for value in source.values()):
        raise ValueError('Key file must contain exactly the selected encryption keys, without other production credentials')
    return source
 def verify_checksums(self):
    if not self.allow_removed_secret_metadata:
        subprocess.run(['sha256sum','--check','--quiet','SHA256SUMS'],cwd=self.backup,check=True)
        return
    # Never rewrite the original manifest or ignore arbitrary missing payloads.
    self.removed_secret_metadata=[];verified=0;seen=set()
    for line in (self.backup/'SHA256SUMS').read_text().splitlines():
        match=re.fullmatch(r'([a-fA-F0-9]{64}) [ *](.+)',line)
        if not match:raise ValueError('Invalid checksum manifest entry')
        name=match[2];parts=Path(name)
        if parts.is_absolute() or '..' in parts.parts:raise ValueError('Unsafe checksum path')
        normalized=parts.as_posix()
        if normalized in seen:raise ValueError('Duplicate checksum path')
        seen.add(normalized);path=self.backup/parts
        if not path.exists() and normalized in REMOVABLE_SECRET_METADATA:
            self.removed_secret_metadata.append(normalized);continue
        if not path.is_file() or not path.resolve().is_relative_to(self.backup):raise ValueError('Missing or unsafe backup payload')
        digest=hashlib.sha256()
        with path.open('rb') as stream:
            while block:=stream.read(1024*1024):digest.update(block)
        if digest.hexdigest()!=match[1].lower():raise ValueError('Backup checksum mismatch')
        verified+=1
    expected={('db/' if name.endswith('.sql.gz') else 'volumes/')+name for name in self.selected_files}
    if not verified or not expected<=seen:raise ValueError('Selected payload missing from checksum manifest')
 def dc(self,project,*args,**kw):
    if 'input' not in kw and 'stdin' not in kw:kw['stdin']=subprocess.DEVNULL
    try:return subprocess.run(self.commands[project]+list(args),check=True,**kw)
    except subprocess.CalledProcessError:
        # Compose exec arguments may contain generated DB credentials. Never put
        # the original command/exception into a traceback or public report.
        raise RuntimeError('Recovery command failed in '+project+'; inspect private service diagnostics') from None
 def preflight(self,source_site=None):
    if (self.output/'TEST_ENVIRONMENT').read_text().strip()!='rootedops-full-test':raise ValueError('Explicit full-test environment required')
    if (self.output/'RESTORE_STARTED').exists():raise ValueError('Restore already started; inspect partial state instead of retrying')
    if not (self.backup/'SHA256SUMS').is_file():raise ValueError('Full restore requires SHA256SUMS')
    if self.selected_files is not None:
        for archive in sorted(self.selected_files):
            directory='db' if archive.endswith('.sql.gz') else 'volumes'
            if not (self.backup/directory/archive).is_file():raise ValueError('Missing selected backup: '+archive)
    if self.selected('erpnext-all-databases.sql.gz') and (self.backup/'db/erpnext-all-databases.sql.gz').exists():
        if not source_site or not re.fullmatch(r'[a-zA-Z0-9.-]+',source_site) or source_site in ('.','..'):
            raise ValueError('--source-site required before restoring ERP')
    self.verify_checksums()
    if subprocess.check_output(['docker','ps','-aq'],text=True).strip():
        raise ValueError('Full recovery requires a new host without existing containers')
    for _,path,_ in projects(self.output):
        config=yaml.safe_load(path.read_text())
        if not config.get('networks') or any(n.get('internal') is not True or n.get('external') for n in config['networks'].values()):raise ValueError('Outbound isolation required on every network')
        if any(s.get('container_name') for s in config['services'].values()):raise ValueError('Explicit container names forbidden')
        if any(v for v in config.get('volumes',{}).values()):raise ValueError('External/named shared volumes forbidden')
        if any(not str(p).startswith('127.0.0.1:') for s in config['services'].values() for p in s.get('ports',[])):raise ValueError('Loopback ports required')
        project=config['name']
        for kind in ('container','volume'):
            cmd=['docker','ps','-aq','--filter','label=com.docker.compose.project='+project] if kind=='container' else ['docker','volume','ls','-q','--filter','label=com.docker.compose.project='+project]
            if subprocess.check_output(cmd,text=True).strip():raise ValueError('Existing test project; refusing destructive reuse')
    if self.components is None:
        self.bundle=verify_images(self.output,self.backup)
    elif not (self.output/'IMAGE_COMPATIBILITY_REVIEWED').is_file():
        raise ValueError('Review backup app/image versions first; create IMAGE_COMPATIBILITY_REVIEWED only after compatibility is confirmed')
    if self.components is None and not (self.backup/'meta/.env').is_file():raise ValueError('Source local encryption keys are required in meta/.env')
    for path in self.archives('volumes','*.tgz'):
        subprocess.run(['bash','-c','source "$1"; validate_managed_volume_archive "$2"','preflight',str(ROOT/'backup/volume-tools.sh'),str(path)],check=True)
    if self.selected('erpnext-all-databases.sql.gz') and (self.backup/'db/erpnext-all-databases.sql.gz').exists():
        self.validate_erp_sites(source_site)
    known={v[3] for v in VOLUMES}
    if self.bundle:known.update(Path(r['archive']).name for r in self.bundle['volumes'])
    extra={p.name for p in self.archives('volumes','*.tgz')}-known
    if extra:raise ValueError('Unmapped archives require explicit recovery mapping: '+', '.join(sorted(extra)))
    known_db={service+'.sql.gz' for service,_ in PG}|{service+'.sql.gz' for service in OPTIONAL_PG}|{'erpnext-all-databases.sql.gz','rootedpsyche-wordpress-all-databases.sql.gz','dank-wordpress-all-databases.sql.gz'}
    extra_db={p.name for p in self.archives('db','*.gz')}-known_db
    if extra_db:raise ValueError('Unmapped database dumps: '+', '.join(sorted(extra_db)))
    source=self.encryption_source()
    self.validate_group_keys(source)
    if self.selected('n8n_data.tgz') and (self.backup/'volumes/n8n_data.tgz').exists() and not source.get('N8N_ENCRYPTION_KEY'):
        raise ValueError('Missing original n8n encryption key')
    if self.components is not None:
        for component in self.components:
            if any(not source.get(k) for k in COMPONENT_KEYS.get(component,())):
                raise ValueError('Missing original encryption keys for '+component)
    scheduling=[p.name for p in self.archives('volumes','*.tgz') if p.name.startswith(('rootedops-scheduling_','rallly-selfhosted_'))]
    if scheduling and len(scheduling)!=5:raise ValueError('Incomplete scheduling backup')
    if scheduling and not (self.backup/'bind_mounts/rallly-selfhosted-env.tgz').is_file():raise ValueError('Missing Rallly credentials')
    for path in self.archives('db','*.gz'):

        with gzip.open(path,'rb') as stream:
            while stream.read(1024*1024):pass
    # Validate bind archives too, before *any* mutation.
    for path in self.bind_archives():
        allow='allow-empty' if path.name.startswith('runtime-bind-') else 'required'
        subprocess.run(['bash','-c','source "$1"; validate_volume_archive "$2" "$3"','preflight',str(ROOT/'backup/volume-tools.sh'),str(path),allow],check=True)
 def validate_erp_sites(self,source_site):
    target_site=read_env(self.output/'.env').get('ERPNEXT_SITE_NAME','')
    if not re.fullmatch(r'[a-zA-Z0-9.-]+',target_site) or target_site in ('.','..'):
        raise ValueError('Invalid test ERP hostname')
    if self.retain_test_site:
        receipt=json.loads((self.output/'receipt.json').read_text())
        suffix=receipt.get('hostname_suffix','')
        if (target_site!=source_site or receipt.get('mode')!='isolated-full-test'
                or not re.fullmatch(r'-test[0-9]*(?:-[a-z0-9]+)*',suffix)
                or deployment_hosts(self.output).get('erpnext')!=target_site):
            raise ValueError('Retaining the ERP hostname requires the matching generated test site')
    elif target_site==source_site:
        raise ValueError('Source ERP hostname must differ from test hostname')
    sites=self.backup/'volumes/erpnext_sites.tgz'
    if not sites.is_file():
        raise ValueError('Missing ERP sites archive')
    source_configs=0
    with tarfile.open(sites,'r|gz') as archive:
        for member in archive:
            name=posixpath.normpath(member.name)
            if target_site!=source_site and (name==target_site or name.startswith(target_site+'/')):
                raise ValueError('Test ERP hostname already exists in the sites archive')
            if name==source_site+'/site_config.json':
                if not member.isfile():
                    raise ValueError('ERP source site configuration must be a regular file')
                source_configs+=1
    if source_configs!=1:
        raise ValueError('ERP sites archive must contain exactly one configuration for --source-site')
 def validate_group_keys(self,source):
    if self.components is not None:return
    for group,keys in GROUP_KEYS.items():
        if self.bundle and self.bundle['groups'].get(group)=='installed':
            if any(not source.get(key) for key in keys):
                raise ValueError('Missing required original recovery keys for '+group)
 def postgres_targets(self,env):
    for service,prefix in PG:
        if self.selected(service+'.sql.gz') and (self.backup/'db'/(service+'.sql.gz')).is_file():
            yield service,env[prefix+'_DB_USER'],env[prefix+'_DB_NAME']
    if self.components is None:
        for service,(user,database) in OPTIONAL_PG.items():
            if (self.backup/'db'/(service+'.sql.gz')).is_file():
                yield service,user,database
 def volume(self,project,service,destination,archive):
    self.dc(project,'up','--no-start','--no-deps',service)
    cid=self.dc(project,'ps','-a','-q',service,capture_output=True,text=True).stdout.strip()
    mounts=json.loads(subprocess.check_output(['docker','inspect','-f','{{json .Mounts}}',cid],text=True))
    matches=[m for m in mounts if m['Type']=='volume' and (m['Destination']==destination if destination else m['Destination'].startswith('/var/lib/postgresql'))]
    if len(matches)!=1:raise ValueError('Ambiguous target volume')
    subprocess.run(['docker','run','--rm','--network','none','-v',matches[0]['Name']+':/target','-v',str(self.backup/'volumes')+':/backup:ro','alpine:3.20','sh','-ec',
     'find /target -mindepth 1 -maxdepth 1 -exec rm -rf {} +; tar -xzf "/backup/$1" -C /target','restore',archive],check=True)
 def sql(self,project,file,args):
    with gzip.open(self.backup/'db'/file,'rb') as f:
        proc=subprocess.Popen(self.commands[project]+args,stdin=subprocess.PIPE)
        try:
            while block:=f.read(1024*1024):proc.stdin.write(block)
            proc.stdin.close()
            if proc.wait():raise RuntimeError('SQL restore failed')
        finally:
            if proc.poll() is None:proc.terminate();proc.wait()
 def ready(self,project,service):
    for _ in range(120):
        cid=self.dc(project,'ps','-q',service,capture_output=True,text=True).stdout.strip()
        if cid:
            state=json.loads(subprocess.check_output(['docker','inspect','-f','{{json .State}}',cid],text=True))
            if state.get('Status')=='running':
                health=state.get('Health')
                if health is not None:
                    if health.get('Status')=='healthy':return
                elif service.endswith('postgres') and subprocess.run(
                    ['docker','exec',cid,'pg_isready','-q'],stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,check=False).returncode==0:
                    return
        time.sleep(2)
    raise RuntimeError('Readiness timed out: '+service)
 def verify_test2_resume(self,source_site):
    # Exact interrupted rehearsal checkpoint; never a general-purpose retry bypass.
    if self.components is not None or self.key_file or self.allow_removed_secret_metadata:
        raise ValueError('Test2 checkpoint requires full-stack recovery mode')
    if self.output!=Path('/home/rootedops/RootedOps/.test-deployment') or self.backup!=Path('/home/rootedops/backups/20261030-023001'):
        raise ValueError('Test2 checkpoint path mismatch')
    if source_site!='erp.danks.store' or read_env(self.output/'.env').get('ERPNEXT_SITE_NAME')!='erp-test2.danks.store':
        raise ValueError('Test2 source or target site mismatch')
    if not (self.output/'RESTORE_STARTED').is_file() or (self.output/'restore-receipt.json').exists():
        raise ValueError('Expected interrupted restore checkpoint not found')
    if not (self.output/'IMAGE_COMPATIBILITY_REVIEWED').is_file():
        raise ValueError('Missing application compatibility review')
    if (self.output/'TEST_ENVIRONMENT').read_text().strip()!='rootedops-full-test':
        raise ValueError('Not an isolated full-test deployment')
    self.verify_checksums()
    expected_volumes={
       'rallly-test_db-data','rallly-test_garage-data','rallly-test_garage-meta',
       'rootedops-full-test_appsmith_stacks','rootedops-full-test_erpnext_apps',
       'rootedops-full-test_erpnext_db_data','rootedops-full-test_erpnext_logs',
       'rootedops-full-test_erpnext_redis_cache_data','rootedops-full-test_erpnext_redis_queue_data',
       'rootedops-full-test_erpnext_sites','rootedops-full-test_listmonk_pgdata',
       'rootedops-full-test_mushroomprocess_bridge_pgdata','rootedops-full-test_n8n_data',
       'rootedops-full-test_nocodb_data','rootedops-full-test_nocodb_meta_pgdata',
       'rootedops-full-test_signaturegate_pgdata','rootedpsyche-test_rootedpsyche_wordpress_db',
       'rootedpsyche-test_rootedpsyche_wordpress_html','tymeslot-test_tymeslot_data',
       'tymeslot-test_tymeslot_pg'}
    volumes=subprocess.check_output(['docker','volume','ls','-q'],text=True).splitlines()
    if set(volumes)!=expected_volumes or len(volumes)!=len(expected_volumes):
        raise ValueError('Test2 volume inventory has changed')
    expected_containers={
       'rootedops-full-test-nocodb-meta-postgres-1','rootedops-full-test-listmonk-postgres-1',
       'rootedops-full-test-mushroomprocess-bridge-postgres-1','rootedops-full-test-signaturegate-postgres-1',
       'rallly-test-garage-1','rallly-test-db-1','tymeslot-test-tymeslot-1',
       'rootedpsyche-test-rootedpsyche-wordpress-1','rootedops-full-test-erpnext-redis-queue-1',
       'rootedops-full-test-erpnext-redis-cache-1','rootedops-full-test-erpnext-backend-1',
       'rootedops-full-test-appsmith-1','rootedops-full-test-n8n-1','rootedops-full-test-nocodb-1'}
    ids=subprocess.check_output(['docker','ps','-aq'],text=True).splitlines()
    if len(ids)!=len(expected_containers):raise ValueError('Test2 container inventory has changed')
    for cid in ids:
        data=json.loads(subprocess.check_output(['docker','inspect',cid],text=True))[0]
        name=data['Name'].removeprefix('/')
        if name not in expected_containers:raise ValueError('Unexpected container in test2 checkpoint')
        project=data['Config'].get('Labels',{}).get('com.docker.compose.project')
        if project not in ('rootedops-full-test','rootedpsyche-test','tymeslot-test','rallly-test'):
            raise ValueError('Container has unexpected Compose ownership')
        expected_state='running' if name in {
           'rootedops-full-test-nocodb-meta-postgres-1','rootedops-full-test-listmonk-postgres-1',
           'rootedops-full-test-mushroomprocess-bridge-postgres-1',
           'rootedops-full-test-signaturegate-postgres-1'} else 'created'
        if data['State']['Status']!=expected_state:raise ValueError('Unexpected container state: '+name)
    env=read_env(self.output/'.env')
    verified={}
    for service,prefix in PG[:3]:
        dump=self.backup/'db'/(service+'.sql.gz')
        expected=copy_counts(dump)
        for table,count in expected.items():
            query=copy_count_query(table)
            result=self.dc('core','exec','-T',service,'psql','-v','ON_ERROR_STOP=1',
               '-U',env[prefix+'_DB_USER'],'-d',env[prefix+'_DB_NAME'],'-Atc',query,
               capture_output=True,text=True)
            if result.stdout.strip()!=str(count):
                raise ValueError('Existing restored table mismatch for '+service)
        verified[dump.name]=len(expected)
    # The NocoDB dump must not have run; require no public user tables.
    nocodb=self.dc('core','exec','-T','nocodb-meta-postgres','psql','-v','ON_ERROR_STOP=1',
         '-U',env['NC_DB_USER'],'-d',env['NC_DB_NAME'],'-Atc',
         "SELECT count(*) FROM pg_tables WHERE schemaname='public'",
         capture_output=True,text=True)
    if nocodb.stdout.strip()!='0':raise ValueError('NocoDB is not empty; cannot resume')
    return verified

 def clear_mailflow_transient(self,service,user,database):
    if service != 'mailflow-postgres':return
    sql=(ROOT/'scripts/mailflow_restore_transient.sql').read_text()
    self.dc('core','exec','-T',service,'psql','-v','ON_ERROR_STOP=1','-U',user,'-d',database,'-c',sql)

 def run(self,source_site,resume_test2=False):
    if resume_test2:
        verified=self.verify_test2_resume(source_site)
        print('Verified interrupted test2 checkpoint: three PostgreSQL dumps match; NocoDB empty.',flush=True)
    else:
        self.preflight(source_site)
        fence_commerce_workers(self.backup)
        with (self.output/'RESTORE_STARTED').open('x') as f:f.write('Inspect partial state on failure; never auto-retry.\\n')
        verified={}
    if self.selected('dank-wordpress-html.tgz') and (self.backup/'volumes/dank-wordpress-html.tgz').is_file():
        subprocess.run(['bash',str(ROOT/'scripts/dank-wordpress-mu-preflight.sh'),'--prepare'],check=True)
    env=read_env(self.output/'.env')
    if not resume_test2:
        source=self.encryption_source()
        keys=set(LOCAL_KEYS) if self.components is None else set().union(*(COMPONENT_KEYS.get(c,set()) for c in self.components))
        env.update({k:source[k] for k in keys if source.get(k)})
        # Preserve local database passwords required by restored service configuration.
        if self.components is None:
            env.update({k:source[k] for k in env if k.endswith(('_DB_PASSWORD','_DB_ROOT_PASSWORD')) and source.get(k)})
        write_env(self.output/'.env',env)
    # Raw Rallly clusters must retain their PostgreSQL major and encryption/storage keys.
    rallly_archive=self.backup/'volumes/rallly-selfhosted_db-data.tgz'
    if not resume_test2 and self.selected(rallly_archive.name) and rallly_archive.exists():
        with tarfile.open(rallly_archive) as archive:
            # PostgreSQL 18 official images store clusters under 18/docker/.
            # Ignore per-database PG_VERSION files in base/*.
            candidates=[m for m in archive if m.isfile() and (
                m.name.lstrip('./')=='PG_VERSION' or
                re.fullmatch(r'([0-9]+)/docker/PG_VERSION',m.name.lstrip('./')))]
            if len(candidates)!=1:raise ValueError('Cannot determine unique Rallly cluster version')
            major=archive.extractfile(candidates[0]).read().decode().strip()
            prefix=candidates[0].name.lstrip('./').split('/')[0]
            if '/' in candidates[0].name.lstrip('./') and prefix!=major:
                raise ValueError('Rallly cluster directory/version mismatch')
        if not major.isdigit():raise ValueError('Invalid PostgreSQL major')
        r_env=read_env(self.output/'rallly/.env')
        with tarfile.open(self.backup/'bind_mounts/rallly-selfhosted-env.tgz') as archive:
            members=[m for m in archive if m.isfile() and m.name.removeprefix('./')=='.env']
            if len(members)!=1:raise ValueError('Expected exactly one Rallly .env archive member')
            text=archive.extractfile(members[0]).read().decode()
        temp=self.output/'rallly/source.env';temp.write_text(text);temp.chmod(0o600)
        old=read_env(temp)
        r_env.update({k:old[k] for k in ('SECRET_PASSWORD','POSTGRES_PASSWORD','S3_ACCESS_KEY_ID','S3_SECRET_ACCESS_KEY','GARAGE_RPC_SECRET')})
        r_env.update(POSTGRES_VERSION=major,POSTGRES_DATA_MOUNT='/var/lib/postgresql' if int(major)>=18 else '/var/lib/postgresql/data')
        write_env(self.output/'rallly/.env',r_env);temp.unlink()
    restored=[]
    if resume_test2:
        restored.extend(p.name for p in self.archives('volumes','*.tgz'))
    else:
        volume_specs=([(r['project'],r['service'],r['destination'],Path(r['archive']).name)
                       for r in self.bundle['volumes']] if self.bundle else VOLUMES)
        for project,service,destination,archive in volume_specs:
            if self.selected(archive) and (self.backup/'volumes'/archive).is_file():
                self.volume(project,service,destination,archive);restored.append(archive)
    for service,user,database in self.postgres_targets(env):
        file=service+'.sql.gz'
        if not self.selected(file) or not (self.backup/'db'/file).is_file():continue
        resumed = resume_test2 and service in {s for s,_ in PG[:3]}
        if not resumed:
            self.dc('core','up','-d','--no-deps',service);self.ready('core',service)
            self.sql('core',file,['exec','-T',service,'psql','-v','ON_ERROR_STOP=1','-U',user,'-d',database])
        if service == 'mushroomprocess-bridge-postgres':
            self.dc('core','exec','-T',service,'psql','-v','ON_ERROR_STOP=1','-U',user,'-d',database,
                    '-c',CARRIER_RESTORE_FENCE)
            # Restored production link origins would send operators to production.
            self.dc('core','exec','-T',service,'psql','-v','ON_ERROR_STOP=1','-U',user,'-d',database,
                    '-c',LINK_ORIGIN_FENCE)
        if resumed:
            restored.append(file)
            continue
        expected=copy_counts(self.backup/'db'/file)
        for table,count in expected.items():
            actual=self.dc('core','exec','-T',service,'psql','-v','ON_ERROR_STOP=1','-U',user,'-d',database,'-Atc',copy_count_query(table),capture_output=True,text=True).stdout.strip()
            if int(actual)!=count:raise ValueError('Restored PostgreSQL COPY count mismatch')
        self.clear_mailflow_transient(service,user,database)
        verified[file]=len(expected);restored.append(file)
    for project,service,file,password,database in [
      ('rootedpsyche','rootedpsyche-wordpress-db','rootedpsyche-wordpress-all-databases.sql.gz','ROOTEDPSYCHE_WP_DB_ROOT_PASSWORD','wordpress'),
      ('dank','dank-wordpress-db','dank-wordpress-all-databases.sql.gz','DANK_WP_DB_ROOT_PASSWORD','dank_wordpress')]:
        if not self.selected(file) or not (self.backup/'db'/file).is_file():continue
        self.dc(project,'up','-d',service);self.ready(project,service)
        self.sql(project,file,['exec','-T','-e','MYSQL_PWD='+env[password],service,'mariadb','-uroot','--one-database',database]);restored.append(file)
    # ERPNext system users are never restored. Preserve only the site's encryption key/DB identity.
    erp=self.backup/'db/erpnext-all-databases.sql.gz'
    if self.selected(erp.name) and erp.exists():
        if not source_site or not re.fullmatch(r'[a-zA-Z0-9.-]+',source_site):raise ValueError('--source-site required')
        script="import json,pathlib,sys;p=pathlib.Path('sites')/sys.argv[1]/'site_config.json';print(json.dumps(json.loads(p.read_text())))"
        cfg=json.loads(self.dc('core','run','--rm','--no-deps','--entrypoint','python','erpnext-backend','-c',script,source_site,capture_output=True,text=True).stdout)
        db=cfg['db_name'];password=cfg['db_password']
        if not re.fullmatch(r'[A-Za-z0-9_]+',db):raise ValueError('Unexpected ERP database identity')
        self.dc('core','up','-d','erpnext-db');self.ready('core','erpnext-db')
        sql="SET sql_mode='NO_BACKSLASH_ESCAPES'; CREATE DATABASE `"+db+"`; CREATE USER '"+db+"'@'%' IDENTIFIED BY '"+password.replace("'","''")+"'; GRANT ALL ON `"+db+"`.* TO '"+db+"'@'%';"
        self.dc('core','exec','-T','-e','MYSQL_PWD='+env['ERPNEXT_DB_ROOT_PASSWORD'],'erpnext-db','mariadb','-uroot',input=sql.encode())
        self.sql('core',erp.name,['exec','-T','-e','MYSQL_PWD='+env['ERPNEXT_DB_ROOT_PASSWORD'],'erpnext-db','mariadb','-uroot','--one-database',db])
        target_site=env['ERPNEXT_SITE_NAME']
        if not re.fullmatch(r'[a-zA-Z0-9.-]+',target_site):raise ValueError('Invalid test ERP hostname')
        if target_site==source_site and not self.retain_test_site:raise ValueError('Source ERP hostname must differ from test hostname')
        script="import json,pathlib,sys;s=pathlib.Path('sites');p=s/sys.argv[1];q=s/sys.argv[2];p.rename(q) if p!=q else None;f=q/'site_config.json';c=json.loads(f.read_text());c.update(db_host='erpnext-db',db_user=c['db_name'],host_name='https://'+sys.argv[2]+':443',maintenance_mode=1,pause_scheduler=1);[c.pop(k,None) for k in ('commerce_routine_order','commerce_mp_postage','commerce_notifications','commerce_clover_capture_pilot','commerce_capture_processors')];h=c.get('commerce_routine_order_history');c.update(commerce_routine_order_history={k:(dict(v,enabled=False,restored_fenced=True) if isinstance(v,dict) else v) for k,v in h.items()}) if isinstance(h,dict) else None;f.write_text(json.dumps(c));f.chmod(0o600)"
        self.dc('core','run','--rm','--no-deps','--entrypoint','python','erpnext-backend','-c',script,source_site,target_site)
        restored.append(erp.name)
    # Preserve all bind archives privately, never activate backed-up production NGINX.
    quarantine=self.output/'restored-bind-mounts';quarantine.mkdir(mode=0o700)
    for path in self.bind_archives():
        destination=quarantine/path.stem;destination.mkdir(mode=0o700)
        subprocess.run(['tar','-xzf',str(path),'-C',str(destination)],check=True)
        restored.append(path.name)
        if path.name=='listmonk.tgz':
            uploads=destination/'listmonk/uploads'
            if uploads.is_dir():
                config=yaml.safe_load((self.output/'core.yml').read_text())
                config['services']['listmonk']['volumes']=[str(uploads)+':/listmonk/uploads:rw']
                (self.output/'core.yml').write_text(yaml.safe_dump(config,sort_keys=False))
    if self.bundle:
        changed={}
        for record in self.bundle['binds']:
            # Production signing keys stay archived. The generated TEST-only
            # signing certificate/passphrase are intentionally retained.
            if record['service']=='documenso' and record['destination']=='/opt/documenso/cert.p12':
                continue
            project=record['project']
            path=self.output/('rallly/compose.yml' if project=='rallly' else project+'.yml')
            config=changed.setdefault(path,yaml.safe_load(path.read_text()))
            spec=config['services'][record['service']]
            destination=record['destination']
            mounts=spec.get('volumes',[])
            mounts=[m for m in mounts if (m.split(':')[1] if isinstance(m,str) else m['target'])!=destination]
            source=quarantine/Path(record['archive']).stem/'payload'
            if not source.exists():raise ValueError('Missing restored runtime bind payload')
            mounts.append({'type':'bind','source':str(source),'target':destination,'read_only':record['read_only']})
            spec['volumes']=mounts
        for path,config in changed.items():
            path.write_text(yaml.safe_dump(config,sort_keys=False));path.chmod(0o600)
    report={'restored':restored,'selected_components':sorted(self.components) if self.components is not None else 'full-stack',
      'removed_secret_metadata':self.removed_secret_metadata,
      'source_groups':self.bundle['groups'] if self.bundle else None,
      'scope':'Selected components only; not full-stack recovery acceptance' if self.components is not None else 'Full archive recovery',
      'postgres_copy_tables_verified':verified,'apps_started':False,'external_egress':False,'migrations_run':False,
      'link_origins':'production origins fenced; reconcile with scripts/commerce_link_origins.py before operator access',
      'acceptance':'Pending endpoint remapping, health/data checks and operator review. Do not start schedulers.'}
    (self.output/'restore-receipt.json').write_text(json.dumps(report,indent=2))
    print('Archive recovery completed into isolated projects. Applications remain stopped for endpoint and version review.')


if __name__=='__main__':
 p=argparse.ArgumentParser(description=__doc__);p.add_argument('environment',type=Path);p.add_argument('backup',type=Path);p.add_argument('--source-site')
 p.add_argument('--components',nargs='+',choices=COMMERCE_COMPONENTS,help='Restore only these commerce components; omit for full recovery')
 p.add_argument('--prepare-images',action='store_true',help='Pull pinned public images/load custom archives and pin isolated Compose; start no containers')
 p.add_argument('--offline-image-cache',action='store_true',help='With --prepare-images only: require preloaded exact image IDs/platforms without registry access')
 p.add_argument('--check-only',action='store_true',help='Validate the complete snapshot and restore prerequisites without mutation')
 p.add_argument('--resume-test2-checkpoint',action='store_true',help='Resume only the verified October 30 test2 partial checkpoint')
 p.add_argument('--retain-erp-test-site',action='store_true',help='Retain an archived ERP hostname only when it matches the generated isolated test hostname')
 p.add_argument('--key-file',type=Path,help='Private file containing exactly the selected original Appsmith/n8n encryption keys')
 p.add_argument('--allow-removed-secret-metadata',action='store_true',help='Acknowledge removed meta/.env/Rallly env archive only; all other hashes remain mandatory')
 a=p.parse_args()
 if a.offline_image_cache and not a.prepare_images:p.error('--offline-image-cache requires --prepare-images')
 if a.retain_erp_test_site and (a.prepare_images or a.resume_test2_checkpoint):p.error('--retain-erp-test-site requires a fresh restore or its preflight')
 recovery=Recovery(a.environment,a.backup,a.components,a.key_file,a.allow_removed_secret_metadata,a.retain_erp_test_site)
 if a.prepare_images:
  if a.components or a.key_file or a.allow_removed_secret_metadata or a.check_only or a.resume_test2_checkpoint:p.error('--prepare-images is a separate full-stack preparation action')
  prepare_images(a.environment.resolve(),a.backup.resolve(),offline_cache=a.offline_image_cache)
 elif a.check_only and a.resume_test2_checkpoint:recovery.verify_test2_resume(a.source_site);print('Interrupted test2 checkpoint verified; no changes made.')
 elif a.check_only:recovery.preflight(a.source_site);print('Restore prerequisites validated; no volumes or databases created.')
 else:recovery.run(a.source_site,resume_test2=a.resume_test2_checkpoint)
