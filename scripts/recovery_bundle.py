#!/usr/bin/env python3
"""Versioned, private nightly-backup inventory and exact-image recovery.

Container inspection is captured in memory only. Never serialize Config.Env,
labels, credentials or raw inspect output into reports.
"""
import argparse
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request


IMAGE_ARCHIVE = 'images/runtime-images.tar.gz'
MANIFEST = 'meta/recovery-bundle.json'
CORE = ('signaturegate-postgres', 'mushroomprocess-bridge-postgres',
        'nocodb-meta-postgres', 'listmonk-postgres', 'documenso-postgres',
        'erpnext-db', 'erpnext-redis-cache', 'erpnext-redis-queue', 'nocodb',
        'listmonk', 'n8n', 'appsmith', 'documenso', 'erpnext-backend',
        'erpnext-websocket', 'erpnext-queue-short', 'erpnext-queue-long',
        'erpnext-scheduler', 'erpnext-frontend')
GROUPS = {
    'core': [('core', s, s) for s in CORE],
    'rootedpsyche': [('rootedpsyche', s, None) for s in
                     ('rootedpsyche-wordpress-db', 'rootedpsyche-wordpress')],
    'dank': [('dank', s, None) for s in ('dank-wordpress-db', 'dank-wordpress')],
    'librechat': [('core', s, s) for s in ('librechat-mongodb', 'librechat')],
    'librechat-kids': [('core', s, s) for s in ('librechat-kids-mongodb', 'librechat-kids')],
    'mailflow': [('core', s, s) for s in ('mailflow-postgres', 'mailflow-backend', 'mailflow-frontend')],
    'authentik': [('core', s, s) for s in ('authentik-postgres', 'authentik-server', 'authentik-worker')],
    'omnigent': [('core', s, s) for s in ('omnigent-postgres', 'omnigent')],
    'scheduling': [('tymeslot', 'tymeslot', 'rootedops-tymeslot'),
                   ('rallly', 'web', 'rallly-selfhosted-web-1'),
                   ('rallly', 'db', 'rallly-selfhosted-db-1'),
                   ('rallly', 'garage', 'rallly-selfhosted-garage-1')],
}
# Stable archive names shared with the full restorer. SQL databases have logical
# dumps; their raw live data volumes are deliberately excluded.
VOLUME_SPECS = [
    ('core', 'nocodb', '/usr/app/data', 'nocodb_data.tgz'),
    ('core', 'n8n', '/home/node/.n8n', 'n8n_data.tgz'),
    ('core', 'appsmith', '/appsmith-stacks', 'appsmith_stacks.tgz'),
    ('core', 'authentik-server', '/data', 'authentik_data.tgz'),
    ('core', 'omnigent', '/data', 'omnigent_data.tgz'),
    ('core', 'authentik-worker', '/certs', 'authentik_certs.tgz'),
    *[('core', 'erpnext-backend', '/home/frappe/frappe-bench/' + k,
       'erpnext_' + k + '.tgz') for k in ('sites', 'apps', 'logs')],
    ('core', 'erpnext-redis-cache', '/data', 'erpnext_redis_cache_data.tgz'),
    ('core', 'erpnext-redis-queue', '/data', 'erpnext_redis_queue_data.tgz'),
    ('rootedpsyche', 'rootedpsyche-wordpress', '/var/www/html', 'rootedpsyche-wordpress-html.tgz'),
    ('dank', 'dank-wordpress', '/var/www/html', 'dank-wordpress-html.tgz'),
    ('tymeslot', 'tymeslot', '/app/data', 'rootedops-scheduling_tymeslot_data.tgz'),
    ('tymeslot', 'tymeslot', '/var/lib/postgresql/data', 'rootedops-scheduling_tymeslot_pg.tgz'),
    ('rallly', 'db', None, 'rallly-selfhosted_db-data.tgz'),
    ('rallly', 'garage', '/var/lib/garage/meta', 'rallly-selfhosted_garage-meta.tgz'),
    ('rallly', 'garage', '/var/lib/garage/data', 'rallly-selfhosted_garage-data.tgz'),
]
for suffix in ('', '-kids'):
    name = 'librechat' + suffix
    VOLUME_SPECS.extend([
        ('core', name + '-mongodb', '/data/db', name + '-mongodb.tgz'),
        ('core', name + '-mongodb', '/data/configdb', name + '-mongodb-config.tgz'),
        *[('core', name, dest, name + '-' + kind + '.tgz') for dest, kind in
          (('/app/data', 'data'), ('/app/uploads', 'uploads'), ('/app/api/logs', 'logs'))],
    ])
PG = [('signaturegate-postgres', 'SIG'), ('mushroomprocess-bridge-postgres', 'MP_BRIDGE'),
      ('listmonk-postgres', 'LISTMONK'), ('nocodb-meta-postgres', 'NC'), ('documenso-postgres', 'DOCUMENSO')]
LIVE_DATABASES = {s for s, _ in PG} | {'mailflow-postgres', 'authentik-postgres', 'omnigent-postgres', 'erpnext-db', 'rootedpsyche-wordpress-db', 'dank-wordpress-db'}
DISPOSABLE_MOUNTS = {('documenso', '/home/nodejs/.cache/ms-playwright')}
HEX_ID = re.compile(r'sha256:[0-9a-f]{64}')
REGISTRY_REF = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9._:/-]*@sha256:[0-9a-f]{64}')
ERP_ASSETS_TARGET = '/home/frappe/frappe-bench/sites/assets'
ERP_ASSET_SERVICES = {s for s in CORE if s.startswith('erpnext-')} - {
    'erpnext-db', 'erpnext-redis-cache', 'erpnext-redis-queue'}
RALLLY_NULL_CA = {'project': 'rallly', 'service': 'web', 'source': '/dev/null',
                  'destination': '/etc/ssl/certs/rallly-custom-ca.pem', 'read_only': True}


def validate_non_data_mounts(manifest):
    records = manifest.get('non_data_mounts', [])
    # A device is never an archive payload. Permit only the exact placeholder
    # declared by pinned upstream Rallly, without generalizing other /dev mounts.
    if records not in ([], [RALLLY_NULL_CA]):
        raise ValueError('Unsupported non-data mount inventory')
    if records and any((r['project'], r['service'], r['destination']) ==
                       ('rallly', 'web', RALLLY_NULL_CA['destination']) for r in manifest['binds']):
        raise ValueError('Rallly CA mount cannot be both data and a null placeholder')
    return records


