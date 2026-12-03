#!/usr/bin/env python3
"""Loopback-only relay to a marked test project's internal Docker service.

Resolve the running container on every connection so recreation never leaves a
stale bridge IP. No public listeners, credential files or payload logging.
"""
import argparse
import ipaddress
import json
from pathlib import Path
import select
import socket
import socketserver
import subprocess
import time
import yaml


def docker(*args):
    result=subprocess.run(['docker',*args],capture_output=True,text=True,timeout=15,check=False,stdin=subprocess.DEVNULL)
    if result.returncode:raise ValueError('Private Docker service lookup failed')
    return result.stdout


def config_target(path,service,port):
    marker=path.parent/'TEST_ENVIRONMENT'
    if marker.read_text().strip() not in ('rootedops-full-test','rootedops-synthetic-e2e'):
        raise ValueError('Marked isolated test configuration required')
    config=yaml.safe_load(path.read_text())
    if not config.get('networks') or any(n.get('internal') is not True or n.get('external') for n in config['networks'].values()):
        raise ValueError('Every configured network must be internal')
    project=config.get('name','')
    if not project.endswith(('-test','-e2e')):raise ValueError('Explicit test project name required')
    spec=config['services'][service]
    if spec.get('network_mode') or spec.get('container_name'):raise ValueError('Shared/host service identity forbidden')
    ports=set()
    for binding in spec.get('ports',[]):
        if isinstance(binding,str):
            if not binding.startswith('127.0.0.1:'):raise ValueError('Only loopback declarations permitted')
            ports.add(int(binding.rsplit(':',1)[-1].split('/')[0]))
        else:
            if binding.get('host_ip')!='127.0.0.1':raise ValueError('Only loopback declarations permitted')
            ports.add(int(binding['target']))
    if port not in ports:raise ValueError('Target port must be declared by this service')
    return project


def resolve(project,service):
    ids=docker('ps','-q','--filter','label=com.docker.compose.project='+project,
               '--filter','label=com.docker.compose.service='+service).split()
    if len(ids)!=1:raise ValueError('Expected exactly one running test service')
    container=json.loads(docker('inspect',ids[0]))[0]
    labels=container['Config'].get('Labels') or {}
    if labels.get('com.docker.compose.project')!=project or labels.get('com.docker.compose.service')!=service:
        raise ValueError('Service identity changed')
    if not container.get('State',{}).get('Running') or container.get('HostConfig',{}).get('NetworkMode')=='host':
        raise ValueError('Service is not privately running')
    networks=container.get('NetworkSettings',{}).get('Networks') or {}
    if not networks:raise ValueError('No private network attached')
    addresses=[]
    for name,attachment in networks.items():
        network=json.loads(docker('network','inspect',name))[0]
        if network.get('Internal') is not True or (network.get('Labels') or {}).get('com.docker.compose.project')!=project:
            raise ValueError('Live service has an external or shared network')
        address=attachment.get('IPAddress')
        if address:
            ip=ipaddress.ip_address(address)
            if ip.version!=4 or not ip.is_private or ip.is_loopback:raise ValueError('Unexpected bridge address')
            addresses.append(address)
    for bindings in (container.get('NetworkSettings',{}).get('Ports') or {}).values():
        if any(p.get('HostIp')!='127.0.0.1' for p in bindings or []):raise ValueError('Live service has a public port')
    if not addresses:raise ValueError('No private IPv4 address available')
    return sorted(addresses)[0]


def forward(client,target,idle=300):
    readers=[client,target];deadline=time.monotonic()+idle
    while readers:
        ready,_,_=select.select(readers,[],[],min(10,max(0,deadline-time.monotonic())))
        if not ready:
            if time.monotonic()>=deadline:return
            continue
        for source in ready:
            destination=target if source is client else client
            data=source.recv(65536)
            if not data:
                readers.remove(source)
                try:destination.shutdown(socket.SHUT_WR)
                except OSError:pass
            else:
                destination.sendall(data);deadline=time.monotonic()+idle


class Relay(socketserver.ThreadingTCPServer):
    allow_reuse_address=True
    daemon_threads=True


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('compose',type=Path)
    parser.add_argument('--service',required=True)
    parser.add_argument('--target-port',required=True,type=int)
    parser.add_argument('--listen-port',required=True,type=int)
    parser.add_argument('--check-only',action='store_true')
    args=parser.parse_args()
    if not 1<=args.listen_port<=65535:parser.error('Invalid loopback port')
    project=config_target(args.compose.resolve(),args.service,args.target_port)
    def connect():
        # Re-read guards and resolve fresh IDs at connection time, including all
        # attached network checks; no cached address survives a recreation.
        if config_target(args.compose.resolve(),args.service,args.target_port)!=project:
            raise ValueError('Test project changed')
        return socket.create_connection((resolve(project,args.service),args.target_port),timeout=10)
    if args.check_only:
        with connect():pass
        print('PASS: marked test service reachable through its private bridge')
        return
    class Handler(socketserver.BaseRequestHandler):
        def handle(self):
            try:
                with connect() as target:
                    self.request.settimeout(10)
                    forward(self.request,target)
            except (OSError,ValueError,KeyError,subprocess.SubprocessError):
                # Never log session contents, URLs, SQL, credentials or arbitrary
                # exceptions from Docker's private configuration.
                pass
    with Relay(('127.0.0.1',args.listen_port),Handler) as server:
        print('Serving loopback-only private upstream for '+project+'/'+args.service,flush=True)
        server.serve_forever()


if __name__=='__main__':
    try:main()
    except (OSError,ValueError,KeyError,subprocess.SubprocessError):
        raise SystemExit('Private upstream refused; check marked test configuration and service state') from None
