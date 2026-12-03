#!/usr/bin/env python3
"""Once-only explicit service startup in reviewed synthetic full-stack fixtures."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import yaml
from recovery_application_producer import guard
from recovery_orchestrator import Blocked,digest,read,write
from host_recovery import projects,command

ALLOWED={'authentik-server','erpnext-backend','erpnext-frontend','erpnext-websocket',
         'dank-wordpress','rootedpsyche-wordpress','nocodb'}


def start(f):
    guard({'machine_id':f['machine_id']},f)
    selected=f['services']
    if not selected or len(set(selected))!=len(selected) or set(selected)-ALLOWED:
        raise Blocked('unreviewed_service_startup_forbidden')
    calls=[];seen=[];output=Path(f['environment'])
    # Validate EVERY selected project before starting the first service.
    for env,path,profiles in projects(output):
        if not path.exists():continue
        config=yaml.safe_load(path.read_text());services=config.get('services',{})
        group=[s for s in selected if s in services]
        if not group:continue
        if not config.get('networks') or any(n.get('Internal',n.get('internal')) is not True or n.get('external') for n in config['networks'].values()):
            raise Blocked('startup_network_not_internal')
        for name in group:
            service=services[name]
            if service.get('network_mode') or any(not str(port).startswith('127.0.0.1:') for port in service.get('ports',[])):
                raise Blocked('startup_public_network_forbidden')
            if 'wordpress' in name and not re.search(r"DISABLE_WP_CRON['\"]\s*,\s*true\s*\)",str(service.get('environment',{}).get('WORDPRESS_CONFIG_EXTRA',''))):
                raise Blocked('startup_wordpress_cron_not_disabled')
            if (service.get('build') or service.get('pull_policy')!='never'
                    or not re.fullmatch(r'(sha256:[0-9a-f]{64}|[^\s]+@sha256:[0-9a-f]{64})',service.get('image',''))):
                raise Blocked('startup_requires_prepared_exact_images')
        seen+=group
        calls.append(command(env,path,profiles)+['up','-d','--no-deps','--no-build','--pull','never','--no-recreate',*group])
    if sorted(seen)!=sorted(selected):raise Blocked('startup_service_missing_or_ambiguous')
    for argv in calls:subprocess.run(argv,check=True,stdin=subprocess.DEVNULL)
    return {'status':'passed','checks':len(seen),'scope':'Explicit service startup only; no readiness/application claim'}


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--fixture',type=Path,required=True)
    p.add_argument('--fixture-sha256',required=True);p.add_argument('--receipt',type=Path,required=True)
    a=p.parse_args();os.umask(0o077)
    if digest(a.fixture)!=a.fixture_sha256:raise Blocked('startup_fixture_changed')
    write(a.receipt,start(read(a.fixture)),exclusive=True)


if __name__=='__main__':main()