def asset_volume_records(manifest):
    """Validate optional image-declared nested assets and their sharing topology."""
    records = [r for r in manifest['volumes'] if r.get('kind') == 'erp-assets']
    consumers, names = set(), set()
    for index, record in enumerate(records):
        if (record['archive'] != 'volumes/erpnext_assets_%02d.tgz' % index or
                record['project'] != 'core' or record['destination'] != ERP_ASSETS_TARGET or
                not record.get('volume') or record['volume'] in names):
            raise ValueError('Invalid/duplicate ERP assets volume identity')
        names.add(record['volume'])
        users = record.get('consumers', [])
        if not users or users[0] != record['service']:
            raise ValueError('ERP assets volume requires its original consumers')
        readonly = record.get('read_only_consumers', [])
        if len(readonly) != len(set(readonly)) or not set(readonly) <= set(users):
            raise ValueError('Invalid ERP assets mount access inventory')
        for service in users:
            if service not in ERP_ASSET_SERVICES or service in consumers:
                raise ValueError('Invalid/duplicate ERP assets consumer')
            consumers.add(service)
    return records


def configure_asset_volumes(config, manifest):
    """Preserve shared vs distinct source assets; never reuse source volume names."""
    for index, record in enumerate(asset_volume_records(manifest)):
        name = 'recovered_erp_assets_%02d' % index
        config.setdefault('volumes', {})[name] = None
        for service in record['consumers']:
            spec = config['services'][service]
            mounts = [m for m in spec.get('volumes', []) if
                      (m.split(':')[1] if isinstance(m, str) else m['target']) != ERP_ASSETS_TARGET]
            mounts.append(name + ':' + ERP_ASSETS_TARGET + (':ro' if service in record.get('read_only_consumers', []) else ''))
            spec['volumes'] = mounts


def private_json(path, value):
    temporary = path.with_suffix('.new')
    with temporary.open('x') as stream:
        os.chmod(temporary, 0o600)
        json.dump(value, stream, indent=2)
        stream.write('\n')
    temporary.replace(path)


def checked_output(command):
    # Exceptions must not echo raw inspect responses or commands containing paths.
    try:
        return subprocess.check_output(command, text=True, stderr=subprocess.PIPE)
    except subprocess.CalledProcessError:
        raise RuntimeError('Docker recovery inventory command failed; inspect private diagnostics') from None


class RegistryNotPublished(RuntimeError):
    """The registry explicitly reports no anonymously accessible image here."""


def retry_registry(operation, reference):
    """Retry transient probes, never turn outages into image archives."""
    for attempt in range(3):
        try:
            return operation()
        except RegistryNotPublished:
            raise
        except RuntimeError as error:
            reason = str(error)
            if attempt == 2:
                raise RuntimeError('Registry verification failed for ' + reference +
                                   ' after 3 attempts: ' + reason) from None
            time.sleep((1, 3)[attempt])


def dockerhub_repository(reference):
    if not REGISTRY_REF.fullmatch(reference):
        return None
    repository = reference.rsplit('@', 1)[0]
    parts = repository.split('/')
    if len(parts) > 1 and ('.' in parts[0] or ':' in parts[0] or parts[0] == 'localhost'):
        if parts[0] not in ('docker.io', 'index.docker.io', 'registry-1.docker.io'):
            return None
        parts = parts[1:]
    if len(parts) == 1:
        parts.insert(0, 'library')
    if not all(re.fullmatch(r'[a-z0-9][a-z0-9._-]*', p) and p not in ('.', '..') for p in parts):
        return None
    return '/'.join(parts)


class NoRegistryRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        raise RuntimeError('Unexpected registry redirect')


def dockerhub_head(reference):
    """Check one exact manifest digest without fetching a multiarch manifest tree.

    This fast path is used only when the deployed image ID equals the requested
    manifest/index digest. Older config-ID stores still use full manifest matching.
    Anonymous pull tokens exist only in memory and are never logged or persisted.
    """
    repository = dockerhub_repository(reference)
    if repository is None:
        raise ValueError('Docker Hub HEAD requires a Docker Hub digest reference')
    digest = reference.rsplit('@', 1)[1]
    media_types = ('application/vnd.oci.image.index.v1+json',
                   'application/vnd.oci.image.manifest.v1+json',
                   'application/vnd.docker.distribution.manifest.list.v2+json',
                   'application/vnd.docker.distribution.manifest.v2+json')
    def probe():
        opener = urllib.request.build_opener(NoRegistryRedirect())
        phase = 'token'
        try:
            query = urllib.parse.urlencode({'service': 'registry.docker.io',
                                           'scope': 'repository:' + repository + ':pull'})
            request = urllib.request.Request('https://auth.docker.io/token?' + query,
                                             headers={'Accept': 'application/json'})
            with opener.open(request, timeout=15) as response:
                body = response.read(1024 * 1024 + 1)
            if len(body) > 1024 * 1024:
                raise RuntimeError('Registry token response too large')
            payload = json.loads(body)
            if not isinstance(payload, dict):
                raise RuntimeError('Invalid registry token response')
            token = payload.get('token') or payload.get('access_token')
            if not isinstance(token, str) or not token:
                raise RuntimeError('Registry returned no anonymous token')
            phase = 'manifest'
            request = urllib.request.Request('https://registry-1.docker.io/v2/' + repository + '/manifests/' + digest,
                                             method='HEAD', headers={'Accept': ', '.join(media_types),
                                                                     'Authorization': 'Bearer ' + token})
            with opener.open(request, timeout=15) as response:
                if response.headers.get('Docker-Content-Digest') != digest:
                    raise RuntimeError('Registry returned a different manifest digest')
                media_type = response.headers.get('Content-Type', '').split(';', 1)[0].strip()
                if media_type not in media_types:
                    raise RuntimeError('Registry returned an unsupported manifest media type')
            return {'schemaVersion': 2, 'mediaType': media_type, 'verification': 'anonymous-registry-head'}
        except urllib.error.HTTPError as error:
            status = error.code
            error.close()
            if phase == 'manifest' and status in (401, 404):
                raise RegistryNotPublished('Registry HTTP ' + str(status) + ': no anonymously accessible published image') from None
            if status == 429:
                raise RuntimeError('Registry rate-limited (HTTP 429)') from None
            raise RuntimeError('Registry HTTP ' + str(status)) from None
        except (urllib.error.URLError, TimeoutError):
            raise RuntimeError('Registry network connection or timeout error') from None
        except (ValueError, KeyError, TypeError):
            raise RuntimeError('Invalid registry response') from None
    return retry_registry(probe, reference)


