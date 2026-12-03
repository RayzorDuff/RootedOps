#!/usr/bin/env python3
"""Create/check an independent synthetic administrator only in a live isolated clone.

Never changes an existing recovery user's password, groups or identity.
Credentials stay in an exclusive 0600 operator-owned file; never print them.
"""
import argparse
import json
import os
from pathlib import Path
import secrets
import subprocess
import yaml

USER='test3-recovery-admin'
GROUP='test3-recovery-admins'
PURPOSE='RootedOps isolated independent administrator fixture'


def docker(*args,env=None):
    r=subprocess.run(['docker',*args],capture_output=True,text=True,env=env,timeout=120)
    if r.returncode:raise ValueError('Private test administrator command failed')
    return r.stdout


def guard(config,container,networks):
    if config.get('name')!='rootedops-full-test' or not config.get('networks'):
        raise ValueError('Dedicated full-test project required')
    if any(n.get('internal') is not True or n.get('external') for n in config['networks'].values()):
        raise ValueError('Every test network must be internal')
    labels=container['Config'].get('Labels') or {}
    if labels.get('com.docker.compose.project')!='rootedops-full-test' or labels.get('com.docker.compose.service')!='authentik-server':
        raise ValueError('Live test service identity mismatch')
    if not container['State'].get('Running') or container['HostConfig'].get('NetworkMode')=='host':
        raise ValueError('Private running test service required')
    attached=container['NetworkSettings'].get('Networks') or {}
    if not attached or set(attached)!=set(networks):raise ValueError('Incomplete live network inventory')
    for network in networks.values():
        if network.get('Internal') is not True or (network.get('Labels') or {}).get('com.docker.compose.project')!='rootedops-full-test':
            raise ValueError('Live network permits external/shared access')
    for bindings in (container['NetworkSettings'].get('Ports') or {}).values():
        if any(b.get('HostIp')!='127.0.0.1' for b in bindings or []):raise ValueError('Public test listener forbidden')


CODE='''
import os
from authentik.core.models import User,Group
create=os.environ['ROOTEDOPS_TEST_ADMIN_CREATE']=='1'
username='test3-recovery-admin'
u=User.objects.filter(username=username).first()
if u is None:
    if not create:raise ValueError('Synthetic administrator absent')
    u=User(username=username,name='Synthetic Test3 recovery administrator',email='test3-admin@example.com',is_active=True,attributes={'rootedops_test3_fixture':True})
    u.set_password(os.environ['ROOTEDOPS_TEST_ADMIN_PASSWORD']);u.save()
if not u.attributes.get('rootedops_test3_fixture') or not u.is_active or not u.check_password(os.environ['ROOTEDOPS_TEST_ADMIN_PASSWORD']):
    raise ValueError('Synthetic identity or credential drift; no password reset allowed')
g=Group.objects.filter(name='test3-recovery-admins').first()
if g is None and create:g=Group.objects.create(name='test3-recovery-admins',is_superuser=True,attributes={'rootedops_test3_fixture':True})
if g is None or not g.is_superuser or not g.attributes.get('rootedops_test3_fixture'):
    raise ValueError('Synthetic admin group drift')
if create:u.ak_groups.add(g)
if not u.ak_groups.filter(pk=g.pk).exists() or not u.is_superuser:raise ValueError('Independent local administrator unavailable')
print('TEST3_ADMIN_PASS: independent synthetic local administrator credentials verified')
'''


def run(output,credentials,create=False):
    if (output/'TEST_ENVIRONMENT').read_text().strip()!='rootedops-full-test':
        raise ValueError('Marked full-test clone required')
    config=yaml.safe_load((output/'core.yml').read_text())
    ids=docker('ps','-q','--filter','label=com.docker.compose.project=rootedops-full-test',
               '--filter','label=com.docker.compose.service=authentik-server').split()
    if len(ids)!=1:raise ValueError('Exactly one running test server required')
    container=json.loads(docker('inspect',ids[0]))[0]
    networks={n:json.loads(docker('network','inspect',n))[0] for n in container['NetworkSettings'].get('Networks',{})}
    guard(config,container,networks)
    if credentials.is_symlink():raise ValueError('Credential symlink forbidden')
    if not credentials.exists():
        if not create:raise ValueError('Private fixture credentials absent')
        value={'purpose':PURPOSE,'environment':str(output.resolve()),'username':USER,'password':secrets.token_urlsafe(48)}
        fd=os.open(credentials,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        with os.fdopen(fd,'w') as stream:json.dump(value,stream)
        if os.geteuid()==0:
            owner=credentials.parent.stat();os.chown(credentials,owner.st_uid,owner.st_gid)
    if credentials.stat().st_mode&0o777!=0o600:raise ValueError('Private mode 0600 required')
    value=json.loads(credentials.read_text())
    if value.get('purpose')!=PURPOSE or value.get('environment')!=str(output.resolve()) or value.get('username')!=USER or len(value.get('password',''))<32:
        raise ValueError('Private fixture identity mismatch')
    environment=dict(os.environ,ROOTEDOPS_TEST_ADMIN_PASSWORD=value['password'],ROOTEDOPS_TEST_ADMIN_CREATE='1' if create else '0')
    result=docker('exec','-e','ROOTEDOPS_TEST_ADMIN_PASSWORD','-e','ROOTEDOPS_TEST_ADMIN_CREATE',ids[0],'ak','shell','-c',CODE,env=environment)
    if 'TEST3_ADMIN_PASS:' not in result:raise ValueError('No local administrator acceptance sentinel')
    print('PASS: isolated synthetic administrator verified; private credentials retained. Browser/MFA acceptance separate.')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('environment',type=Path)
    parser.add_argument('--credentials',type=Path,required=True);parser.add_argument('--create',action='store_true')
    args=parser.parse_args()
    try:run(args.environment.resolve(),args.credentials.absolute(),args.create)
    except (OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError,yaml.YAMLError):
        raise SystemExit('Synthetic administrator operation refused/failed; preserve private state; no existing password reset') from None
