#!/usr/bin/env python3
"""Check and create commerce credentials in the private .env without displaying a value.

``check`` lists the settings each role still needs. ``generate`` fills only settings that are empty.
``rotate`` replaces one generated setting after confirmation. Output contains names, never values. Settings
issued elsewhere (database logins, ERPNext, WooCommerce and Clover keys) are reported and never invented.
"""
import argparse
import json
import os
from pathlib import Path
import re
import secrets
import stat
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from commerce_order_worker_env import FORBIDDEN_VALUES, ROLES  # noqa: E402

# name: (generator, who else must receive the value before it works)
GENERATED = {
    'DANK_MP_ZERO_BALANCE_KEY': (lambda: secrets.token_hex(32),
                                 'WordPress reads it from this .env when its container is recreated; project notifications again'),
    'DANK_MP_PAID_COMPLETION_KEY': (lambda: secrets.token_hex(32),
                                    'WordPress reads it from this .env when its container is recreated; project notifications again'),
    'DANK_MP_CASH_COMPLETION_KEY': (lambda: secrets.token_hex(32),
                                    'WordPress reads it from this .env when its container is recreated; project notifications again'),
    'COMMERCE_CASH_EVIDENCE_KEY': (lambda: secrets.token_urlsafe(48),
                                   'run commerce_cash_config.py --dotenv to copy it to the ERPNext site configuration; '
                                   'project worker again'),
    'COMMERCE_CATALOG_REQUESTS_TOKEN': (lambda: secrets.token_urlsafe(48),
                                        'n8n reads it from this .env when its container is recreated; project catalog-requests again'),
    'COMMERCE_CATALOG_METADATA_TOKEN': (lambda: secrets.token_urlsafe(48),
                                        'n8n reads it from this .env when its container is recreated; project catalog-metadata again'),
    'COMMERCE_TAX_METADATA_TOKEN': (lambda: secrets.token_urlsafe(48),
                                    'n8n reads it from this .env when its container is recreated; project tax-metadata again'),
    'COMMERCE_ORDER_OPERATOR_TOKEN': (lambda: secrets.token_urlsafe(48),
                                      'set the same bearer token in the Appsmith order admission datasource; project operator again'),
}


def read(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd) as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) & 0o077:
            raise ValueError('A private (0600) regular .env file is required')
        return handle.read(), info


def settings(text):
    found = {}
    for line in text.splitlines():
        name, separator, value = line.partition('=')
        name = name.strip()
        if separator and re.fullmatch('[A-Z][A-Z0-9_]*', name):
            if name in found and name in GENERATED:
                raise ValueError(f'{name} is defined twice')
            found[name] = value.strip()
    return found


def usable(value):
    return bool(value) and value not in ('""', "''") and not any(mark in value for mark in FORBIDDEN_VALUES)


def check(text, roles):
    present = {name for name, value in settings(text).items() if usable(value)}
    report = {}
    for role in roles:
        missing = sorted(ROLES[role]['required'] - present)
        report[role] = dict(ready=not missing, missing=missing,
                            can_generate=[name for name in missing if name in GENERATED],
                            optional_not_set=sorted(ROLES[role]['optional'] - present))
    return report


def write(path, info, text):
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix='.env.')
    try:
        with os.fdopen(fd, 'w') as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o600)
        if (info.st_uid, info.st_gid) != (os.geteuid(), os.getegid()):
            os.chown(temporary, info.st_uid, info.st_gid)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def assign(text, name, value):
    """The dotenv text with exactly one definition of name."""
    pattern = re.compile(rf'^[ \t]*{name}[ \t]*=.*$', re.M)
    if len(pattern.findall(text)) > 1:
        raise ValueError(f'{name} is defined twice')
    line = f'{name}={value}'
    return pattern.sub(lambda _: line, text) if pattern.search(text) else text.rstrip('\n') + '\n' + line + '\n'


def store(path, names, *, replace=False):
    text, info = read(path)
    current = settings(text)
    changed = []
    for name in names:
        if usable(current.get(name)) and not replace:
            continue
        text = assign(text, name, GENERATED[name][0]())
        changed.append(name)
    if changed:
        write(path, info, text)
    return changed


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='command', required=True)
    for command in ('check', 'generate', 'rotate'):
        one = sub.add_parser(command)
        one.add_argument('--dotenv', type=Path, required=True)
        if command == 'check':
            one.add_argument('--roles', nargs='+', choices=sorted(ROLES), default=sorted(ROLES))
        else:
            one.add_argument('--name', action='append', required=True, choices=sorted(GENERATED))
    parser_rotate = sub.choices['rotate']
    parser_rotate.add_argument('--confirm', required=True, help='Repeat the name being rotated')
    args = parser.parse_args()
    if args.command == 'check':
        print(json.dumps(check(read(args.dotenv)[0], args.roles), indent=2))
        return
    if args.command == 'rotate' and args.name != [args.confirm]:
        parser.error('Rotate one name at a time and repeat it in --confirm')
    changed = store(args.dotenv, args.name, replace=args.command == 'rotate')
    print(json.dumps(dict(changed=changed, kept=[n for n in args.name if n not in changed],
                          next_steps={name: GENERATED[name][1] for name in changed}), indent=2))


if __name__ == '__main__':
    main()