def registry_json(docker, config, reference, verbose=False):
    args = docker + ['--config', config, 'manifest', 'inspect']
    if verbose:
        args.append('--verbose')
    def probe():
        try:
            result = subprocess.run(args + [reference], capture_output=True, text=True, timeout=30, check=True)
            return json.loads(result.stdout)
        except subprocess.CalledProcessError as error:
            message = (error.stderr or '').lower()
            if any(text in message for text in ('toomanyrequests', 'too many requests', 'rate limit', '429')):
                raise RuntimeError('Registry rate-limited (HTTP 429)') from None
            if any(text in message for text in ('no such manifest', 'manifest unknown', 'name unknown',
                                               'pull access denied', 'unauthorized', 'denied:')):
                raise RegistryNotPublished('No anonymously accessible published image at this reference') from None
            raise RuntimeError('Docker registry command failed (exit ' + str(error.returncode) + ')') from None
        except subprocess.TimeoutExpired:
            raise RuntimeError('Docker registry request timed out') from None
        except (subprocess.SubprocessError, ValueError):
            raise RuntimeError('Invalid Docker registry response') from None
    return retry_registry(probe, reference)


def source_manifest(docker, config, reference, local_ids):
    if reference.rsplit('@', 1)[-1] in local_ids and dockerhub_repository(reference) is not None:
        return dockerhub_head(reference)
    return registry_json(docker, config, reference)


def registry_matches(reference, image, inspect_manifest, depth=0):
    """Prove a registry digest contains this local image on its recorded platform.

    Older Docker stores identify images by config digest; containerd stores can
    identify them by manifest/index digest. Follow only the matching platform.
    """
    if depth > 2 or not REGISTRY_REF.fullmatch(reference):
        return False
    manifest = inspect_manifest(reference)
    if not isinstance(manifest, dict) or manifest.get('schemaVersion') != 2:
        return False
    if reference.rsplit('@', 1)[1] == image['Id']:
        return True
    if manifest.get('config', {}).get('digest') == image['Id']:
        return True
    for child in manifest.get('manifests', []):
        platform = child.get('platform', {})
        if platform.get('os') != image['Os'] or platform.get('architecture') != image['Architecture']:
            continue
        if image.get('Variant') and platform.get('variant') != image['Variant']:
            continue
        digest = child.get('digest', '')
        if not HEX_ID.fullmatch(digest):
            continue
        child_ref = reference.rsplit('@', 1)[0] + '@' + digest
        if registry_matches(child_ref, image, inspect_manifest, depth + 1):
            return True
    return False


def select_images(inventory, images, inspect_manifest, resolve_tag=None):
    selected = []
    expected = {r['image_id'] for r in inventory['services']}
    local = {r['Id']: r for r in images}
    if not expected <= set(local):
        raise ValueError('Missing source image inspection')
    for image_id in sorted(expected):
        image = local[image_id]
        entry = {'image_id': image_id, 'size_bytes': image['Size'],
                 'platform': '/'.join(v for v in (image['Os'], image['Architecture'], image.get('Variant')) if v),
                 'source_tags': sorted(set(image.get('RepoTags') or [])),
                 'services': sorted(r['project'] + '/' + r['service'] for r in inventory['services'] if r['image_id'] == image_id)}
        digests = image.get('RepoDigests') or []
        verified, uncertain = None, []
        for reference in sorted(set(digests)):
            try:
                if registry_matches(reference, image, inspect_manifest):
                    verified = reference
                    break
                uncertain.append(reference + ': manifest content/platform does not match source image')
            except RegistryNotPublished:
                # Docker 29 can assign RepoDigests to builds never pushed.
                # Actual registry rejection, rather than local metadata alone,
                # establishes that those bytes need to be archived.
                continue
            except (RuntimeError, ValueError, subprocess.SubprocessError) as error:
                uncertain.append(str(error) if isinstance(error, RuntimeError) else 'Invalid registry manifest response')
        if digests and not verified and uncertain:
            raise ValueError('Cannot anonymously verify a matching registry digest for ' + ', '.join(entry['services']) +
                             ': ' + '; '.join(uncertain) + '; no automatic image-archive fallback')
        if not verified and resolve_tag:
            # A docker-loaded public image can lose RepoDigests while retaining
            # versioned RepoTags. Resolve those anonymously, then prove that the
            # resulting immutable content still matches the deployed image.
            for tag in sorted(set(image.get('RepoTags') or [])):
                if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9._:/-]*', tag) or tag.startswith('sha256:'):
                    continue
                repository = tag.rsplit(':', 1)[0] if ':' in tag.rsplit('/', 1)[-1] else tag
                direct = repository + '@' + image_id
                try:
                    if registry_matches(direct, image, inspect_manifest):
                        # containerd-backed stores can preserve an index digest
                        # as Id after load even if RepoDigests were lost.
                        verified = direct
                        break
                except (RuntimeError, ValueError, subprocess.SubprocessError):
                    pass  # Classic config IDs aren't registry manifest digests.
                candidates = resolve_tag(tag)
                for reference in candidates:
                    if registry_matches(reference, image, inspect_manifest):
                        verified = reference
                        break
                if verified:
                    break
        if verified:
            entry.update(recovery='registry', reference=verified,
                         reason='Published digest verified anonymously against source identity and platform')
        else:
            entry.update(recovery='archive', reason='Local/custom image has no verified published source digest')
        selected.append(entry)
    inventory['images'] = selected
    archived = [r for r in selected if r['recovery'] == 'archive']
    inventory['image_archive'] = IMAGE_ARCHIVE if archived else None
    inventory['required_payloads'] = sorted((set(inventory['required_payloads']) - {IMAGE_ARCHIVE}) | ({IMAGE_ARCHIVE} if archived else set()))
    inventory['image_summary'] = {
        'registry_images': len(selected) - len(archived), 'archived_images': len(archived),
        'archived_uncompressed_bytes': sum(r['size_bytes'] for r in archived),
        'registry_uncompressed_bytes_omitted': sum(r['size_bytes'] for r in selected if r['recovery'] == 'registry'),
    }
    return inventory


TEST_PROJECTS = {'core': 'rootedops-full-test', 'rootedpsyche': 'rootedpsyche-test',
                 'dank': 'dank-store-test', 'tymeslot': 'tymeslot-test', 'rallly': 'rallly-test'}


def test_projects(deployment):
    """Accept only the existing generated, explicitly isolated recovery clone."""
    import yaml
    deployment = Path(deployment).resolve()
    if (deployment / 'TEST_ENVIRONMENT').read_text().strip() != 'rootedops-full-test':
        raise ValueError('Marked isolated test deployment required')
    receipt = json.loads((deployment / 'receipt.json').read_text())
    if receipt.get('mode') != 'isolated-full-test' or receipt.get('hostname_suffix') != '-test3':
        raise ValueError('Explicit isolated Test3 receipt required')
    for project, expected in TEST_PROJECTS.items():
        path = deployment / ('rallly/compose.yml' if project == 'rallly' else project + '.yml')
        config = yaml.safe_load(path.read_text())
        if config.get('name') != expected:
            raise ValueError('Unexpected generated test project: ' + project)
        networks = config.get('networks', {})
        if not networks or any(n.get('internal') is not True or n.get('external') for n in networks.values()):
            raise ValueError('Every test network must remain internal')
        if any(s.get('container_name') for s in config['services'].values()):
            raise ValueError('Fixed container identity forbidden for test capture')
        for service in config['services'].values():
            for port in service.get('ports', []):
                if isinstance(port, dict):
                    safe = port.get('host_ip') == '127.0.0.1'
                else:
                    safe = str(port).startswith('127.0.0.1:')
                if not safe:
                    raise ValueError('Test capture requires loopback-only publication')
    return dict(TEST_PROJECTS)


