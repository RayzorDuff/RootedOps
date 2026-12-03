#!/usr/bin/env python3
"""Read-only data acceptance for a completed isolated full restore.

Reports counts/booleans only; never emits keys, database rows or file contents.
Run while restored application writers are stopped, before functional tests.
"""
import argparse
import gzip
import hashlib
import json
import os
from pathlib import Path
import posixpath
import re
import stat
import subprocess
import tarfile
import yaml
from commerce_restore import read_env
from full_restore import LOCAL_KEYS,GROUP_KEYS
from recovery_bundle import MANIFEST


def command(*args):
    p=subprocess.run(list(args),stdin=subprocess.DEVNULL,capture_output=True,text=True)
    if p.returncode:raise ValueError('Read-only recovery acceptance command failed')
    return p.stdout


class InsertRows:
    """Count native dump tuples incrementally, including multiline INSERTs."""
    def __init__(self):
        self.quote=None;self.escaped=False;self.depth=0;self.count=0;self.ended=False

    def feed(self,text):
        for char in text:
            if self.ended:
                if not char.isspace():raise ValueError('Unexpected text after INSERT')
            elif self.quote:
                if self.escaped:self.escaped=False
                elif char=='\\':self.escaped=True
                elif char==self.quote:self.quote=None
            elif char in ("'",'"') and self.depth:self.quote=char
            elif char=='(':
                if self.depth==0:self.count+=1
                self.depth+=1
            elif char==')':
                self.depth-=1
                if self.depth<0:raise ValueError('Invalid extended INSERT structure')
            elif self.depth==0:
                if char==';':self.ended=True
                elif not char.isspace() and char!=',':raise ValueError('Unsupported INSERT tuple syntax')

    def result(self):
        if self.quote or self.depth or not self.ended or not self.count:
            raise ValueError('Incomplete extended INSERT structure')
        return self.count


def values_count(text):
    counter=InsertRows();counter.feed(text+';');return counter.result()


def mysql_counts(path,database):
    selected=False;normal_delimiter=True;counts={};pending=None;counter=None
    with gzip.open(path,'rt',errors='strict') as stream:
        for line in stream:
            if pending is not None:
                counter.feed(line)
                if counter.ended:
                    counts[pending]+=counter.result();pending=None
                continue
            if line.startswith('DELIMITER '):normal_delimiter=line.strip()=='DELIMITER ;';continue
            if not normal_delimiter:continue
            match=re.fullmatch(r'USE `((?:``|[^`])+)`;\s*',line)
            if match:selected=match[1].replace('``','`')==database;continue
            if not selected:continue
            match=re.match(r'CREATE TABLE `((?:``|[^`])+)` \(',line)
            if match:counts.setdefault(match[1].replace('``','`'),0)
            match=re.match(r'INSERT INTO `((?:``|[^`])+)` VALUES\s*(.*)$',line)
            if match:
                table=match[1].replace('``','`')
                if table not in counts:raise ValueError('INSERT without reviewed table definition')
                counter=InsertRows();counter.feed(match[2])
                if counter.ended:counts[table]+=counter.result()
                else:pending=table
            elif re.match(r'\s*(?:INSERT|REPLACE)\b',line,re.I):
                # A different dump dialect must never silently become zero rows.
                raise ValueError('Unsupported MariaDB dump row statement; inspect source privately')
    if pending is not None:raise ValueError('Incomplete MariaDB dump INSERT')
    if not counts:raise ValueError('No source application tables found in MariaDB dump')
    return counts


class DataMismatch(ValueError):
    """Private count evidence, kept separate from a successful acceptance receipt."""
    def __init__(self,report):
        super().__init__('Restored MariaDB data differs; inspect private count report')
        self.report=report


