#!/usr/bin/env python3
"""Adopt byte-identical managed MU plugins after isolated archive acceptance.

Keeps original restored bind payloads and the prior private Compose unchanged.
Does not start/recreate containers, change databases or allow a code upgrade.
"""
import argparse
import hashlib
import os
from pathlib import Path
import tempfile
import yaml

ROOT=Path(__file__).resolve().parents[1]
PLUGINS=('rootedops-customer-webhook.php','rootedops-fulfillment.php',
         'rootedops-ecwid-history.php','rootedops-shipping-default.php','rootedops-jurisdiction.php')
DEST='/var/www/html/wp-content/mu-plugins/'


def prepare(output,repository=ROOT,apply=False):
    if (output/'TEST_ENVIRONMENT').read_text().strip()!='rootedops-full-test':
        raise ValueError('Marked isolated full-test environment required')
    path=output/'dank.yml';original=path.read_bytes();config=yaml.safe_load(original)
    if config.get('name')!='dank-store-test':raise ValueError('Dedicated Dank test project required')
    if not config.get('networks') or any(n.get('internal') is not True or n.get('external') for n in config['networks'].values()):
        raise ValueError('All test networks must be internal')
    for spec in config['services'].values():
        if spec.get('network_mode') or spec.get('container_name'):
            raise ValueError('Shared or fixed container identity forbidden')
        for binding in spec.get('ports',[]):
            if isinstance(binding,str):private=binding.startswith('127.0.0.1:')
            else:private=binding.get('host_ip')=='127.0.0.1'
            if not private:raise ValueError('Public test ports forbidden')
    files={};changed=False
    for service in ('dank-wordpress','dank-wordpress-cli'):
        mounts=config['services'][service]['volumes']
        for name in PLUGINS:
            target=DEST+name
            matches=[(i,m) for i,m in enumerate(mounts) if
                     (m.split(':')[1] if isinstance(m,str) else m['target'])==target]
            if len(matches)!=1:raise ValueError('Ambiguous or missing managed plugin mount')
            index,mount=matches[0]
            old=Path(mount.split(':')[0] if isinstance(mount,str) else mount['source'])
            if not old.is_absolute():old=path.parent/old
            source=repository/'wordpress/dank-mu-plugins'/name
            if old.is_symlink() or source.is_symlink() or not old.is_file() or not source.is_file():
                raise ValueError('Managed plugins require regular non-symlink files')
            if hashlib.sha256(old.read_bytes()).digest()!=hashlib.sha256(source.read_bytes()).digest():
                raise ValueError('Restored plugin differs from repository; review privately before adoption')
            desired={'type':'bind','source':str(source.resolve()),'target':target,
                     'read_only':True,'bind':{'create_host_path':False}}
            changed=changed or mount!=desired
            mounts[index]=desired;files[name]=source
    if apply:
        # Only reviewed public PHP code; never relax permissions on quarantine.
        for source in files.values():source.chmod(0o644)
        if changed:
            prior=output/'dank.yml.before-managed-plugins'
            fd=os.open(prior,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
            with os.fdopen(fd,'wb') as stream:stream.write(original)
            fd,name=tempfile.mkstemp(prefix='dank-managed-',dir=output)
            try:
                with os.fdopen(fd,'w') as stream:yaml.safe_dump(config,stream,sort_keys=False)
                if path.read_bytes()!=original:raise ValueError('Test configuration changed during preparation')
                os.replace(name,path)
            finally:
                if os.path.exists(name):os.unlink(name)
    return changed


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('environment',type=Path);parser.add_argument('--apply',action='store_true')
    args=parser.parse_args()
    try:
        changed=prepare(args.environment.resolve(),apply=args.apply)
        print(('APPLIED' if args.apply else 'PLAN')+': four byte-identical managed plugin mounts; '+
              ('recreate only the isolated WordPress service' if changed else 'configuration already matches'))
    except (ValueError,KeyError,TypeError,OSError,yaml.YAMLError):
        raise SystemExit('Managed test binding preparation failed; preserve state and inspect privately') from None