def test_runtime(containers, docker, projects):
    """Check actual attachments, including networks absent from generated YAML."""
    for container in containers:
        labels = container.get('Config', {}).get('Labels') or {}
        project = labels.get('com.docker.compose.project')
        if project not in projects.values():
            continue
        for mount in container.get('Mounts', []):
            if mount.get('Type') == 'bind' and not Path(mount['Source']).exists():
                raise ValueError('Test container has a missing bind source; reconcile restored mounts before capture')
        attachments = container.get('NetworkSettings', {}).get('Networks', {})
        if not attachments:
            raise ValueError('Test container has no isolated network attachment')
        for network in attachments:
            actual = json.loads(checked_output(docker + ['network', 'inspect', network]))[0]
            if (actual.get('Internal') is not True or
                    (actual.get('Labels') or {}).get('com.docker.compose.project') != project):
                raise ValueError('Test container has an unowned or noninternal network')
        for ports in (container.get('HostConfig', {}).get('PortBindings') or {}).values():
            if any(p.get('HostIp') != '127.0.0.1' for p in ports or []):
                raise ValueError('Actual test container has nonloopback publication')


def make_inventory(containers, volume_names, source_projects=None):
    records, groups = [], {}
    for group, specs in GROUPS.items():
        found = []
        for project, service, fixed_name in specs:
            def matches_service(c):
                labels = c.get('Config', {}).get('Labels') or {}
                if source_projects is not None:
                    return (labels.get('com.docker.compose.project') == source_projects[project] and
                            labels.get('com.docker.compose.service') == service)
                return (c['Name'].lstrip('/') == fixed_name if fixed_name else
                        labels.get('com.docker.compose.service') == service)
            matches = [c for c in containers if matches_service(c)]
            if len(matches) > 1:
                raise ValueError('Ambiguous source service: ' + service)
            if matches:
                found.append((project, service, matches[0]))
        if not found:
            # Full nightly coverage is explicit. An optional application can be
            # absent only if neither its containers nor its persistent volumes exist.
            prefixes = {'dank': ('dank_wordpress',), 'librechat': ('librechat_',),
                        'librechat-kids': ('librechat_kids_',),
                        'scheduling': ('tymeslot_', 'rallly-selfhosted_'),
                        'mailflow': ('mailflow_postgres_data',),
                         'authentik': ('authentik_pgdata', 'authentik_data', 'authentik_certs'),
                        'omnigent': ('omnigent_pgdata', 'omnigent_data')}.get(group, ())
            orphaned = any(any(p in v for p in prefixes) and not (group == 'librechat' and 'librechat_kids_' in v) for v in volume_names)
            if group in ('core', 'rootedpsyche') or orphaned:
                raise ValueError('Missing source containers for installed group: ' + group)
            groups[group] = 'not-installed'
            continue
        if len(found) != len(specs):
            raise ValueError('Partially installed source group: ' + group)
        groups[group] = 'installed'
        for project, service, container in found:
            image = container.get('Image', '')
            if not HEX_ID.fullmatch(image):
                raise ValueError('Missing immutable source image for ' + service)
            records.append({'project': project, 'service': service,
                            'container': container['Name'].lstrip('/'), 'image_id': image,
                            'container_id': container.get('Id'),
                            'running': bool(container.get('State', {}).get('Running'))})
    by_key = {(r['project'], r['service']): r for r in records}
    source_by_name = {c['Name'].lstrip('/'): c for c in containers}
    volumes, binds, non_data_mounts = [], [], []
    covered = set()
    for project, service, target, archive in VOLUME_SPECS:
        record = by_key.get((project, service))
        if not record:
            continue
        source = source_by_name[record['container']]
        matches = [m for m in source.get('Mounts', []) if
                   (m['Destination'] == target if target else m['Destination'].startswith('/var/lib/postgresql'))]
        if len(matches) != 1 or matches[0]['Type'] != 'volume' or not matches[0].get('Name'):
            raise ValueError('Missing/ambiguous persistent volume for ' + service + ': ' + str(target))
        mount = matches[0]
        volumes.append({'project': project, 'service': service, 'container': record['container'],
                        'destination': mount['Destination'], 'volume': mount['Name'],
                        'archive': 'volumes/' + archive})
        covered.add((record['container'], mount['Destination']))
    # Images can declare a separate anonymous sites/assets volume even when
    # Compose only declares the parent sites mount. The parent archive does not
    # contain that child volume. Preserve each distinct child once and its users.
    assets_by_name = {}
    for record in records:
        if record['project'] != 'core' or record['service'] not in ERP_ASSET_SERVICES:
            continue
        for mount in source_by_name[record['container']].get('Mounts', []):
            if mount['Destination'] != ERP_ASSETS_TARGET or mount['Type'] != 'volume':
                continue  # Bind mounts retain the existing runtime-bind path.
            name = mount.get('Name')
            if not name or name in {r['volume'] for r in volumes if r.get('kind') != 'erp-assets'}:
                raise ValueError('Ambiguous nested ERP assets volume identity')
            asset = assets_by_name.get(name)
            if asset is None:
                asset = {'project': 'core', 'service': record['service'], 'container': record['container'],
                         'destination': ERP_ASSETS_TARGET, 'volume': name, 'kind': 'erp-assets',
                         'archive': 'volumes/erpnext_assets_%02d.tgz' % len(assets_by_name),
                         'consumers': [], 'read_only_consumers': []}
                assets_by_name[name] = asset
                volumes.append(asset)
            asset['consumers'].append(record['service'])
            if mount.get('RW', True) is False:
                asset['read_only_consumers'].append(record['service'])
            covered.add((record['container'], ERP_ASSETS_TARGET))
    backed_volume_names = {r['volume'] for r in volumes}
    for record in records:
        service = record['service']
        for mount in source_by_name[record['container']].get('Mounts', []):
            dest = mount['Destination']
            if (record['container'], dest) in covered or (service, dest) in DISPOSABLE_MOUNTS:
                continue
            # ERP workers/frontend share the exact apps/sites/log volumes already
            # archived through the backend. One copy covers every consumer.
            if mount['Type'] == 'volume' and mount.get('Name') in backed_volume_names:
                continue
            if service in LIVE_DATABASES and mount['Type'] == 'volume':
                continue  # Logical SQL captures this database; never archive live raw clusters.
            if mount['Type'] != 'bind':
                raise ValueError('Unmapped persistent mount for ' + service + ': ' + dest)
            source = mount['Source']
            if any(c in source + dest for c in '\t\r\n,') or not source.startswith('/'):
                raise ValueError('Unsupported bind path')
            descriptor = {'project': record['project'], 'service': service, 'source': source,
                          'destination': dest, 'read_only': not mount.get('RW', False)}
            if descriptor == RALLLY_NULL_CA:
                non_data_mounts.append(descriptor)
                continue
            binds.append({'project': record['project'], 'service': service, 'source': source,
                          'destination': dest, 'read_only': not mount.get('RW', False),
                          'archive': 'bind_mounts/runtime-bind-%03d.tgz' % len(binds)})
    payloads = ['meta/.env', 'meta/docker-compose.yml', 'meta/frappe-app-versions.txt', IMAGE_ARCHIVE]
    payloads += ['db/' + s + '.sql.gz' for s, _ in PG]
    payloads += ['db/erpnext-all-databases.sql.gz', 'db/rootedpsyche-wordpress-all-databases.sql.gz']
    if groups['dank'] == 'installed':
        payloads.append('db/dank-wordpress-all-databases.sql.gz')
    if groups['mailflow'] == 'installed':
        payloads.append('db/mailflow-postgres.sql.gz')
    if groups['authentik'] == 'installed':
        payloads.append('db/authentik-postgres.sql.gz')
    if groups['omnigent'] == 'installed':
        payloads.append('db/omnigent-postgres.sql.gz')
    if groups['scheduling'] == 'installed':
        payloads += ['bind_mounts/rallly-selfhosted-env.tgz', 'meta/tymeslot.compose.yml']
    payloads += [r['archive'] for r in volumes + binds]
    return {'format_version': 2, 'groups': groups, 'services': records,
            'volumes': volumes, 'binds': binds, 'non_data_mounts': non_data_mounts,
            'required_payloads': sorted(payloads),
            'image_archive': IMAGE_ARCHIVE,
            'excluded': {'minecraft': 'legacy bind snapshot only; not started during full test recovery',
                         'documenso_playwright_cache': 'rebuildable browser cache; not application data'}}


