"""Integration identities across a real backup and restore. Run by scripts/commerce_frappe_ci.sh in the bench sites directory.

Each step sends one JSON request on standard input to a new bench Python, as the provisioning tool does. Credentials are
random and exist only on the disposable sites. Nothing here prints one.
"""
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys

IDENTITY = Path('/opt/identity')
FIXTURE = Path('/tmp/identity-fixture.json')
BOOTSTRAP = ("import json, sys; data = json.load(sys.stdin); scope = {'__name__': 'identity'}; "
             "exec(compile(data['source'], 'erpnext_identity_frappe.py', 'exec'), scope); scope['main'](data['request'])")


def call(site, op, name, authorization, **extra):
    """One operation; fails if any output carries the credential."""
    source = (IDENTITY / 'erpnext_identity_frappe.py').read_text()
    request = dict(op=op, site=site, user=f'{name}+restore@example.com', authorization=authorization,
                   profile=json.loads((IDENTITY / 'profiles' / f'{name}.json').read_text()), **extra)
    done = subprocess.run([sys.executable, '-c', BOOTSTRAP], input=json.dumps(dict(source=source, request=request)),
                          capture_output=True, text=True, timeout=300)
    key, secret = authorization.removeprefix('token ').split(':')
    assert secret not in done.stdout + done.stderr, f'{name}: {op} printed the secret'
    assert key not in done.stdout + done.stderr, f'{name}: {op} printed the key'
    mark = '@@ROOTEDOPS-ERPNEXT-IDENTITY@@ '
    lines = [line for line in done.stdout.splitlines() if line.startswith(mark)]
    assert len(lines) == 1, f'{name}: {op} gave no result: {done.stderr[-1500:]}'
    return json.loads(lines[0].removeprefix(mark))


def stored_state(site):
    """Everything a read-only check must leave alone, as hashes."""
    import frappe
    frappe.init(site=site, sites_path='.')
    frappe.connect()
    try:
        return [list(frappe.db.sql(query)) for query in (
            "select doctype, name, fieldname, sha2(password, 256) from __Auth order by 1, 2, 3",
            "select name, modified, sha2(ifnull(api_key, ''), 256) from tabUser order by 1",
            "select parent, role, name, modified from `tabCustom DocPerm` order by 1, 2, 3",
            "select parent, role from `tabHas Role` order by 1, 2")]
    finally:
        frappe.destroy()


def issue(site):
    fixture = {}
    for path in sorted((IDENTITY / 'profiles').glob('*.json')):
        fixture[path.stem] = f'token {secrets.token_hex(8)}:{secrets.token_hex(16)}'
        result = call(site, 'provision', path.stem, fixture[path.stem],
                      credential={'mode': 'issue', 'authorization': fixture[path.stem]})
        assert result['ok'], (path.stem, result)
        again = call(site, 'provision', path.stem, fixture[path.stem],
                     credential={'mode': 'issue', 'authorization': f'token {secrets.token_hex(8)}:{secrets.token_hex(16)}'})
        assert again.get('error') == 'credential_exists', (path.stem, again)
    with os.fdopen(os.open(FIXTURE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as file:
        json.dump(fixture, file)
    print('PASS each identity has one credential and a second is refused')


def dump(path):
    """The database backup alone must not disclose a usable credential."""
    import gzip
    text = gzip.open(path, 'rt', errors='replace').read()
    for name, authorization in json.loads(FIXTURE.read_text()).items():
        assert authorization.split(':')[1] not in text, f'{name}: the database backup holds the plain secret'
    print('PASS the database backup holds no plain secret')


def restored(site, key):
    """With the original encryption key every identity still works; with another it is refused. Neither check writes."""
    before = stored_state(site)
    for name, authorization in json.loads(FIXTURE.read_text()).items():
        facts = call(site, 'inspect', name, authorization)
        if key == 'original':
            assert facts['ok'] and facts['credential']['matches'] is True, (name, facts)
            assert all(p['result'] for p in facts['probes']['allowed']), (name, facts['probes'])
            assert not any(p['result'] for p in facts['probes']['denied']), (name, facts['probes'])
            other = call(site, 'inspect', name, f'token {secrets.token_hex(8)}:{secrets.token_hex(16)}')
            assert other['credential']['matches'] is False, (name, other)
        else:
            assert not facts['ok'] or facts['credential']['matches'] is not True, (name, facts)
    assert stored_state(site) == before, 'a read-only check changed the restored site'
    print(f'PASS restored identities checked with the {key} encryption key; nothing was written')


if __name__ == '__main__':
    {'issue': issue, 'dump': dump, 'restored': restored}[sys.argv[1]](*sys.argv[2:])