def compare_mysql_counts(expected,query):
    """Inventory base tables and count every source/target table without reading rows."""
    names=query("SELECT HEX(TABLE_NAME) FROM information_schema.TABLES "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_TYPE='BASE TABLE'").splitlines()
    tables=[bytes.fromhex(name).decode('utf-8') for name in names]
    if len(tables)!=len(set(tables)):raise ValueError('Duplicate MariaDB table inventory')
    actual={}
    # Keep exact COUNT(*), but avoid thousands of Docker/client startups.
    for offset in range(0,len(tables),64):
        batch=tables[offset:offset+64]
        sql=' UNION ALL '.join("SELECT '"+table.encode().hex()+"', COUNT(*) FROM `"+
                               table.replace('`','``')+'`' for table in batch)
        found={}
        for line in query(sql).splitlines():
            fields=line.split('\t')
            if len(fields)!=2 or not re.fullmatch(r'[0-9]+',fields[1]):
                raise ValueError('Invalid MariaDB count result')
            table=bytes.fromhex(fields[0]).decode('utf-8')
            if table in found:raise ValueError('Duplicate MariaDB count result')
            found[table]=int(fields[1])
        if set(found)!=set(batch):raise ValueError('Incomplete MariaDB count results')
        actual.update(found)
    missing=sorted(set(expected)-set(actual));extra=sorted(set(actual)-set(expected))
    mismatches={t:{'source_rows':expected[t],'target_rows':actual[t]}
                for t in sorted(set(expected)&set(actual)) if expected[t]!=actual[t]}
    matched=not (missing or extra or mismatches)
    return {'matched':matched,'source_tables':len(expected),'target_tables':len(actual),
            'source_rows':sum(expected.values()),'target_rows':sum(actual.values()),
            'missing_tables':missing,'unexpected_tables':extra,'row_mismatches':mismatches,
            'tables_verified':len(expected) if matched else 0,
            'rows_verified':sum(expected.values()) if matched else 0}


def digest(stream):
    result=hashlib.sha256()
    while data:=stream.read(1024*1024):result.update(data)
    return result.hexdigest()


def tar_records(path):
    records={}
    with tarfile.open(path,'r:gz') as archive:
        for entry in archive:
            name=posixpath.normpath(entry.name)
            if entry.isfile():records[name]='file:'+digest(archive.extractfile(entry))
            elif entry.issym():records[name]='link:'+entry.linkname
            elif entry.islnk():
                # Compare hardlinks by content, independent of tar entry order.
                records[name]='file:'+digest(archive.extractfile(entry))
    return records


def path_records(root,prefix=''):
    records={}
    def record(path,name):
        mode=path.lstat().st_mode
        if stat.S_ISLNK(mode):records[name]='link:'+os.readlink(path)
        elif stat.S_ISREG(mode):
            with path.open('rb') as stream:records[name]='file:'+digest(stream)
        elif not stat.S_ISDIR(mode):raise ValueError('Unexpected restored special file')
    if root.is_symlink() or not root.is_dir():
        record(root,prefix or root.name);return records
    for parent,dirs,files in os.walk(root,followlinks=False):
        for name in [*dirs,*files]:
            path=Path(parent)/name
            relative=path.relative_to(root).as_posix()
            record(path,(prefix+'/' if prefix else '')+relative)
    return records


def private_report(path,value):
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,'w') as stream:json.dump(value,stream,indent=2)


