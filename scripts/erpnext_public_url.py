#!/usr/bin/env python3
"""Keep ERPNext's public URL right, and prove PDF rendering can use it (#357, #361).

With developer mode on, Frappe appends the internal webserver port (8000) to a host_name that names
no port. host_name therefore always carries the published port, taken from ERPNEXT_PUBLIC_URL.

  origin  print the normalized origin of ERPNEXT_PUBLIC_URL
  check   read-only: the URL Frappe generates must be that origin
  apply   set host_name to it, then check
  pdf     render a PDF with a public asset in the backend and both workers, within a time limit
"""
import argparse
from pathlib import Path
import re
import secrets
import subprocess
import sys
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from erpnext_image_parity import docker_command  # noqa: E402

RENDERERS = ('erpnext-backend', 'erpnext-queue-short', 'erpnext-queue-long')
LIMIT = 60
# wkhtmltopdf and Frappe can both return success with a PDF that lacks an image they could not fetch,
# whatever the load-error options say. The proof is the public image itself, at its own size, inside
# the PDF. Nothing is written to the site; a salary slip is rendered only when named.
RENDER = r'''
import glob, re, struct, sys, time
import frappe
from frappe.utils.pdf import get_pdf
site, expected, slip, nonce = sys.argv[1:5]
frappe.init(site=site)
frappe.connect()
url = frappe.utils.get_url()
assert url == expected, f'Frappe generates {url}, expected {expected}'
def size(path):
    with open(path, 'rb') as handle:
        head = handle.read(24)
    return struct.unpack('>II', head[16:24]) if head.startswith(b'\x89PNG') else (0, 0)
# A size no broken-image placeholder has, and small enough not to be resampled.
images = [(w * h, path, (w, h)) for path in glob.glob('assets/frappe/images/*.png') for w, h in [size(path)]
          if 64 <= w <= 600 and 64 <= h <= 600]
assert images, 'No suitable public image to render'
_, path, wanted = max(images)
started = time.monotonic()
pdf = get_pdf(f'<html><body><p>PDF acceptance</p><img src="{url}/{path}"></body></html>')
assert pdf[:4] == b'%PDF', 'No PDF was produced'
found = {(int(w), int(h)) for w, h in re.findall(rb'/Subtype\s*/Image\s*/Width\s+(\d+)\s*/Height\s+(\d+)', pdf)}
assert wanted in found, f'{url}/{path} did not load into the PDF (wanted {wanted}, found {sorted(found)})'
if slip:
    pdf = frappe.attach_print('Salary Slip', slip)['fcontent']
    assert pdf[:4] == b'%PDF', 'No salary slip PDF was produced'
print(f'PDF_OK {nonce} bytes={len(pdf)} seconds={time.monotonic() - started:.2f} url={url}')
frappe.destroy()
'''
# The value itself, marked: `bench execute` output differs between versions.
EFFECTIVE = r'''
import sys
import frappe
frappe.init(site=sys.argv[1])
frappe.connect()
print('EFFECTIVE_URL', sys.argv[2], frappe.utils.get_url())
frappe.destroy()
'''
# For a restored site whose services are not running: edit the file directly.
SET_IN_FILE = r'''
import json, pathlib, sys
path = pathlib.Path('/home/frappe/frappe-bench/sites') / sys.argv[1] / 'site_config.json'
if path.is_file():
    config = json.loads(path.read_text())
    config['host_name'] = sys.argv[2]
    path.write_text(json.dumps(config, indent=1, sort_keys=True))
    print('host_name set to', sys.argv[2])
else:
    print('WARNING: no restored site', sys.argv[1], '- host_name not normalized')
'''


class Refused(Exception):
    pass


