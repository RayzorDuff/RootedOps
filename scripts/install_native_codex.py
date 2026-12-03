#!/usr/bin/env python3
"""Install reviewed host-only tools as the operator; never authenticates Codex."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tarfile
import urllib.request
import uuid

ROOT=Path(__file__).resolve().parents[1]
MARKER='# RootedOps managed native tool'
PATH_BLOCK='''\n# >>> RootedOps native operator tools >>>
case "$PATH" in
  "$HOME/.local/bin"|"$HOME/.local/bin":*) ;;
  *) export PATH="$HOME/.local/bin:$PATH" ;;
esac
# <<< RootedOps native operator tools <<<
'''


def sha(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda:stream.read(1024*1024),b''):h.update(chunk)
    return h.hexdigest()


def directory(path):
    path=Path(path);path.mkdir(parents=True,exist_ok=True,mode=0o700)
    if path.is_symlink() or path.stat().st_uid!=os.getuid() or path.stat().st_mode&0o022:raise RuntimeError('unsafe operator directory')
    return path


def atomic(path,text,mode=0o600):
    tmp=path.with_name('.'+path.name+'.'+uuid.uuid4().hex)
    fd=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_EXCL,mode)
    with os.fdopen(fd,'w') as stream:stream.write(text);stream.flush();os.fsync(stream.fileno())
    os.replace(tmp,path)


def profile(path):
    if path.exists() or path.is_symlink():
        if path.is_symlink() or path.stat().st_uid!=os.getuid() or not path.is_file() or path.stat().st_mode&0o022:raise RuntimeError('unsafe shell profile')
        content=path.read_text();mode=path.stat().st_mode&0o777
    else:content='';mode=0o644
    if '# >>> RootedOps native operator tools >>>' not in content:atomic(path,content+PATH_BLOCK,mode)


def command(argv,env,log):
    with log.open('ab') as stream:
        result=subprocess.run(argv,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=stream)
        stream.write(result.stdout)
    if result.returncode:raise RuntimeError('tool installation/version command failed; inspect private log')
    return result.stdout.decode().strip()


def verify(bundle,config,env,log):
    node=bundle/'node/bin/node';npm=bundle/'node/lib/node_modules/npm/bin/npm-cli.js'
    codex=bundle/'codex/node_modules/@openai/codex/bin/codex.js'
    expected=[([str(node),'--version'],'v'+config['node']),
              ([str(node),str(npm),'--version'],config['npm']),
              ([str(node),str(codex),'--version'],'codex-cli '+config['codex'])]
    for argv,value in expected:
        if command(argv,env,log)!=value:raise RuntimeError('installed tool version mismatch')


def install(home=None):
    if os.geteuid()==0:raise RuntimeError('run the user-local installer as a non-root operator')
    home=Path.home() if home is None else Path(home)
    if not home.is_absolute() or home.is_symlink() or home.stat().st_uid!=os.getuid():raise RuntimeError('operator HOME ownership mismatch')
    config=json.loads((ROOT/'tools/native-codex/runtime.json').read_text())
    target=config['platforms'].get(platform.machine())
    if platform.system()!='Linux' or not target:raise RuntimeError('supported operator platforms: Linux x86_64/aarch64')
    if __import__('datetime').date.today().isoformat()>=config['node_support_end']:raise RuntimeError('review the Node runtime pin before its support end')
    local=directory(home/'.local');bindir=directory(local/'bin');share=directory(local/'share')
    store=directory(share/'rootedops-native-tools')
    for name in ('node','npm','codex'):
        path=bindir/name
        if path.exists() or path.is_symlink():
            if path.is_symlink() or not path.is_file() or not path.read_text().startswith('#!/bin/sh\n'+MARKER):
                raise RuntimeError('existing unmanaged local tool; preserve it and review migration')
    lock=os.open(store/'install.lock',os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600)
    try:
        if os.fstat(lock).st_uid!=os.getuid() or os.fstat(lock).st_mode&0o077:raise RuntimeError('unsafe installer lock permissions')
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise RuntimeError('another operator tool installation holds the lock') from None
        log=store/'installation.log';log.touch(mode=0o600,exist_ok=True)
        if log.is_symlink() or log.stat().st_uid!=os.getuid() or log.stat().st_mode&0o077:raise RuntimeError('unsafe private installation log')
        user_config=store/'npm-user.npmrc';global_config=store/'npm-global.npmrc'
        atomic(user_config,'');atomic(global_config,'')
        env={k:v for k,v in os.environ.items() if not k.lower().startswith('npm_config_') and k not in ('NODE_OPTIONS','NODE_PATH')}
        env.update(HOME=str(home),PATH='/usr/bin:/bin',NPM_CONFIG_USERCONFIG=str(user_config),NPM_CONFIG_GLOBALCONFIG=str(global_config),
                   NPM_CONFIG_CACHE=str(directory(store/'npm-cache')),NPM_CONFIG_ENGINE_STRICT='true')
        release='node-'+config['node']+'-codex-'+config['codex']+'-'+target['node_arch']
        final=store/release
        sources=ROOT/'tools/native-codex'
        source_seal={name:sha(sources/name) for name in ('runtime.json','package.json','package-lock.json')}
        if final.exists():
            if json.loads((final/'receipt.json').read_text())['source_seal']!=source_seal:raise RuntimeError('installed source pin differs; preserve previous bundle for review')
            verify(final,config,env,log)
            disposition='already-installed'
        else:
            stage=directory(store/('stage-'+uuid.uuid4().hex))
            # Keep failed stage and log; no credential or existing installation is removed.
            try:
                filename='node-v'+config['node']+'-linux-'+target['node_arch']+'.tar.xz'
                archive=stage/'node.tar.xz'
                url='https://nodejs.org/dist/v'+config['node']+'/'+filename
                with urllib.request.urlopen(url,timeout=120) as source,archive.open('xb') as output:
                    while data:=source.read(1024*1024):output.write(data)
                if sha(archive)!=target['sha256']:raise RuntimeError('Node archive checksum mismatch')
                unpack=directory(stage/'unpack')
                with tarfile.open(archive) as tar:tar.extractall(unpack,filter='data')
                (unpack/filename.removesuffix('.tar.xz')).rename(stage/'node')
                codex=directory(stage/'codex')
                for name in ('package.json','package-lock.json'):(codex/name).write_bytes((sources/name).read_bytes())
                env['PATH']=str(stage/'node/bin')+':/usr/bin:/bin'
                command([str(stage/'node/bin/node'),str(stage/'node/lib/node_modules/npm/bin/npm-cli.js'),
                         'ci','--prefix',str(codex),'--ignore-scripts','--no-audit','--no-fund','--registry=https://registry.npmjs.org'],env,log)
                verify(stage,config,env,log)
                atomic(stage/'receipt.json',json.dumps({'status':'installed','uid':os.getuid(),'versions':config,
                       'source_seal':source_seal,'authentication':'not performed'},indent=2))
                stage.rename(final);disposition='installed'
            except Exception:
                atomic(store/'last-failure.json',json.dumps({'status':'failed','stage':str(stage),'log':str(log),'prior_installation_preserved':True}))
                raise
        current=store/'current'
        if current.exists() and not current.is_symlink():raise RuntimeError('unmanaged current installation path')
        link=store/('.current-'+uuid.uuid4().hex);link.symlink_to(final.name);os.replace(link,current)
        launch={
            'node':'exec "$bundle/node/bin/node" "$@"',
            'npm':'exec "$bundle/node/bin/node" "$bundle/node/lib/node_modules/npm/bin/npm-cli.js" "$@"',
            'codex':'exec "$bundle/node/bin/node" "$bundle/codex/node_modules/@openai/codex/bin/codex.js" "$@"'}
        for name,exec_line in launch.items():
            atomic(bindir/name,'#!/bin/sh\n'+MARKER+'\nbundle="$HOME/.local/share/rootedops-native-tools/current"\n'+exec_line+'\n',0o755)
        for name in ('.profile','.bashrc'):
            profile(home/name)
        for name in ('.bash_profile','.bash_login'):
            if (home/name).exists():profile(home/name)
        # No ~/.codex config/auth writes, agent execution, or approval flag changes.
        result={'status':disposition,'node':config['node'],'npm':config['npm'],'codex':config['codex'],
                'prefix':str(local),'uid':os.getuid(),'authentication':'not performed'}
        atomic(store/'latest-result.json',json.dumps(result,indent=2))
        return result
    finally:os.close(lock)


if __name__=='__main__':
    os.umask(0o077)
    try:print(json.dumps(install()))
    except Exception as exc:
        print('Native operator tooling failed: '+str(exc),file=sys.stderr)
        raise SystemExit(1) from None
