#!/usr/bin/env python3
"""Inventory of hostnames under a domain that is being retired. Reads only, and prints no configuration values.

check      fail if a tracked file uses a name that is not in the inventory: new names belong to the replacement domain
report     where each name is still used in this repository, and what its migration needs
installed  the same names in private or installed files: file, line and setting name only
"""
import argparse
import json
from pathlib import Path
import re
import socket
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
INVENTORY = ROOT / 'config/hostnames/danks.store.json'
KINDS = {'service', 'redirect', 'identifier', 'test'}
# Records of what was true at the time; they are not rewritten.
HISTORY = ('docs/engineering/archive/', 'docs/engineering/acceptance/', 'docs/engineering/context/', 'docs/operations/evidence/',
           'releases/', 'CHANGELOG.md', 'config/hostnames/')


def load(path=INVENTORY):
    inventory = json.loads(path.read_text())
    for name, entry in inventory['names'].items():
        if entry['kind'] not in KINDS or not name.endswith(inventory['domain']) or not entry['purpose'] \
                or entry['target'] and not entry['target'].endswith(inventory['replacement']) \
                or entry['kind'] == 'service' and not entry['needs']:
            raise SystemExit(f'Invalid inventory entry: {name}')
    return inventory


def find(text, domain):
    """(line number, name) for each name. Names assembled at run time are not found."""
    pattern = re.compile(r'(?<![a-z0-9._-])((?:[a-z0-9_-]+\.)*' + re.escape(domain) + r')(?![a-z0-9_-]|\.[a-z0-9])', re.I)
    for number, line in enumerate(text.splitlines(), 1):
        for match in pattern.finditer(line.replace(':-', ': ').replace('*.', '')):  # ${NAME:-default}, wildcard names
            yield number, match[1].lower()


def tracked(domain):
    files = subprocess.check_output(['git', 'grep', '-lIiF', domain], cwd=ROOT, text=True).splitlines()
    return [f for f in files if not f.startswith(HISTORY)]


def usage(inventory):
    found = {}
    for file in tracked(inventory['domain']):
        for number, name in find((ROOT / file).read_text(), inventory['domain']):
            found.setdefault(name, {}).setdefault(file, number)
    return found


def check(inventory):
    unknown = {name: places for name, places in usage(inventory).items() if name not in inventory['names']}
    for name, places in sorted(unknown.items()):
        for file, number in places.items():
            print(f'{file}:{number}: {name} is not in the inventory; use {inventory["replacement"]} for new names', file=sys.stderr)
    if not unknown:
        print(f'No new names under {inventory["domain"]}.')
    return 1 if unknown else 0


def resolves(name):
    try:
        socket.getaddrinfo(name, 443, type=socket.SOCK_STREAM)
        return 'yes'
    except socket.gaierror:
        return 'no'


def report(inventory, dns):
    found = usage(inventory)
    for name, entry in inventory['names'].items():
        places = found.get(name, {})
        code = [f for f in places if not f.startswith(('tests/', 'docs/')) and '/tests/' not in f]
        target = entry['target'] or 'none'
        print(f'{name} [{entry["kind"]}] -> {target}: {entry["purpose"]}')
        print(f'  used in {len(places)} files, {len(code)} of them code or configuration')
        if dns and '@' not in name:
            print(f'  DNS: {name} {resolves(name)}' + (f', {target} {resolves(target)}' if entry['target'] else ''))
        for need in entry['needs']:
            print(f'  needs: {need}')
        if entry.get('never_rename'):
            print(f'  keep: {entry["never_rename"]}')
        if entry['kind'] == 'service':
            for file in code:
                print(f'    {file}:{places[file]}')
    return 0


def installed(inventory, paths):
    unreadable = unknown = 0
    for path in paths:
        files = sorted(p for p in path.rglob('*') if p.is_file()) if path.is_dir() else [path]
        for file in files:
            try:
                text = file.read_text(errors='replace')
            except OSError as error:
                print(f'{file}: not read ({error.strerror})', file=sys.stderr)
                unreadable += 1
                continue
            lines = text.splitlines()
            for number, name in find(text, inventory['domain']):
                setting = re.match(r'\s*(?:export\s+)?([A-Z][A-Z0-9_]*)=', lines[number - 1])
                directive = re.match(r'\s*(server_name|ssl_certificate(?:_key)?|proxy_pass|return|rewrite|location)\b', lines[number - 1])
                where = (setting or directive)[1] if setting or directive else 'other'
                known = name in inventory['names']
                unknown += not known
                print(f'{file}:{number}: {name} ({where}){"" if known else " NOT IN THE INVENTORY"}')
    return 1 if unreadable or unknown else 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('action', choices=('check', 'report', 'installed'))
    parser.add_argument('paths', nargs='*', type=Path, help='installed: files or directories to read')
    parser.add_argument('--dns', action='store_true', help='report: look up whether the old and new names exist')
    args = parser.parse_args(argv)
    if (args.action == 'installed') != bool(args.paths):
        parser.error('Name the files to read with installed, and only there')
    inventory = load()
    if args.action == 'installed':
        return installed(inventory, args.paths)
    return check(inventory) if args.action == 'check' else report(inventory, args.dns)


if __name__ == '__main__':
    sys.exit(main())