def origin(value):
    """scheme://host:port, the port always explicit."""
    parts = urlsplit((value or '').strip().strip('"\''))
    try:
        port = parts.port or {'http': 80, 'https': 443}.get(parts.scheme)
    except ValueError:
        port = None
    host = parts.hostname or ''
    if (parts.scheme not in ('http', 'https') or not port or not re.fullmatch(r'[a-z0-9.-]+|[0-9a-f:]+', host)
            or parts.username or parts.password or parts.path not in ('', '/') or parts.query or parts.fragment):
        raise Refused('ERPNEXT_PUBLIC_URL must be an http(s) origin such as https://erp.example.org, without a path')
    return f'{parts.scheme}://{f"[{host}]" if ":" in host else host}:{port}'


def settings(path=ROOT / '.env'):
    env = dict(re.findall(r'^([A-Z_]+)=["\']?([^"\'\s#]*)', path.read_text(), re.M)) if path.is_file() else {}
    return env.get('ERPNEXT_SITE_NAME') or 'erp.danks.store', env.get('ERPNEXT_PUBLIC_URL')


class Site:
    def __init__(self, site, run=subprocess.run):
        self.site, self.runner = site, run

    def inside(self, container, *args, limit=LIMIT):
        """Bounded inside the container, which ends the process, and outside, which ends the wait."""
        command = [*docker_command(), 'exec', '-w', '/home/frappe/frappe-bench', container,
                   'timeout', '--kill-after=5', str(limit), *args]
        try:
            result = self.runner(command, capture_output=True, text=True, timeout=limit + 30)
        except subprocess.TimeoutExpired:
            raise Refused(f'{container}: no result within {limit} seconds') from None
        if result.returncode:
            reason = 'timed out' if result.returncode in (124, 137) else f'exit {result.returncode}'
            raise Refused(f'{container}: {reason}\n{(result.stdout + result.stderr).strip()[-900:]}')
        return result.stdout

    def script(self, container, code, *args):
        """Run code in the site environment; its result line must carry this run's nonce."""
        nonce = secrets.token_hex(8)
        out = self.inside(container, 'bash', '-c', 'cd sites && exec ../env/bin/python -c "$0" "$@"', code,
                          self.site, *args, nonce)
        return nonce, out.splitlines()

    def effective(self):
        nonce, lines = self.script(RENDERERS[0], EFFECTIVE)
        marker = f'EFFECTIVE_URL {nonce} '
        found = [line[len(marker):].strip() for line in lines if line.startswith(marker)]
        if not found:
            raise Refused('Frappe returned no URL')
        return found[-1]

    def check(self, desired):
        found = self.effective()
        if found != desired:
            raise Refused(f'Frappe generates {found}, expected {desired}; run scripts/erpnext_public_url.py apply')

    def apply(self, desired):
        before = self.effective()
        if before != desired:
            self.inside(RENDERERS[0], 'bench', '--site', self.site, 'set-config', 'host_name', desired)
            print(f'ERPNEXT_PUBLIC_URL_CHANGED: {before} -> {desired}')
        self.check(desired)

    def pdf(self, desired, slip=''):
        for container in RENDERERS:
            nonce, lines = self.script(container, RENDER, desired, slip)
            line = next((x for x in lines if x.startswith(f'PDF_OK {nonce} ')), None)
            if not line:
                raise Refused(f'{container}: the PDF check ended without a result')
            print(f'{container}: {line.replace(nonce + " ", "")}')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('command', choices=('origin', 'check', 'apply', 'pdf'))
    parser.add_argument('--site', help='default: ERPNEXT_SITE_NAME')
    parser.add_argument('--env-file', type=Path, default=ROOT / '.env')
    parser.add_argument('--salary-slip', default='', help='pdf: also render this slip; nothing is sent or changed')
    args = parser.parse_args(argv)
    try:
        site, url = settings(args.env_file)
        desired = origin(url)
        if args.command == 'origin':
            print(desired)
            return 0
        host = Site(args.site or site)
        if args.command == 'pdf':
            host.pdf(desired, args.salary_slip)
        else:
            getattr(host, args.command)(desired)
        print(f'ERPNEXT_PUBLIC_URL_OK: {args.command} {desired}')
        return 0
    except (Refused, OSError, ValueError) as error:
        print(f'ERPNEXT_PUBLIC_URL_FAILED: {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
