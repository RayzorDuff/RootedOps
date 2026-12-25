#!/usr/bin/env python3
"""Run historical_completion with the notifications worker's own user, settings and activation.

Run with sudo from the production checkout. The manifest is a private (0600) file.
"""
import argparse
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
UNIT = 'rootedops-historical-completion'
STATE = '/var/lib/rootedops-commerce-notifications'


def command(action, manifest, confirm=None, root=ROOT, user='dankmushrooms'):
    credentials = f'/run/credentials/{UNIT}.service'
    properties = [
        'EnvironmentFile=/run/rootedops/commerce-notifications.env',
        'LoadCredential=commerce-notifications.json:/etc/rootedops/commerce-notifications.json',
        'LoadCredential=authorized:/run/rootedops/commerce-notifications-authorized',
        f'LoadCredential=historical-manifest.json:{manifest}',
        'StateDirectory=rootedops-commerce-notifications', 'StateDirectoryMode=0700', 'UMask=0077',
        f'WorkingDirectory={root}/integrations/commerce',
        f'Environment=PYTHONPATH={root}/integrations/commerce', 'NoNewPrivileges=yes',
    ]
    argv = ['systemd-run', '--pipe', '--wait', '--collect', '--quiet', f'--unit={UNIT}', f'--uid={user}', f'--gid={user}']
    for item in properties:
        argv += ['-p', item]
    argv += [f'{root}/.commerce-venv/bin/python', '-B', f'{root}/integrations/commerce/historical_completion.py', action,
             '--config', f'{credentials}/commerce-notifications.json', '--authorization', f'{credentials}/authorized',
             '--manifest', f'{credentials}/historical-manifest.json', '--ledger', f'{STATE}/ledger.sqlite3']
    return argv + (['--confirm', confirm] if confirm else [])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('preview', 'apply', 'verify'))
    parser.add_argument('--manifest', type=Path, required=True)
    parser.add_argument('--confirm')
    args = parser.parse_args()
    manifest = args.manifest.resolve(strict=True)
    if manifest.stat().st_mode & 0o077:
        parser.error('The manifest must be private: chmod 600')
    sys.exit(subprocess.run(command(args.action, manifest, args.confirm)).returncode)


if __name__ == '__main__':
    main()
