#!/usr/bin/env python3
"""Keep RootedOps ERPNext app code identical in git, the persistent image, the apps volume and every service.

The persistent image, built from a reviewed commit, is the only source of app code. The
shared erpnext_apps volume masks the image at runtime, so it is mirrored from the image;
nothing is copied from a checkout into a volume or a running container (#361).

  report  read-only comparison and evidence; exit 1 on any difference
  sync    mirror the RootedOps apps from one image into the apps volume
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
APPS = ('rootedops_commerce', 'rootedops_payroll')
# Platform apps are not rebuilt by a release, but the volume must not run other versions than the image holds.
PLATFORM = ('frappe', 'erpnext', 'hrms', 'employee_self_service')
SERVICES = ('erpnext-backend', 'erpnext-queue-short', 'erpnext-queue-long', 'erpnext-scheduler',
            'erpnext-websocket', 'erpnext-frontend')
BENCH_APPS = '/home/frappe/frappe-bench/apps'

# Runs inside a container. Caches and built assets are generated, not application source.
HASH = r'''
import hashlib, json, os, sys
base, out = sys.argv[1], {}
for app in sys.argv[2:]:
    for folder, dirs, files in os.walk(os.path.join(base, app)):
        dirs[:] = [d for d in dirs if d not in ('__pycache__', 'node_modules', '.git') and not d.endswith('.egg-info')
                   and not (d == 'dist' and os.path.basename(folder) == 'public')]
        for name in files:
            if not name.endswith('.pyc'):
                path = os.path.join(folder, name)
                out[os.path.relpath(path, base)] = hashlib.sha256(open(path, 'rb').read()).hexdigest()
print(json.dumps(out, sort_keys=True))
'''

# Runs inside a container: the version declaration of each platform app.
VERSIONS = r'''
import json, os, re, sys
out = {}
for app in sys.argv[2:]:
    text = open(os.path.join(sys.argv[1], app, app, '__init__.py')).read()
    found = re.search(r'^__version__\s*=\s*["\']([^"\']+)', text, re.M)
    out[app] = found.group(1) if found else 'unknown'
print(json.dumps(out, sort_keys=True))
'''

# Runs inside the image with the apps volume at /out-apps. Each app is staged completely,
# then swapped, so an interrupted run leaves either the old or the new app and can repeat.
MIRROR = r'''
set -euo pipefail
for app in "$@"; do
  test -d "/home/frappe/frappe-bench/apps/$app"
  rm -rf "/out-apps/.$app.new" "/out-apps/.$app.old"
  cp -a "/home/frappe/frappe-bench/apps/$app" "/out-apps/.$app.new"
  if [ -e "/out-apps/$app" ]; then mv "/out-apps/$app" "/out-apps/.$app.old"; fi
  mv "/out-apps/.$app.new" "/out-apps/$app"
  rm -rf "/out-apps/.$app.old"
done
'''


class Refused(Exception):
    pass


def docker_command():
    return ['docker'] if os.environ.get('ERPNEXT_DOCKER_DIRECT') == '1' else ['sudo', 'docker']


class Host:
    def __init__(self, root=ROOT, run=subprocess.run):
        self.root, self.runner = root, run

    def call(self, command, check=True, text=True):
        result = self.runner([str(c) for c in command], capture_output=True, text=text)
        if check and result.returncode:
            error = result.stderr if text else result.stderr.decode(errors='replace')
            raise Refused(f'{" ".join(map(str, command[:4]))} failed: {error.strip()[-600:]}')
        return result

    def docker(self, *args, check=True):
        return self.call([*docker_command(), *args], check=check)

    def revision(self, name):
        return self.call(['git', '-C', self.root, 'rev-parse', '--verify', f'{name}^{{commit}}']).stdout.strip()

    def source_hashes(self, revision, apps):
        """Committed bytes at one revision, never the working tree."""
        paths = [f'erpnext/apps/{app}' for app in apps]
        listing = self.call(['git', '-C', self.root, 'ls-tree', '-r', '-z', revision, '--', *paths]).stdout
        result = {}
        for item in filter(None, listing.split('\0')):
            meta, path = item.split('\t', 1)
            blob = self.call(['git', '-C', self.root, 'cat-file', 'blob', meta.split()[2]], text=False).stdout
            result[path.removeprefix('erpnext/apps/')] = hashlib.sha256(blob).hexdigest()
        if not result:
            raise Refused(f'No RootedOps application source at {revision}')
        return result

    def image_hashes(self, image, apps):
        out = self.docker('run', '--rm', '--pull', 'never', '--network', 'none', '--entrypoint', 'python3',
                          image, '-c', HASH, BENCH_APPS, *apps).stdout
        return json.loads(out)

    def service_hashes(self, container, apps):
        return json.loads(self.docker('exec', container, 'python3', '-c', HASH, BENCH_APPS, *apps).stdout)

    def image_versions(self, image):
        return json.loads(self.docker('run', '--rm', '--pull', 'never', '--network', 'none', '--entrypoint', 'python3',
                                      image, '-c', VERSIONS, BENCH_APPS, *PLATFORM).stdout)

    def service_versions(self, container):
        return json.loads(self.docker('exec', container, 'python3', '-c', VERSIONS, BENCH_APPS, *PLATFORM).stdout)

    def inspect(self, container):
        result = self.docker('inspect', container, check=False)
        if result.returncode:
            return None
        return json.loads(result.stdout)[0]

    def image(self, reference):
        found = json.loads(self.docker('image', 'inspect', reference).stdout)[0]
        labels = (found.get('Config') or {}).get('Labels') or {}
        return {'reference': reference, 'id': found['Id'], 'repo_digests': found.get('RepoDigests') or [],
                'source_revision': labels.get('org.opencontainers.image.revision'),
                'base_image': labels.get('org.rootedops.base_image')}


def compare(expected, actual):
    return {'changed': sorted(p for p in expected.keys() & actual.keys() if expected[p] != actual[p]),
            'missing': sorted(expected.keys() - actual.keys()),
            'extra': sorted(actual.keys() - expected.keys())}


def differs(difference):
    return any(difference.values())


def report(host, image, revision='HEAD', apps=APPS, services=SERVICES, image_only=False):
    """Every location compared with the committed source; problems is empty only at full parity."""
    revision = host.revision(revision)
    source = host.source_hashes(revision, apps)
    persistent = host.image(image)
    problems, locations = [], {}

    def add(name, hashes):
        locations[name] = {'difference': compare(source, hashes), 'hashes': hashes}
        if differs(locations[name]['difference']):
            count = sum(map(len, locations[name]['difference'].values()))
            problems.append(f'{name}: {count} files differ from {revision[:12]}')

    add('persistent-image', host.image_hashes(persistent['id'], apps))
    running = {}
    for service in () if image_only else services:
        found = host.inspect(service)
        if not found or not found['State']['Running']:
            problems.append(f'{service}: not running')
            continue
        running[service] = found['Image']
        if found['Image'] != persistent['id']:
            problems.append(f'{service}: runs image {found["Image"][:19]}, not the persistent image')
        add(service, host.service_hashes(service, apps))
    platform = {}
    if SERVICES[0] in running:
        platform = {'persistent-image': host.image_versions(persistent['id']),
                    'volume': host.service_versions(SERVICES[0])}
        for app, version in platform['persistent-image'].items():
            if platform['volume'].get(app) != version:
                problems.append(f'platform {app}: volume runs {platform["volume"].get(app)}, image holds {version}')
    return {'platform': platform, 'source_revision': revision, 'apps': list(apps), 'persistent_image': persistent,
            'service_images': running, 'source': source, 'locations': locations, 'problems': problems}


def sync(host, image, apps, volume=None, backend=SERVICES[0]):
    """Mirror apps from the image into the volume the backend mounts."""
    if volume is None:
        found = host.inspect(backend)
        mounts = [m['Name'] for m in (found or {}).get('Mounts', []) if m.get('Destination') == BENCH_APPS]
        if len(mounts) != 1:
            raise Refused(f'Cannot identify the apps volume of {backend}; pass --volume')
        volume = mounts[0]
    host.docker('volume', 'inspect', volume)
    host.docker('run', '--rm', '--pull', 'never', '--network', 'none', '--user', '0:0',
                '--mount', f'type=volume,src={volume},dst=/out-apps', '--entrypoint', 'bash',
                host.image(image)['id'], '-c', MIRROR, '_', *apps)
    return volume


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest='command', required=True)
    for name in ('report', 'sync'):
        command = commands.add_parser(name)
        command.add_argument('--image', required=True, help='persistent image tag or ID')
        command.add_argument('--app', action='append', choices=APPS, help='default: both')
        if name == 'report':
            command.add_argument('--revision', default='HEAD')
            command.add_argument('--image-only', action='store_true', help='compare only the image')
            command.add_argument('--evidence', type=Path, help='write the full hash manifests as JSON')
        else:
            command.add_argument('--volume')
    args = parser.parse_args(argv)
    apps = tuple(args.app or APPS)
    host = Host()
    try:
        if args.command == 'sync':
            print(f'ERPNEXT_APPS_SYNCED: volume={sync(host, args.image, apps, args.volume)} '
                  f'image={host.image(args.image)["id"]} apps={",".join(apps)}')
            return 0
        result = report(host, args.image, args.revision, apps, image_only=args.image_only)
        if args.evidence:
            args.evidence.write_text(json.dumps(result, indent=2, sort_keys=True) + '\n')
        persistent = result['persistent_image']
        print(f'SOURCE: {result["source_revision"]} ({len(result["source"])} files)')
        print(f'IMAGE: {persistent["id"]} built_from={persistent["source_revision"]} '
              f'digests={",".join(persistent["repo_digests"]) or "none (local build)"}')
        for app, version in result['platform'].get('persistent-image', {}).items():
            print(f'PLATFORM: {app} image={version} volume={result["platform"]["volume"].get(app)}')
        for name, location in result['locations'].items():
            for kind, paths in location['difference'].items():
                for path in paths:
                    print(f'DIFF: {name} {kind} {path}')
        for problem in result['problems']:
            print(f'PROBLEM: {problem}')
        print('ERPNEXT_PARITY_OK' if not result['problems'] else 'ERPNEXT_PARITY_FAILED')
        return 1 if result['problems'] else 0
    except (Refused, OSError, ValueError) as exc:
        print(f'ERPNEXT_PARITY_REFUSED: {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