# Encrypted OrgWorks packages remain inert during the shared stack restore.
ORGWORKS_PACKAGE = 'meta/orgworks-recovery.age'


def validate_orgworks_package(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError('OrgWorks recovery package must be a regular file')
    with path.open('rb') as stream:
        if stream.read(len(b'age-encryption.org/v1\n')) != b'age-encryption.org/v1\n':
            raise ValueError('Expected a binary age OrgWorks recovery package')


def stage_orgworks_package(backup, source):
    validate_orgworks_package(source)
    manifest_path = backup / MANIFEST
    inventory = json.loads(manifest_path.read_text())
    target = backup / ORGWORKS_PACKAGE
    with source.open('rb') as incoming, open(target, 'xb', opener=private_file) as outgoing:
        shutil.copyfileobj(incoming, outgoing)
    validate_orgworks_package(target)
    inventory['orgworks_recovery'] = ORGWORKS_PACKAGE
    inventory['required_payloads'] = sorted(set(inventory['required_payloads']) | {ORGWORKS_PACKAGE})
    private_json(manifest_path, inventory)


def private_file(path, flags):
    return os.open(path, flags, 0o600)


def capture(backup, docker, test_deployment=None, quiesce_mode='global'):
    ids = checked_output(docker + ['ps', '-aq']).split()
    containers = json.loads(checked_output(docker + ['inspect', *ids])) if ids else []
    names = checked_output(docker + ['volume', 'ls', '-q']).splitlines()
    source_projects = test_projects(test_deployment) if test_deployment else None
    if source_projects:
        test_runtime(containers, docker, source_projects)
    inventory = make_inventory(containers, names, source_projects)
    inventory['capture'] = {'quiesce_mode': quiesce_mode, 'test_only': bool(source_projects),
                            'started_epoch_ns': time.time_ns()}
    if source_projects:
        inventory['test_source'] = {'deployment': str(test_deployment.resolve()), 'projects': source_projects}
    image_ids = sorted({r['image_id'] for r in inventory['services']})
    images = json.loads(checked_output(docker + ['image', 'inspect', *image_ids]))
    # Verify public recovery without borrowing the production Docker login.
    with tempfile.TemporaryDirectory(prefix='rootedops-registry-check-') as config:
        def inspect_manifest(reference):
            return source_manifest(docker, config, reference, set(image_ids))
        def resolve_tag(tag):
            try:
                records = registry_json(docker, config, tag, verbose=True)
            except RegistryNotPublished:
                return []
            records = records if isinstance(records, list) else [records]
            repository = tag.rsplit(':', 1)[0] if ':' in tag.rsplit('/', 1)[-1] else tag
            return [repository + '@' + digest for record in records
                    if HEX_ID.fullmatch(digest := record.get('Descriptor', {}).get('digest', record.get('Digest', '')))]
        select_images(inventory, images, inspect_manifest, resolve_tag)
    private_json(backup / MANIFEST, inventory)
    for record in validate_non_data_mounts(inventory):
        print('NON-DATA ' + record['project'] + '/' + record['service'] + ' ' +
              record['source'] + ' -> ' + record['destination'] + ' (read-only CA placeholder; no archive)')
    print('Image selection: ' + json.dumps(inventory['image_summary'], sort_keys=True))
    for image in inventory['images']:
        print(image['recovery'].upper() + ' ' + ','.join(image['services']) + ' ' +
              str(image['size_bytes']) + ' bytes: ' + image.get('reference', image['reason']) +
              ' tags=' + ','.join(image['source_tags']))
    return inventory


# Snapshot groups are intentionally coarser than individual containers. Writers
# sharing the MP/ERP/Woo operational ledger remain in the same group; a whole-
# stack snapshot is not atomic across groups.
SNAPSHOT_GROUPS = ('operations', 'documents', 'communications', 'identity', 'chat', 'scheduling')


def snapshot_group(project, service):
    if project in ('tymeslot', 'rallly'):
        return 'scheduling'
    if service.startswith('librechat') or service.startswith('omnigent'):
        return 'chat'
    if service.startswith('authentik'):
        return 'identity'
    if service.startswith('mailflow') or service.startswith('listmonk'):
        return 'communications'
    if service.startswith('documenso'):
        return 'documents'
    return 'operations'


def bind_identity_map(records):
    """Compare bind identity, not Docker's noncontractual mount ordering.

    Runtime bind archive numbers are assigned in capture order and kept in
    the original manifest for restores. A later docker inspect may enumerate
    identical mounts in a different order after stop/start. That must not
    invalidate the captured snapshot, but actual changes in source, access or
    destination must still be rejected.
    """
    result = {}
    for record in records:
        key = (record['project'], record['service'], record['destination'])
        if key in result:
            raise ValueError('Duplicate runtime bind identity')
        result[key] = (record['source'], record['read_only'])
    return result


def verify_sources(backup, docker, allow_stopped=False):
    original = json.loads((backup / MANIFEST).read_text())
    ids = checked_output(docker + ['ps', '-aq']).split()
    containers = json.loads(checked_output(docker + ['inspect', *ids])) if ids else []
    test_source = original.get('test_source')
    source_projects = test_projects(test_source['deployment']) if test_source else None
    if source_projects:
        if source_projects != test_source['projects']:
            raise ValueError('Generated test source project identity changed')
        test_runtime(containers, docker, source_projects)
    current = make_inventory(containers, checked_output(docker + ['volume', 'ls', '-q']).splitlines(), source_projects)
    if allow_stopped:
        for inventory in (current, original):
            for record in inventory['services']:
                record.pop('running', None)
    # Report bounded, non-secret drift details rather than only a generic error.
    # Never log raw inspect payloads or container environment variables.
    changes = []
    for key in ('groups', 'services', 'volumes', 'binds', 'non_data_mounts'):
        if key == 'binds':
            before_binds = bind_identity_map(original.get('binds', []))
            after_binds = bind_identity_map(current.get('binds', []))
            if before_binds == after_binds:
                continue
        elif current.get(key, []) == original.get(key, []):
            continue
        if key == 'services':
            before = {(r['project'], r['service']): r for r in original['services']}
            after = {(r['project'], r['service']): r for r in current['services']}
            for identity in sorted(before.keys() | after.keys()):
                prior, now = before.get(identity), after.get(identity)
                if prior == now:
                    continue
                fields = sorted(set(prior or {}) | set(now or {}))
                changed = [field for field in fields if (prior or {}).get(field) != (now or {}).get(field)]
                changes.append(key + ':' + '/'.join(identity) + ' (' + ','.join(changed) + ')')
        elif key == 'groups':
            for group in sorted(set(original['groups']) | set(current['groups'])):
                if original['groups'].get(group) != current['groups'].get(group):
                    changes.append(key + ':' + group)
        elif key == 'binds':
            # Never disclose raw host source paths; identify the affected
            # container and its mount destination instead.
            for identity in sorted(before_binds.keys() | after_binds.keys()):
                if before_binds.get(identity) != after_binds.get(identity):
                    changes.append('binds:' + '/'.join(identity) + ' (source or access changed)')
        else:
            # A volume comparison can contain private source paths.
            changes.append(key + ' (mount inventory changed)')
    if changes:
        raise ValueError('Source containers, images, mounts or installation changed during backup; '
                         'refusing mixed snapshot. Drift: ' + '; '.join(changes[:20]) +
                         ('; ...' if len(changes) > 20 else ''))


def validate_bundle(backup):
    path = backup / MANIFEST
    if not path.is_file():
        raise ValueError('Full recovery requires a fresh format-2 nightly backup with runtime images and service inventory')
    manifest = json.loads(path.read_text())
    validate_non_data_mounts(manifest)
    if manifest.get('format_version') != 2 or manifest.get('image_archive') not in (None, IMAGE_ARCHIVE):
        raise ValueError('Unsupported recovery bundle format')
    expected_groups = set(GROUPS)
    if set(manifest['groups']) != expected_groups or any(
            v not in ('installed', 'not-installed') for v in manifest['groups'].values()):
        raise ValueError('Invalid installed-group inventory')
    if any(manifest['groups'][g] != 'installed' for g in ('core', 'rootedpsyche')):
        raise ValueError('Full recovery is missing required base groups')
    expected_services = {(p, s) for g, specs in GROUPS.items() if manifest['groups'][g] == 'installed'
                         for p, s, _ in specs}
    actual_services = [(r['project'], r['service']) for r in manifest['services']]
    if len(actual_services) != len(set(actual_services)) or set(actual_services) != expected_services:
        raise ValueError('Incomplete/duplicate service inventory')
    if any(not HEX_ID.fullmatch(r['image_id']) for r in manifest['services']):
        raise ValueError('Invalid source image identity')
    images = manifest.get('images', [])
    expected_ids = {r['image_id'] for r in manifest['services']}
    if {r['image_id'] for r in images} != expected_ids or len(images) != len(expected_ids):
        raise ValueError('Incomplete/duplicate image recovery inventory')
    archived = [r for r in images if r.get('recovery') == 'archive']
    for image in images:
        if not re.fullmatch(r'[a-z0-9]+/[a-z0-9_]+(?:/[a-z0-9_]+)?', image.get('platform', '')):
            raise ValueError('Invalid image platform')
        if image.get('recovery') == 'registry':
            if not REGISTRY_REF.fullmatch(image.get('reference', '')):
                raise ValueError('Recovery requires immutable registry digests, never floating tags')
        elif image.get('recovery') != 'archive':
            raise ValueError('Invalid image recovery mode')
    if manifest['image_archive'] != (IMAGE_ARCHIVE if archived else None):
        raise ValueError('Image archive does not match image selection')
    required = set(manifest['required_payloads'])
    package = manifest.get('orgworks_recovery')
    if package is not None:
        if package != ORGWORKS_PACKAGE or package not in required:
            raise ValueError('Invalid OrgWorks recovery payload inventory')
        validate_orgworks_package(backup / package)
    elif (backup / ORGWORKS_PACKAGE).exists() or ORGWORKS_PACKAGE in required:
        raise ValueError('OrgWorks recovery payload is not inventoried')
    expected_volumes = {('volumes/' + a, p, s) for p, s, _, a in VOLUME_SPECS if (p, s) in expected_services}
    expected_volumes |= {(r['archive'], r['project'], r['service']) for r in asset_volume_records(manifest)}
    actual_volumes = {(r['archive'], r['project'], r['service']) for r in manifest['volumes']}
    if expected_volumes != actual_volumes or len(actual_volumes) != len(manifest['volumes']):
        raise ValueError('Incomplete/duplicate volume inventory')
    needed = {a for a, _, _ in expected_volumes} | {'meta/.env',
              'meta/docker-compose.yml', 'meta/frappe-app-versions.txt', 'db/erpnext-all-databases.sql.gz',
              'db/rootedpsyche-wordpress-all-databases.sql.gz'} | {'db/' + s + '.sql.gz' for s, _ in PG}
    if archived:
        needed.add(IMAGE_ARCHIVE)
    elif (backup / IMAGE_ARCHIVE).exists() or IMAGE_ARCHIVE in required:
        raise ValueError('Unnecessary image archive for registry-only recovery')
    if manifest['groups']['dank'] == 'installed':
        needed.add('db/dank-wordpress-all-databases.sql.gz')
    if manifest['groups']['mailflow'] == 'installed':
        needed.add('db/mailflow-postgres.sql.gz')
    if manifest['groups']['authentik'] == 'installed':
        needed.add('db/authentik-postgres.sql.gz')
    if manifest['groups']['omnigent'] == 'installed':
        needed.add('db/omnigent-postgres.sql.gz')
    if manifest['groups']['scheduling'] == 'installed':
        needed |= {'bind_mounts/rallly-selfhosted-env.tgz', 'meta/tymeslot.compose.yml'}
    for index, record in enumerate(manifest['binds']):
        if record['archive'] != 'bind_mounts/runtime-bind-%03d.tgz' % index:
            raise ValueError('Invalid runtime bind archive identity')
        if (record['project'], record['service']) not in expected_services:
            raise ValueError('Unknown bind service')
        if not record['destination'].startswith('/') or '..' in Path(record['destination']).parts:
            raise ValueError('Unsafe bind destination')
        needed.add(record['archive'])
    if not needed <= required:
        raise ValueError('Recovery inventory omits required payloads')
    # A checksum list alone cannot prove completeness; the contract must name every
    # expected payload, and each expected file must itself be in the original list.
    sums = set()
    for line in (backup / 'SHA256SUMS').read_text().splitlines():
        match = re.fullmatch(r'[a-fA-F0-9]{64} [ *](.+)', line)
        if not match:
            raise ValueError('Invalid checksum entry')
        name = Path(match[1])
        if name.is_absolute() or '..' in name.parts:
            raise ValueError('Unsafe checksum path')
        normalized = name.as_posix()
        if normalized in sums:
            raise ValueError('Duplicate checksum entry')
        sums.add(normalized)
    if not (required | {MANIFEST}) <= sums:
        raise ValueError('Recovery payload missing from SHA256SUMS')
    actual_files = {str(p.relative_to(backup)) for p in backup.rglob('*')
                    if p.is_file() and p.name != 'SHA256SUMS'}
    if actual_files != sums:
        raise ValueError('Snapshot file inventory differs from SHA256SUMS')
    if {str(p.relative_to(backup)) for p in (backup / 'volumes').glob('*.tgz')} != {a for a, _, _ in expected_volumes}:
        raise ValueError('Volume payloads differ from installed service inventory')
    if {str(p.relative_to(backup)) for p in (backup / 'db').glob('*.gz')} != {n for n in needed if n.startswith('db/')}:
        raise ValueError('Database payloads differ from installed service inventory')
    for name in required:
        p = backup / name
        if Path(name).is_absolute() or '..' in Path(name).parts or not p.is_file() or not p.resolve().is_relative_to(backup.resolve()):
            raise ValueError('Missing or unsafe recovery payload: ' + name)
        if p.stat().st_size == 0:
            raise ValueError('Empty recovery payload: ' + name)
    if archived:
        # Scan to gzip EOF, including CRC, without expanding layers on disk.
        with gzip.open(backup / IMAGE_ARCHIVE, 'rb') as stream:
            while stream.read(1024 * 1024):
                pass
        with tarfile.open(backup / IMAGE_ARCHIVE, 'r:gz') as archive:
            entries = [m for m in archive if m.name == 'manifest.json' and m.isfile()]
            if len(entries) != 1 or entries[0].size > 10 * 1024 * 1024:
                raise ValueError('Invalid docker image archive manifest')
            if not json.load(archive.extractfile(entries[0])):
                raise ValueError('Empty docker image archive')
    broker_backup = backup / 'meta/github-broker-backup.json'
    if broker_backup.exists():
        import sys as _sys
        _scripts = str(Path(__file__).resolve().parent)
        if _scripts not in _sys.path:
            _sys.path.insert(0, _scripts)
        import github_broker_recovery
        try:
            github_broker_recovery.validate_backup_file(broker_backup)
        except github_broker_recovery.BrokerRecoveryError as exc:
            raise ValueError('Invalid GitHub App broker backup metadata: ' + str(exc)) from None
    return manifest


def image_tag(image_id):
    return 'rootedops-recovery:' + image_id.split(':', 1)[1]


def config_hashes(output):
    return {name: hashlib.sha256((output / name).read_bytes()).hexdigest()
            for name in ('core.yml', 'rootedpsyche.yml', 'dank.yml', 'tymeslot.yml', 'rallly/compose.yml')}


def verified_cached_image(image):
    """Require the original config ID and platform before offline retagging."""
    records=json.loads(checked_output(['docker','image','inspect',image['image_id']]))
    if len(records)!=1:
        raise ValueError('Expected one cached recovery image')
    record=records[0]
    platform='/'.join(str(record.get(k,'')) for k in ('Os','Architecture','Variant') if record.get(k))
    if record.get('Id')!=image['image_id'] or platform!=image['platform']:
        raise ValueError('Cached image identity/platform does not match backup')
    return image['image_id']


def prepare_images(output, backup, offline_cache=False):
    import yaml
    if (output / 'TEST_ENVIRONMENT').read_text().strip() != 'rootedops-full-test':
        raise ValueError('Explicit isolated full-test environment required')
    if (output / 'RESTORE_STARTED').exists() or checked_output(['docker', 'ps', '-aq']).strip():
        raise ValueError('Prepare images only before restoration on an empty test host')
    manifest = validate_bundle(backup)
    subprocess.run(['sha256sum', '--check', '--quiet', 'SHA256SUMS'], cwd=backup, check=True)
    configs = {}
    for project in ('core', 'rootedpsyche', 'dank', 'tymeslot', 'rallly'):
        path = output / ('rallly/compose.yml' if project == 'rallly' else project + '.yml')
        config = yaml.safe_load(path.read_text())
        if config.get('networks', {}).get('default', {}).get('internal') is not True:
            raise ValueError('Outbound isolation required before image preparation')
        configs[project] = (path, config)
    if manifest['image_archive']:
        subprocess.run(['docker', 'image', 'load', '--input', str(backup / IMAGE_ARCHIVE)], check=True)
    ids = sorted({r['image_id'] for r in manifest['services']})
    for image in manifest['images']:
        source = image['image_id']
        if offline_cache:
            source=verified_cached_image(image)
        elif image['recovery'] == 'registry':
            source = image['reference']
            subprocess.run(['docker', 'image', 'pull', '--platform', image['platform'], source], check=True)
        actual = checked_output(['docker', 'image', 'inspect', '--format', '{{.Id}}', source]).strip()
        if actual != image['image_id']:
            raise ValueError('Recovered image does not match backup identity')
        subprocess.run(['docker', 'image', 'tag', source, image_tag(image['image_id'])], check=True)
    sources = {(r['project'], r['service']): r['image_id'] for r in manifest['services']}
    # Initializers share the actual ERP backend image; never rebuild floating refs.
    for service in ('erpnext-apps-init', 'erpnext-configurator', 'erpnext-bootstrap'):
        sources['core', service] = sources['core', 'erpnext-backend']
    for project, (path, config) in configs.items():
        for service, spec in config['services'].items():
            image = sources.get((project, service))
            if image:
                spec['image'] = image_tag(image)
                spec['pull_policy'] = 'never'
                spec.pop('build', None)
                if service in ('librechat-mongodb', 'librechat-kids-mongodb'):
                    # mongo declares /data/configdb as an anonymous image volume.
                    # Give recovered bytes a durable test-only Compose volume.
                    volume = service.replace('-', '_') + '_config'
                    spec['volumes'] = [m for m in spec.get('volumes', []) if
                                       (m.split(':')[1] if isinstance(m, str) else m['target']) != '/data/configdb']
                    spec['volumes'].append(volume + ':/data/configdb')
                    config.setdefault('volumes', {})[volume] = None
            elif service != 'mailpit':
                # Preserve opt-in tools, but keep absent runtime groups disabled.
                # Tool-profile images aren't started by full_restore.
                if not spec.get('profiles'):
                    spec['profiles'] = ['not-in-backup']
        if project == 'core':
            configure_asset_volumes(config, manifest)
        if project == 'rallly' and validate_non_data_mounts(manifest):
            # Preserve the declared null placeholder locally; never extract a
            # character device from an archive or contact an old host path.
            spec = config['services']['web']
            target = RALLLY_NULL_CA['destination']
            spec['volumes'] = [m for m in spec.get('volumes', []) if
                               (m.split(':')[1] if isinstance(m, str) else m['target']) != target]
            spec['volumes'].append({'type': 'bind', 'source': '/dev/null', 'target': target,
                                    'read_only': True, 'bind': {'create_host_path': False}})
        path.write_text(yaml.safe_dump(config, sort_keys=False))
        path.chmod(0o600)
    receipt = {'backup_inventory_sha256': hashlib.sha256((backup / MANIFEST).read_bytes()).hexdigest(),
               'images': ids, 'config_sha256': config_hashes(output), 'apps_started': False,
               'offline_image_cache': bool(offline_cache)}
    private_json(output / 'backup-image-receipt.json', receipt)
    origin='Offline cache verified and custom images loaded' if offline_cache else 'Registry images pulled and custom images loaded'
    print(origin+'; exact identities verified and isolated Compose pinned. No containers started.')


def verify_images(output, backup):
    manifest = validate_bundle(backup)
    path = output / 'backup-image-receipt.json'
    if not path.is_file():
        raise ValueError('Run full_restore.py --prepare-images using this complete backup first')
    receipt = json.loads(path.read_text())
    if receipt['backup_inventory_sha256'] != hashlib.sha256((backup / MANIFEST).read_bytes()).hexdigest() or receipt['config_sha256'] != config_hashes(output):
        raise ValueError('Backup/image preparation receipt no longer matches snapshot or Compose')
    for image in sorted({r['image_id'] for r in manifest['services']}):
        if checked_output(['docker', 'image', 'inspect', '--format', '{{.Id}}', image_tag(image)]).strip() != image:
            raise ValueError('Prepared runtime image identity changed')
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('capture', 'records', 'validate', 'verify-sources', 'finalize-images', 'test-profile', 'stage-orgworks'))
    parser.add_argument('backup', type=Path)
    parser.add_argument('--docker-command', default='sudo docker')
    parser.add_argument('--kind', choices=('images', 'volumes', 'binds', 'cold', 'dank', 'rootedpsyche', 'groups', 'container'))
    parser.add_argument('--service')
    parser.add_argument('--orgworks-package', type=Path)
    parser.add_argument('--test-deployment', type=Path)
    parser.add_argument('--quiesce-mode', choices=('global', 'grouped'), default='global')
    parser.add_argument('--allow-stopped', action='store_true')
    parser.add_argument('--group', choices=SNAPSHOT_GROUPS, help='Filter snapshot plans by dependency group')
    args = parser.parse_args()
    if args.action == 'stage-orgworks':
        if args.orgworks_package is None:
            parser.error('--orgworks-package is required')
        stage_orgworks_package(args.backup, args.orgworks_package)
    elif args.action == 'test-profile':
        test_projects(args.backup)
    elif args.action == 'capture':
        capture(args.backup, shlex.split(args.docker_command), args.test_deployment, args.quiesce_mode)
    elif args.action == 'verify-sources':
        verify_sources(args.backup, shlex.split(args.docker_command), args.allow_stopped)
    elif args.action == 'validate':
        validate_bundle(args.backup)
        print('Complete nightly recovery inventory and image archive validated.')
    elif args.action == 'finalize-images':
        inventory = json.loads((args.backup / MANIFEST).read_text())
        inventory['image_summary']['stored_archive_bytes'] = (args.backup / IMAGE_ARCHIVE).stat().st_size if inventory['image_archive'] else 0
        private_json(args.backup / MANIFEST, inventory)
        print('Final image storage report: ' + json.dumps(inventory['image_summary'], sort_keys=True))
    else:
        m = json.loads((args.backup / MANIFEST).read_text())
        if args.kind == 'images':
            for record in m['images']:
                if record['recovery'] == 'archive':
                    print(record['image_id'])
        elif args.kind == 'volumes':
            for r in m['volumes']:
                if args.group and snapshot_group(r['project'], r['service']) != args.group:
                    continue
                print(r['volume'] + '\t' + Path(r['archive']).name)
        elif args.kind == 'binds':
            for r in m['binds']:
                if args.group and snapshot_group(r['project'], r['service']) != args.group:
                    continue
                print('\t'.join((r['source'], Path(r['archive']).name, r['project'], r['service'], r['destination'])))
        elif args.kind == 'cold':
            # Stop clients before embedded/raw database services; restart in reverse.
            records = [r for r in m['services'] if r['running'] and r['service'] not in LIVE_DATABASES
                       and (not args.group or snapshot_group(r['project'], r['service']) == args.group)]
            records.sort(key=lambda r: r['service'].endswith('-mongodb') or r['service'] in ('db', 'garage', 'erpnext-redis-cache', 'erpnext-redis-queue'))
            for record in records:
                print(record['container'])
        elif args.kind in ('dank', 'rootedpsyche'):
            for r in m['services']:
                if r['service'] == ('dank-wordpress-db' if args.kind == 'dank' else 'rootedpsyche-wordpress-db'):
                    print(r['container'])
        elif args.kind == 'groups':
            print(json.dumps(m['groups'], sort_keys=True))
        elif args.kind == 'container':
            matches = [r['container'] for r in m['services'] if r['service'] == args.service]
            if len(matches) != 1:
                raise ValueError('Exactly one inventoried service required')
            print(matches[0])


if __name__ == '__main__':
    main()
