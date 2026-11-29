#!/usr/bin/env python3
"""Native changed-IP/fail-closed relay proof using an isolated synthetic HTTP fixture.

No restored service is recreated or connected to a different network. Keep the
stopped fixture and private receipts for review; remove only its empty IP blocker.
"""
import argparse
import http.client
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import yaml

ROOT=Path(__file__).resolve().parents[1]


def command(*args):
    result=subprocess.run(list(args),capture_output=True,text=True,timeout=60)
    if result.returncode:raise ValueError('Native fixture command failed; inspect private host state')
    return result.stdout


def run(environment,evidence):
    if (environment/'TEST_ENVIRONMENT').read_text().strip()!='rootedops-full-test':
        raise ValueError('Marked isolated recovery environment required')
    core=yaml.safe_load((environment/'core.yml').read_text())
    if core.get('name')!='rootedops-full-test' or not core.get('networks') or any(n.get('internal') is not True or n.get('external') for n in core['networks'].values()):
        raise ValueError('Private test configuration required')
    # Reuse the already verified WordPress image's PHP CLI. Alpine's minimal
    # BusyBox build does not provide an httpd executable on this recovery host.
    dank=yaml.safe_load((environment/'dank.yml').read_text())
    image=command('docker','image','inspect','--format','{{.Id}}',dank['services']['dank-wordpress']['image']).strip()
    if not image.startswith('sha256:'):raise ValueError('Reviewed cached fixture image required')
    evidence.mkdir(mode=0o700,parents=False,exist_ok=False)
    project='rootedops-relay-'+secrets.token_hex(4)+'-test'
    (evidence/'www').mkdir();page=evidence/'www/index.html';page.write_text('synthetic relay first\n')
    marker=evidence/'TEST_ENVIRONMENT';marker.write_text('rootedops-synthetic-e2e\n')
    compose=evidence/'compose.yml'
    compose.write_text(yaml.safe_dump({'name':project,'services':{'probe':{'image':image,
        'entrypoint':['php'],'command':['-S','0.0.0.0:8000','-t','/srv'],'ports':['127.0.0.1:0:8000'],
        'volumes':[str(evidence/'www')+':/srv:ro'],'networks':['isolated']}},
        'networks':{'isolated':{'internal':True}}},sort_keys=False))
    dc=['docker','compose','-f',str(compose)]
    blocker=project+'-ip-blocker';created_blocker=False;relay=None;started=False
    log=(evidence/'relay.log').open('w');os.chmod(evidence/'relay.log',0o600)
    def identity():
        ids=command(*dc,'ps','-q','probe').split()
        if len(ids)!=1:raise ValueError('Expected one synthetic probe')
        c=json.loads(command('docker','inspect',ids[0]))[0]
        attached=c['NetworkSettings']['Networks']
        if len(attached)!=1:raise ValueError('Synthetic fixture has extra networks')
        network,details=next(iter(attached.items()))
        n=json.loads(command('docker','network','inspect',network))[0]
        if n.get('Internal') is not True or n.get('Labels',{}).get('com.docker.compose.project')!=project:
            raise ValueError('Synthetic fixture network ownership differs')
        return ids[0],network,details['IPAddress']
    try:
        command(*dc,'up','-d','--no-deps','probe');started=True
        first_id,network,first_ip=identity()
        with socket.socket() as s:s.bind(('127.0.0.1',0));port=s.getsockname()[1]
        relay=subprocess.Popen([sys.executable,str(ROOT/'scripts/private_upstream.py'),str(compose),
            '--service','probe','--target-port','8000','--listen-port',str(port)],stdout=log,stderr=log)
        opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
        def read():
            with opener.open('http://127.0.0.1:'+str(port)+'/',timeout=3) as response:return response.read()
        def wait_for(expected):
            deadline=time.monotonic()+20
            while time.monotonic()<deadline:
                if relay.poll() is not None:raise ValueError('Synthetic relay exited')
                try:
                    if read()==expected:return
                except (OSError,urllib.error.URLError,http.client.HTTPException):pass
                time.sleep(.2)
            raise ValueError('Synthetic relay response did not match')
        wait_for(b'synthetic relay first\n')
        command(*dc,'rm','-s','-f','probe')
        # Reserve the old address so recreation must actually change the IP.
        command('docker','run','-d','--name',blocker,'--network',network,'--ip',first_ip,
                '--label','rootedops.synthetic-relay-test='+project,image,'tail','-f','/dev/null')
        created_blocker=True;page.write_text('synthetic relay second\n')
        command(*dc,'up','-d','--no-deps','probe')
        second_id,second_network,second_ip=identity()
        if first_id==second_id or first_ip==second_ip or second_network!=network:
            raise ValueError('Native changed-IP condition was not established')
        wait_for(b'synthetic relay second\n')
        marker.write_text('unmarked\n')
        denied=False
        try:read()
        except (OSError,urllib.error.URLError,http.client.HTTPException):denied=True
        finally:marker.write_text('rootedops-synthetic-e2e\n')
        if not denied:raise ValueError('Unmarked configuration did not fail closed')
        wait_for(b'synthetic relay second\n')
        report={'status':'passed','project':project,'first_container':first_id,'second_container':second_id,
                'address_changed':True,'response_followed_recreation':True,'unmarked_denied':True,
                'recovery_after_marker_restore':True,'network_internal':True,'restored_services_changed':False}
    finally:
        marker.write_text('rootedops-synthetic-e2e\n')
        if relay is not None:
            relay.terminate()
            try:relay.wait(timeout=5)
            except subprocess.TimeoutExpired:relay.kill();relay.wait(timeout=5)
        log.close()
        if created_blocker:
            label=command('docker','inspect','--format','{{index .Config.Labels "rootedops.synthetic-relay-test"}}',blocker).strip()
            if label!=project:raise ValueError('Synthetic blocker identity changed; cleanup refused')
            command('docker','rm','-f',blocker)
        if started:command(*dc,'stop','probe')
    report.update(fixture_stopped=True,blocker_removed=True)
    result=evidence/'result.json'
    fd=os.open(result,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,'w') as stream:json.dump(report,stream,indent=2)
    print('PASS: native changed-IP recreation, unmarked denial and recovery; private evidence retained; synthetic fixture stopped')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('environment',type=Path)
    parser.add_argument('--evidence',type=Path,required=True);args=parser.parse_args()
    try:run(args.environment.resolve(),args.evidence.absolute())
    except (ValueError,KeyError,TypeError,OSError,subprocess.SubprocessError,yaml.YAMLError):
        raise SystemExit('Native relay acceptance failed; preserve the isolated fixture and private evidence') from None