def audit(output,backup,source_site,volumes=False):
    if (output/'TEST_ENVIRONMENT').read_text().strip()!='rootedops-full-test':raise ValueError('Isolated full-test marker required')
    receipt=json.loads((output/'restore-receipt.json').read_text())
    manifest=json.loads((backup/MANIFEST).read_text())
    image_receipt=json.loads((output/'backup-image-receipt.json').read_text())
    if receipt['selected_components']!='full-stack' or receipt['source_groups']!=manifest['groups']:
        raise ValueError('Completed full restore receipt required')
    if image_receipt['backup_inventory_sha256']!=hashlib.sha256((backup/MANIFEST).read_bytes()).hexdigest():
        raise ValueError('Source inventory differs from prepared backup')
    configs={}
    for project in ('core','dank','rootedpsyche','tymeslot','rallly'):
        path=output/('rallly/compose.yml' if project=='rallly' else project+'.yml')
        configs[project]=yaml.safe_load(path.read_text())
        if any(n.get('internal') is not True or n.get('external') for n in configs[project]['networks'].values()):
            raise ValueError('Isolation changed')
    databases={'signaturegate-postgres','mushroomprocess-bridge-postgres','listmonk-postgres','nocodb-meta-postgres',
        'documenso-postgres','authentik-postgres','mailflow-postgres','erpnext-db','dank-wordpress-db','rootedpsyche-wordpress-db'}
    for config in configs.values():
        ids=command('docker','ps','-q','--filter','label=com.docker.compose.project='+config['name']).split()
        for cid in ids:
            service=command('docker','inspect','--format','{{index .Config.Labels "com.docker.compose.service"}}',cid).strip()
            if service not in databases:raise ValueError('Stop restored application writers before data acceptance')
    env=read_env(output/'.env');source=read_env(backup/'meta/.env')
    keys={key:env.get(key)==source[key] for key in LOCAL_KEYS if source.get(key)}
    for group,required in GROUP_KEYS.items():
        if manifest['groups'][group]=='installed' and any(not source.get(k) for k in required):raise ValueError('Missing original group key')
    if not all(keys.values()):raise ValueError('Original local recovery key mismatch')
    for image in manifest['images']:
        actual=json.loads(command('docker','image','inspect',image['image_id']))[0]
        platform=actual['Os']+'/'+actual['Architecture']+('/'+actual['Variant'] if actual.get('Variant') else '')
        if actual['Id']!=image['image_id'] or platform!=image['platform']:raise ValueError('Recovered image identity/platform mismatch')
    def mounts(project,service):
        ids=command('docker','ps','-aq','--filter','label=com.docker.compose.project='+configs[project]['name'],
                    '--filter','label=com.docker.compose.service='+service).split()
        if len(ids)!=1:raise ValueError('Restored volume service inventory mismatch')
        return json.loads(command('docker','inspect',ids[0]))[0]['Mounts']
    def volume_path(project,service,destination):
        candidates=[m for m in mounts(project,service) if m['Type']=='volume' and (m['Destination']==destination if destination else m['Destination'].startswith('/var/lib/postgresql'))]
        if len(candidates)!=1:raise ValueError('Ambiguous restored volume')
        return Path(json.loads(command('docker','volume','inspect',candidates[0]['Name']))[0]['Mountpoint'])
    sites=volume_path('core','erpnext-backend','/home/frappe/frappe-bench/sites')
    with tarfile.open(backup/'volumes/erpnext_sites.tgz') as archive:
        members=[m for m in archive if posixpath.normpath(m.name)==source_site+'/site_config.json' and m.isfile()]
        if len(members)!=1:raise ValueError('Source ERP site config is ambiguous')
        original=json.load(archive.extractfile(members[0]))
    current=json.loads((sites/env['ERPNEXT_SITE_NAME']/'site_config.json').read_text())
    if not original.get('encryption_key') or current.get('encryption_key')!=original['encryption_key'] or current['db_name']!=original['db_name']:
        raise ValueError('ERP encryption/database identity mismatch')
    mysql={}
    for project,service,file,key,database in (
        ('core','erpnext-db','erpnext-all-databases.sql.gz','ERPNEXT_DB_ROOT_PASSWORD',current['db_name']),
        ('dank','dank-wordpress-db','dank-wordpress-all-databases.sql.gz','DANK_WP_DB_ROOT_PASSWORD','dank_wordpress'),
        ('rootedpsyche','rootedpsyche-wordpress-db','rootedpsyche-wordpress-all-databases.sql.gz','ROOTEDPSYCHE_WP_DB_ROOT_PASSWORD','wordpress')):
        if not (backup/'db'/file).exists():continue
        expected=mysql_counts(backup/'db'/file,database)
        ids=command('docker','ps','-q','--filter','label=com.docker.compose.project='+configs[project]['name'],
                    '--filter','label=com.docker.compose.service='+service).split()
        if len(ids)!=1:raise ValueError('Expected running isolated MariaDB service')
        def query(sql):
            return command('docker','exec','-e','MYSQL_PWD='+env[key],ids[0],
                           'mariadb','-uroot','-N','-B',database,'-e',sql).strip()
        mysql[service]=compare_mysql_counts(expected,query)
    if any(not result['matched'] for result in mysql.values()):
        raise DataMismatch({'status':'failed','gate':'mariadb-table-counts','mariadb':mysql,
                            'scope':'Diagnostic only; no recovery acceptance granted'})
    checked=[]
    if volumes:
        for record in manifest['volumes']:
            # ERP site rename/maintenance config deliberately changes this tree;
            # its original encryption key and database identity are checked above.
            if record['archive']=='volumes/erpnext_sites.tgz':continue
            actual=path_records(volume_path(record['project'],record['service'],record['destination']))
            expected=tar_records(backup/record['archive'])
            if actual!=expected:raise ValueError('Restored volume bytes differ: '+Path(record['archive']).name)
            checked.append(record['archive'])
        for record in manifest['binds']:
            expected=tar_records(backup/record['archive'])
            source=output/'restored-bind-mounts'/Path(record['archive']).stem/'payload'
            if path_records(source,'payload')!=expected:raise ValueError('Quarantined bind bytes differ')
            checked.append(record['archive'])
    return {'status':'passed','writers_stopped':True,'source_inventory_matched':True,'recovered_images_and_platforms':len(manifest['images']),
        'local_keys_preserved':keys,'erp_encryption_key_preserved':True,'erp_identity_preserved':True,
        'mariadb':mysql,'exact_archive_trees_verified':checked,'postgres_copy_tables_verified':receipt['postgres_copy_tables_verified'],
        'scope':'Read-only data recovery acceptance; application/security/browser/reboot acceptance separate'}


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('environment',type=Path);parser.add_argument('backup',type=Path)
    parser.add_argument('--source-site',required=True);parser.add_argument('--volumes',action='store_true')
    parser.add_argument('--report',type=Path,required=True)
    args=parser.parse_args()
    try:
        result=audit(args.environment.resolve(),args.backup.resolve(),args.source_site,args.volumes)
        private_report(args.report,result)
        print('PASS: recovery keys, image identities/platforms and application data counts; private receipt saved')
    except DataMismatch as exc:
        try:private_report(args.report,exc.report)
        except OSError:
            raise SystemExit('Data acceptance failed; diagnostic report could not be saved (use a new private path)') from None
        raise SystemExit('Data acceptance failed; exact table/count differences saved in private diagnostic report') from None
    except (OSError,ValueError,KeyError,subprocess.SubprocessError):
        raise SystemExit('Data acceptance failed; preserve state and inspect private diagnostics') from None
