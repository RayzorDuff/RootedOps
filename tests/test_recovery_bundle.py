import copy
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import recovery_bundle as bundle


def containers(groups=None):
    selected = set(groups or bundle.GROUPS)
    result = []
    for group, specs in bundle.GROUPS.items():
        if group not in selected:
            continue
        for project, service, name in specs:
            record = {'Name': '/' + (name or 'arbitrary-project-' + service + '-1'),
                      'Image': 'sha256:' + hashlib.sha256(service.encode()).hexdigest(),
                      'State': {'Running': True},
                      'Config': {'Env': ['PRIVATE_TOKEN=never-serialize-this'],
                                 'Labels': {'com.docker.compose.service': service}}, 'Mounts': []}
            for p, s, target, archive in bundle.VOLUME_SPECS:
                if (p, s) == (project, service):
                    record['Mounts'].append({'Destination': target or '/var/lib/postgresql',
                                             'Type': 'volume', 'Name': 'actual_' + archive[:-4]})
            if project == 'rallly' and service == 'web':
                record['Mounts'].append({'Type': 'bind', 'Source': '/dev/null',
                                         'Destination': bundle.RALLLY_NULL_CA['destination'], 'RW': False})
            result.append(record)
    return result


def write_sums(root):
    (root / 'SHA256SUMS').write_text(''.join(
        hashlib.sha256(p.read_bytes()).hexdigest() + '  ./' + str(p.relative_to(root)) + '\n'
        for p in sorted(root.rglob('*')) if p.is_file() and p.name != 'SHA256SUMS'))


def write_fixture(root, manifest=None):
    manifest = manifest or bundle.make_inventory(containers(), [])
    if 'images' not in manifest:
        local = [{'Id': r['image_id'], 'Size': 4096, 'Os': 'linux', 'Architecture': 'amd64', 'RepoDigests': []}
                 for r in manifest['services']]
        bundle.select_images(manifest, local, lambda ref: {})
    for name in manifest['required_payloads']:
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b'synthetic nonempty payload')
    (root / bundle.MANIFEST).write_text(json.dumps(manifest))
    if manifest['image_archive']:
        with tarfile.open(root / bundle.IMAGE_ARCHIVE, 'w:gz') as archive:
            data = json.dumps([{'Config': 'fixture.json', 'Layers': []}]).encode()
            entry = tarfile.TarInfo('manifest.json')
            entry.size = len(data)
            archive.addfile(entry, io.BytesIO(data))
    write_sums(root)
    return manifest


class VolumeArchiveTests(unittest.TestCase):
    def test_authentik_media_link_allowlisted_only_at_exact_path_and_target(self):
        with tempfile.TemporaryDirectory() as directory:
            for archive_name, member_name, destination, valid in (
                ('authentik_data.tgz', './media', '/media', True),
                ('authentik_data.tgz', './media', '/etc', False),
                ('authentik_data.tgz', './uploads', '/media', False),
                ('authentik_certs.tgz', './media', '/media', False),
                ('appsmith_stacks.tgz', './media', '/media', False),
            ):
                path = Path(directory) / archive_name
                with tarfile.open(path, 'w:gz') as archive:
                    link = tarfile.TarInfo(member_name)
                    link.type = tarfile.SYMTYPE
                    link.linkname = destination
                    archive.addfile(link)
                result = subprocess.run(
                    ['bash', '-c', 'source backup/volume-tools.sh; validate_managed_volume_archive "$1" allow-empty',
                     'test', str(path)], cwd=ROOT, capture_output=True, text=True)
                self.assertEqual(result.returncode == 0, valid,
                                 f'{archive_name} {member_name} -> {destination}: {result.stderr}')

    def test_authentik_media_link_cannot_redirect_nested_archive_payloads(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'authentik_data.tgz'
            with tarfile.open(path, 'w:gz') as archive:
                link = tarfile.TarInfo('media')
                link.type = tarfile.SYMTYPE
                link.linkname = '/media'
                archive.addfile(link)
                payload = tarfile.TarInfo('media/escape.txt')
                payload.size = 1
                archive.addfile(payload, io.BytesIO(b'x'))
            result = subprocess.run(
                ['bash', '-c', 'source backup/volume-tools.sh; validate_managed_volume_archive "$1" allow-empty',
                 'test', str(path)], cwd=ROOT, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('Unsafe archive member underneath Authentik media symlink', result.stderr)

    def test_erpnext_v16_assets_symlink_allowed_only_exact_and_blocks_nested_payloads(self):
        with tempfile.TemporaryDirectory() as directory:
            for archive_name, member_name, destination, valid in (
                ('erpnext_sites.tgz', './assets', '/home/frappe/frappe-bench/assets', True),
                ('erpnext_sites.tgz', './assets', '/etc', False),
                ('erpnext_sites.tgz', './other', '/home/frappe/frappe-bench/assets', False),
                ('appsmith_stacks.tgz', './assets', '/home/frappe/frappe-bench/assets', False),
            ):
                path = Path(directory) / archive_name
                with tarfile.open(path, 'w:gz') as archive:
                    cfg = tarfile.TarInfo('common_site_config.json')
                    cfg.size = 2
                    archive.addfile(cfg, io.BytesIO(b'{}'))
                    link = tarfile.TarInfo(member_name)
                    link.type = tarfile.SYMTYPE
                    link.linkname = destination
                    archive.addfile(link)
                result = subprocess.run(
                    ['bash', '-c', 'source backup/volume-tools.sh; validate_managed_volume_archive "$1"',
                     'test', str(path)], cwd=ROOT, capture_output=True, text=True)
                self.assertEqual(result.returncode == 0, valid,
                                 f'{archive_name} {member_name} -> {destination}: {result.stderr}')

            nested_path = Path(directory) / 'erpnext_sites.tgz'
            with tarfile.open(nested_path, 'w:gz') as archive:
                cfg = tarfile.TarInfo('common_site_config.json')
                cfg.size = 2
                archive.addfile(cfg, io.BytesIO(b'{}'))
                link = tarfile.TarInfo('assets')
                link.type = tarfile.SYMTYPE
                link.linkname = '/home/frappe/frappe-bench/assets'
                archive.addfile(link)
                payload = tarfile.TarInfo('assets/escape.txt')
                payload.size = 1
                archive.addfile(payload, io.BytesIO(b'x'))
            result = subprocess.run(
                ['bash', '-c', 'source backup/volume-tools.sh; validate_managed_volume_archive "$1"',
                 'test', str(nested_path)], cwd=ROOT, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('Unsafe archive member underneath ERPNext v16 assets symlink', result.stderr)


    def test_authentik_optional_archives_may_be_empty_without_weakening_required_volumes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ('authentik_data.tgz', 'authentik_certs.tgz', 'omnigent_data.tgz', 'appsmith_stacks.tgz'):
                path = root / name
                with tarfile.open(path, 'w:gz') as archive:
                    folder = tarfile.TarInfo('./')
                    folder.type = tarfile.DIRTYPE
                    archive.addfile(folder)
                command = ['bash', '-c', 'source backup/volume-tools.sh; validate_managed_volume_archive "$1"', 'test', str(path)]
                result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True)
                if name.startswith(('authentik_', 'omnigent_')):
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                else:
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn('Refusing empty volume archive', result.stderr)


class InventoryTests(unittest.TestCase):
    def test_authentik_optional_inventory_and_secret_contract(self):
        absent = bundle.make_inventory(containers(set(bundle.GROUPS) - {'authentik'}), [])
        self.assertEqual(absent['groups']['authentik'], 'not-installed')
        self.assertNotIn('db/authentik-postgres.sql.gz', absent['required_payloads'])
        present = bundle.make_inventory(containers(), [])
        self.assertEqual(present['groups']['authentik'], 'installed')
        self.assertIn('db/authentik-postgres.sql.gz', present['required_payloads'])
        archives = {r['archive'] for r in present['volumes']}
        self.assertIn('volumes/authentik_data.tgz', archives)
        self.assertIn('volumes/authentik_certs.tgz', archives)
        self.assertFalse(any('authentik_pgdata' in a for a in archives))
        partial = [c for c in containers() if c['Name'] != '/authentik-worker']
        with self.assertRaisesRegex(ValueError, 'Partially installed'):
            bundle.make_inventory(partial, [])
        with self.assertRaisesRegex(ValueError, 'Missing source containers'):
            bundle.make_inventory(containers(set(bundle.GROUPS) - {'authentik'}), ['docker_authentik_pgdata'])
        self.assertIn('authentik-postgres', bundle.LIVE_DATABASES)

    def test_mailflow_optional_group_and_database_dump_contract(self):
        absent = bundle.make_inventory(containers(set(bundle.GROUPS) - {'mailflow'}), [])
        self.assertEqual(absent['groups']['mailflow'], 'not-installed')
        self.assertNotIn('db/mailflow-postgres.sql.gz', absent['required_payloads'])
        installed = bundle.make_inventory(containers(), ['actual_mailflow_postgres_data'])
        self.assertEqual(installed['groups']['mailflow'], 'installed')
        self.assertEqual(len([s for s in installed['services'] if s['service'].startswith('mailflow-')]), 3)
        self.assertIn('db/mailflow-postgres.sql.gz', installed['required_payloads'])
        self.assertFalse(any('mailflow' in r['archive'] for r in installed['volumes']))
        with self.assertRaisesRegex(ValueError, 'Missing source containers'):
            bundle.make_inventory(containers(set(bundle.GROUPS) - {'mailflow'}),
                                  ['docker_mailflow_postgres_data'])
        partial = containers()
        partial = [c for c in partial if c['Name'] != '/mailflow-backend']
        with self.assertRaisesRegex(ValueError, 'Partially installed'):
            bundle.make_inventory(partial, [])
        self.assertIn('mailflow-postgres', bundle.LIVE_DATABASES)

    def test_omnigent_optional_inventory_and_database_dump_contract(self):
        absent = bundle.make_inventory(containers(set(bundle.GROUPS) - {'omnigent'}), [])
        self.assertEqual(absent['groups']['omnigent'], 'not-installed')
        self.assertNotIn('db/omnigent-postgres.sql.gz', absent['required_payloads'])
        self.assertFalse(any('omnigent' in r['archive'] for r in absent['volumes']))
        present = bundle.make_inventory(containers(), [])
        self.assertEqual(present['groups']['omnigent'], 'installed')
        self.assertIn('db/omnigent-postgres.sql.gz', present['required_payloads'])
        archives = {r['archive'] for r in present['volumes']}
        self.assertIn('volumes/omnigent_data.tgz', archives)
        self.assertFalse(any('omnigent_pgdata' in a for a in archives))
        partial = [c for c in containers() if c['Name'] != '/omnigent']
        with self.assertRaisesRegex(ValueError, 'Partially installed'):
            bundle.make_inventory(partial, [])
        for orphan in ('docker_omnigent_pgdata', 'docker_omnigent_data'):
            with self.assertRaisesRegex(ValueError, 'Missing source containers'):
                bundle.make_inventory(containers(set(bundle.GROUPS) - {'omnigent'}), [orphan])
        self.assertIn('omnigent-postgres', bundle.LIVE_DATABASES)
        self.assertNotIn('omnigent-postgres', {s for s, _ in bundle.PG})
        self.assertEqual(bundle.snapshot_group('core', 'omnigent'), 'chat')
        self.assertEqual(bundle.snapshot_group('core', 'omnigent-postgres'), 'chat')

    def test_rallly_null_ca_is_recorded_as_non_data_and_never_archived(self):
        inventory = bundle.make_inventory(containers(), [])
        self.assertEqual(bundle.validate_non_data_mounts(inventory), [bundle.RALLLY_NULL_CA])
        self.assertFalse(any(r['source'] == '/dev/null' for r in inventory['binds']))

    def test_real_custom_ca_is_data_and_other_device_bindings_are_not_allowlisted(self):
        for source, target, writable in [('/private/custom-ca.pem', bundle.RALLLY_NULL_CA['destination'], False),
                                         ('/dev/null', '/other/path', False),
                                         ('/dev/zero', bundle.RALLLY_NULL_CA['destination'], False),
                                         ('/dev/null', bundle.RALLLY_NULL_CA['destination'], True)]:
            records = containers()
            web = next(c for c in records if c['Name'] == '/rallly-selfhosted-web-1')
            web['Mounts'] = [{'Type': 'bind', 'Source': source, 'Destination': target, 'RW': writable}]
            inventory = bundle.make_inventory(records, [])
            self.assertEqual(bundle.validate_non_data_mounts(inventory), [])
            self.assertTrue(any(r['source'] == source for r in inventory['binds']))
        with self.assertRaisesRegex(ValueError, 'non-data'):
            bundle.validate_non_data_mounts({'non_data_mounts': [dict(bundle.RALLLY_NULL_CA, source='/dev/zero')], 'binds': []})
    def test_nested_erp_assets_capture_once_and_preserve_distinct_and_shared_mounts(self):
        source = containers()
        for service, volume in [('erpnext-backend', 'shared-assets'), ('erpnext-websocket', 'shared-assets'),
                                ('erpnext-frontend', 'frontend-assets')]:
            c = next(c for c in source if c['Name'] == '/' + service)
            c['Mounts'].append({'Type': 'volume', 'Name': volume,
                                'Destination': bundle.ERP_ASSETS_TARGET, 'RW': service != 'erpnext-websocket'})
        inventory = bundle.make_inventory(source, [])
        assets = bundle.asset_volume_records(inventory)
        self.assertEqual(len(assets), 2)
        self.assertEqual(assets[0]['consumers'], ['erpnext-backend', 'erpnext-websocket'])
        self.assertEqual(assets[1]['consumers'], ['erpnext-frontend'])
        self.assertEqual(assets[0]['read_only_consumers'], ['erpnext-websocket'])
        config = {'services': {s: {'volumes': ['sites:/home/frappe/frappe-bench/sites']} for s in bundle.ERP_ASSET_SERVICES}}
        bundle.configure_asset_volumes(config, inventory)
        mounts = {s: config['services'][s]['volumes'] for s in config['services']}
        self.assertIn('recovered_erp_assets_00:' + bundle.ERP_ASSETS_TARGET, mounts['erpnext-backend'])
        self.assertIn('recovered_erp_assets_00:' + bundle.ERP_ASSETS_TARGET + ':ro', mounts['erpnext-websocket'])
        self.assertIn('recovered_erp_assets_01:' + bundle.ERP_ASSETS_TARGET, mounts['erpnext-frontend'])
        self.assertEqual(mounts['erpnext-queue-short'], ['sites:/home/frappe/frappe-bench/sites'])
        with tempfile.TemporaryDirectory() as directory:
            backup = Path(directory)
            write_fixture(backup, inventory)
            bundle.validate_bundle(backup)
            (backup / assets[0]['archive']).unlink()
            write_sums(backup)
            with self.assertRaisesRegex(ValueError, 'missing from SHA256SUMS'):
                bundle.validate_bundle(backup)

    def test_assets_not_declared_on_source_do_not_create_extra_archives(self):
        inventory = bundle.make_inventory(containers(), [])
        self.assertEqual(bundle.asset_volume_records(inventory), [])
        self.assertFalse(any('erpnext_assets_' in p for p in inventory['required_payloads']))

    def test_assets_consumer_aliases_are_validated_before_image_preparation(self):
        inventory = {'volumes': [{'kind': 'erp-assets', 'project': 'core', 'service': 'erpnext-backend',
                                  'destination': bundle.ERP_ASSETS_TARGET, 'volume': 'fixture',
                                  'archive': 'volumes/erpnext_assets_00.tgz', 'consumers': ['erpnext-backend', 'n8n']}]}
        with self.assertRaisesRegex(ValueError, 'consumer'):
            bundle.asset_volume_records(inventory)

    def test_full_restore_consumes_assets_from_the_verified_inventory(self):
        import full_restore
        from unittest.mock import Mock
        source = containers()
        next(c for c in source if c['Name'] == '/erpnext-backend')['Mounts'].append(
            {'Type': 'volume', 'Name': 'anonymous-assets', 'Destination': bundle.ERP_ASSETS_TARGET})
        inventory = bundle.make_inventory(source, [])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); backup = root / 'backup'; output = root / 'test'
            for path in (backup / 'meta', backup / 'volumes', output):
                path.mkdir(parents=True)
            (backup / 'meta/.env').write_text('')
            (output / '.env').write_text('N8N_ENCRYPTION_KEY=synthetic\n')
            for record in bundle.asset_volume_records(inventory):
                (backup / record['archive']).write_bytes(b'synthetic')
            recovery = full_restore.Recovery(output, backup)
            recovery.bundle = inventory
            recovery.preflight = Mock(); recovery.volume = Mock()
            with patch.object(full_restore, 'fence_commerce_workers') as fence:
                recovery.run(None)
            fence.assert_called_once_with(backup)
            self.assertEqual([call.args for call in recovery.volume.call_args_list],
                             [('core', 'erpnext-backend', bundle.ERP_ASSETS_TARGET, 'erpnext_assets_00.tgz')])

    def test_historical_multi_volume_restore_replaces_fresh_shared_assets_mount(self):
        # Fresh host_recovery.prepare() injects a shared erpnext_assets mount into core.yml.
        # Restoring a historical multi-volume production snapshot must replace that mount cleanly.
        config = {
            'volumes': {'erpnext_sites': None, 'erpnext_assets': None},
            'services': {
                'erpnext-backend': {'volumes': ['erpnext_sites:/home/frappe/frappe-bench/sites',
                                                'erpnext_assets:/home/frappe/frappe-bench/sites/assets']},
                'erpnext-frontend': {'volumes': ['erpnext_sites:/home/frappe/frappe-bench/sites',
                                                 'erpnext_assets:/home/frappe/frappe-bench/sites/assets:ro']},
            },
        }
        manifest = {
            'volumes': [
                {'kind': 'erp-assets', 'project': 'core', 'service': 'erpnext-backend',
                 'destination': bundle.ERP_ASSETS_TARGET, 'volume': 'old-anon-0',
                 'archive': 'volumes/erpnext_assets_00.tgz', 'consumers': ['erpnext-backend'], 'read_only_consumers': []},
                {'kind': 'erp-assets', 'project': 'core', 'service': 'erpnext-frontend',
                 'destination': bundle.ERP_ASSETS_TARGET, 'volume': 'old-anon-1',
                 'archive': 'volumes/erpnext_assets_01.tgz', 'consumers': ['erpnext-frontend'], 'read_only_consumers': ['erpnext-frontend']},
            ],
        }
        bundle.configure_asset_volumes(config, manifest)
        self.assertIn('recovered_erp_assets_00:/home/frappe/frappe-bench/sites/assets',
                      config['services']['erpnext-backend']['volumes'])
        self.assertNotIn('erpnext_assets:/home/frappe/frappe-bench/sites/assets',
                         config['services']['erpnext-backend']['volumes'])
        self.assertIn('recovered_erp_assets_01:/home/frappe/frappe-bench/sites/assets:ro',
                      config['services']['erpnext-frontend']['volumes'])
        self.assertNotIn('erpnext_assets:/home/frappe/frappe-bench/sites/assets:ro',
                         config['services']['erpnext-frontend']['volumes'])

    def test_every_installed_service_image_and_persistent_volume_is_in_contract(self):
        source = containers()
        source[0]['Config']['Env'].append('PASSWORD=secret')
        backend = next(c for c in source if c['Name'] == '/erpnext-backend')
        worker = next(c for c in source if c['Name'] == '/erpnext-queue-short')
        worker['Mounts'] = copy.deepcopy(backend['Mounts'])
        # Discover a private Board bind from the actual mounted path.
        wp = next(c for c in source if c['Config']['Labels']['com.docker.compose.service'] == 'rootedpsyche-wordpress')
        wp['Mounts'].append({'Type': 'bind', 'Source': '/private/board records',
                             'Destination': '/srv/rootedpsyche-board-supplements', 'RW': False})
        inventory = bundle.make_inventory(source, [])
        self.assertEqual(len(inventory['volumes']), len(bundle.VOLUME_SPECS))
        required = set(inventory['required_payloads'])
        self.assertIn('db/dank-wordpress-all-databases.sql.gz', required)
        self.assertIn('volumes/librechat-mongodb.tgz', required)
        self.assertIn('volumes/librechat-kids-mongodb.tgz', required)
        self.assertIn(bundle.IMAGE_ARCHIVE, required)
        self.assertIn('bind_mounts/runtime-bind-000.tgz', required)
        self.assertEqual(inventory['binds'][0]['source'], '/private/board records')
        serialized = json.dumps(inventory)
        self.assertNotIn('never-serialize-this', serialized)
        self.assertNotIn('PASSWORD', serialized)
        self.assertEqual({r['image_id'] for r in inventory['services']}, {c['Image'] for c in source})
        # Release rehearsal/helper containers can have Labels: null. They are
        # unrelated to the scoped production services and must be ignored.
        source.append({'Name': '/release-helper', 'Config': {'Labels': None}})
        bundle.make_inventory(source, [])

    def test_missing_partial_ambiguous_and_unmapped_sources_fail(self):
        source = containers()
        with self.assertRaisesRegex(ValueError, 'Partially installed'):
            bundle.make_inventory(source[1:], [])
        wp = next(c for c in source if c['Config']['Labels']['com.docker.compose.service'] == 'dank-wordpress')
        with self.assertRaisesRegex(ValueError, 'Ambiguous'):
            bundle.make_inventory(source + [copy.deepcopy(wp)], [])
        source[0]['Mounts'].append({'Type': 'volume', 'Destination': '/unmapped', 'Name': 'extra'})
        # Live SQL data volumes are deliberately covered by dumps, not raw copies.
        source[8]['Mounts'].append({'Type': 'volume', 'Destination': '/unmapped', 'Name': 'extra'})
        with self.assertRaisesRegex(ValueError, 'Unmapped persistent'):
            bundle.make_inventory(source, [])

    def test_absence_is_explicit_and_orphaned_optional_state_is_not_skipped(self):
        source = containers(['core', 'rootedpsyche'])
        inventory = bundle.make_inventory(source, [])
        self.assertEqual(inventory['groups']['dank'], 'not-installed')
        self.assertEqual(inventory['groups']['librechat'], 'not-installed')
        for name in ('docker_librechat_data', 'dank-store-test_dank_wordpress_html', 'rootedops-scheduling_tymeslot_pg'):
            with self.assertRaisesRegex(ValueError, 'Missing source containers'):
                bundle.make_inventory(source, [name])
        # Adult absence is independent of an installed kids instance.
        bundle.make_inventory(containers(['core', 'rootedpsyche', 'librechat-kids']), ['docker_librechat_kids_data'])

    def test_bind_mount_reordering_is_not_drift_but_source_change_is(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = containers()
            app = next(c for c in source if c['Name'] == '/n8n')
            app['Mounts'].extend([
                {'Type': 'bind', 'Source': '/srv/private/first', 'Destination': '/app/config-a', 'RW': False},
                {'Type': 'bind', 'Source': '/srv/private/second', 'Destination': '/app/config-b', 'RW': True},
            ])
            original = bundle.make_inventory(source, [])
            (root / 'meta').mkdir()
            (root / bundle.MANIFEST).write_text(json.dumps(original))

            def inspect(command):
                if command[1:3] == ['ps', '-aq']:
                    return 'fixture-id'
                if command[1] == 'inspect':
                    return json.dumps(source)
                return ''

            with patch.object(bundle, 'checked_output', side_effect=inspect):
                bundle.verify_sources(root, ['docker'])
                # Docker may re-enumerate the same bind mounts after restart.
                app['Mounts'].reverse()
                bundle.verify_sources(root, ['docker'])
                # A real change must still be refused, without leaking host paths.
                next(m for m in app['Mounts'] if m['Destination'] == '/app/config-a')['Source'] = '/srv/private/changed'
                with self.assertRaisesRegex(ValueError, 'binds:core/n8n//app/config-a') as failure:
                    bundle.verify_sources(root, ['docker'])
                self.assertNotIn('/srv/private', str(failure.exception))

    def test_source_drift_refuses_mixing_images_and_data_but_allows_our_pause(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = containers()
            original = bundle.make_inventory(source, [])
            (root / 'meta').mkdir()
            (root / bundle.MANIFEST).write_text(json.dumps(original))
            def inspect(command):
                if command[1:3] == ['ps', '-aq']:
                    return 'fixture-id'
                if command[1] == 'inspect':
                    return json.dumps(source)
                return ''
            with patch.object(bundle, 'checked_output', side_effect=inspect):
                bundle.verify_sources(root, ['docker'])
                source[0]['State']['Running'] = False
                with self.assertRaisesRegex(ValueError, 'changed during backup'):
                    bundle.verify_sources(root, ['docker'])
                bundle.verify_sources(root, ['docker'], allow_stopped=True)
                source[0]['Image'] = 'sha256:' + '9' * 64
                with self.assertRaisesRegex(ValueError, 'services:core/erpnext-backend|services:') as failure:
                    bundle.verify_sources(root, ['docker'], allow_stopped=True)
                self.assertIn('image_id', str(failure.exception))
                self.assertNotIn('PRIVATE_TOKEN', str(failure.exception))


class ImageSelectionTests(unittest.TestCase):
    def test_published_images_omit_bytes_and_only_used_custom_image_is_archived(self):
        public, custom, unused = ['sha256:' + digit * 64 for digit in ('1', '2', '3')]
        inventory = {'services': [{'project': 'core', 'service': name, 'image_id': image}
                                 for name, image in [('postgres', public), ('documenso', custom), ('erp-worker', custom)]],
                     'required_payloads': [bundle.IMAGE_ARCHIVE]}
        images = [{'Id': image, 'Size': size, 'Os': 'linux', 'Architecture': 'amd64', 'RepoDigests': refs}
                  for image, size, refs in [(public, 5000, ['docker.io/library/postgres@' + public]),
                                            (custom, 7000, []), (unused, 99000, [])]]
        bundle.select_images(inventory, images, lambda ref: {'schemaVersion': 2})
        self.assertEqual([(r['image_id'], r['recovery']) for r in inventory['images']], [(public, 'registry'), (custom, 'archive')])
        self.assertEqual(inventory['image_summary']['archived_uncompressed_bytes'], 7000)
        self.assertEqual(inventory['image_summary']['registry_uncompressed_bytes_omitted'], 5000)
        self.assertEqual(inventory['images'][1]['services'], ['core/documenso', 'core/erp-worker'])

    def test_config_identity_and_multiarch_platform_must_match(self):
        image = {'Id': 'sha256:' + '1' * 64, 'Os': 'linux', 'Architecture': 'amd64'}
        root, arm, amd = ['sha256:' + digit * 64 for digit in ('2', '3', '4')]
        manifests = {'repo@' + root: {'schemaVersion': 2, 'manifests': [
            {'digest': arm, 'platform': {'os': 'linux', 'architecture': 'arm64'}},
            {'digest': amd, 'platform': {'os': 'linux', 'architecture': 'amd64'}}]},
            'repo@' + arm: {'schemaVersion': 2, 'config': {'digest': image['Id']}},
            'repo@' + amd: {'schemaVersion': 2, 'config': {'digest': image['Id']}}}
        self.assertTrue(bundle.registry_matches('repo@' + root, image, manifests.__getitem__))
        manifests['repo@' + amd]['config']['digest'] = arm
        self.assertFalse(bundle.registry_matches('repo@' + root, image, manifests.__getitem__))

    def test_loaded_public_tag_is_resolved_to_immutable_matching_digest(self):
        image = {'Id': 'sha256:' + '1' * 64, 'Size': 10, 'Os': 'linux', 'Architecture': 'amd64',
                 'RepoDigests': [], 'RepoTags': ['postgres:16']}
        digest = 'postgres@sha256:' + '2' * 64
        inventory = {'services': [{'project': 'core', 'service': 'postgres', 'image_id': image['Id']}],
                     'required_payloads': [bundle.IMAGE_ARCHIVE]}
        def inspect(reference):
            if reference != digest:
                raise RuntimeError('Config digest is not a registry manifest')
            return {'schemaVersion': 2, 'config': {'digest': image['Id']}}
        bundle.select_images(inventory, [image], inspect, lambda tag: [digest])
        self.assertEqual(inventory['images'][0]['reference'], digest)
        self.assertIsNone(inventory['image_archive'])
        self.assertNotIn(bundle.IMAGE_ARCHIVE, inventory['required_payloads'])

    def test_loaded_public_index_identity_avoids_unnecessary_archival(self):
        image = {'Id': 'sha256:' + '1' * 64, 'Size': 10, 'Os': 'linux', 'Architecture': 'amd64',
                 'RepoDigests': [], 'RepoTags': ['postgres:16']}
        inventory = {'services': [{'project': 'core', 'service': 'postgres', 'image_id': image['Id']}],
                     'required_payloads': [bundle.IMAGE_ARCHIVE]}
        bundle.select_images(inventory, [image], lambda ref: {'schemaVersion': 2}, lambda tag: [])
        self.assertEqual(inventory['images'][0]['reference'], 'postgres@' + image['Id'])
        self.assertIsNone(inventory['image_archive'])

    def test_wrong_registry_content_never_silently_becomes_a_large_archive(self):
        image = {'Id': 'sha256:' + '1' * 64, 'Size': 10, 'Os': 'linux', 'Architecture': 'amd64',
                 'RepoDigests': ['postgres@sha256:' + '2' * 64]}
        inventory = {'services': [{'project': 'core', 'service': 'postgres', 'image_id': image['Id']}],
                     'required_payloads': []}
        with self.assertRaisesRegex(ValueError, 'no automatic image-archive fallback'):
            bundle.select_images(inventory, [image], lambda ref: {'schemaVersion': 2, 'config': {'digest': 'sha256:' + '3' * 64}})

    def test_local_build_repository_digest_does_not_mean_image_was_published(self):
        image = {'Id': 'sha256:' + '1' * 64, 'Size': 10, 'Os': 'linux', 'Architecture': 'amd64',
                 'RepoDigests': ['local-build@sha256:' + '1' * 64]}
        inventory = {'services': [{'project': 'core', 'service': 'documenso', 'image_id': image['Id']}],
                     'required_payloads': []}
        def missing(reference):
            raise bundle.RegistryNotPublished('never pushed')
        bundle.select_images(inventory, [image], missing)
        self.assertEqual(inventory['images'][0]['recovery'], 'archive')
        self.assertIn(bundle.IMAGE_ARCHIVE, inventory['required_payloads'])

    def test_registry_not_published_is_distinct_from_outage_rate_limit_or_bad_response(self):
        for error, expected in [
            (subprocess.CalledProcessError(1, ['docker'], stderr='denied: requested access to the resource is denied'), bundle.RegistryNotPublished),
            (subprocess.CalledProcessError(1, ['docker'], stderr='toomanyrequests: retry later'), RuntimeError),
            (subprocess.TimeoutExpired(['docker'], 30), RuntimeError),
        ]:
            with patch.object(bundle.subprocess, 'run', side_effect=error), patch.object(bundle.time, 'sleep'):
                with self.assertRaises(expected) as caught:
                    bundle.registry_json(['docker'], '/anonymous', 'repo@sha256:' + '1' * 64)
                if expected == RuntimeError:
                    self.assertNotIsInstance(caught.exception, bundle.RegistryNotPublished)


class RegistryProbeTests(unittest.TestCase):
    digest = 'sha256:' + '1' * 64

    class Response:
        def __init__(self, body=b'', headers=None):
            self.body = body
            self.headers = headers or {}
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def read(self, limit):
            return self.body[:limit]

    def responses(self, digest=None):
        return [self.Response(b'{"token":"synthetic-anonymous-pull-token"}'),
                self.Response(headers={'Docker-Content-Digest': digest or self.digest,
                                       'Content-Type': 'application/vnd.oci.image.index.v1+json'})]

    def test_matching_dockerhub_source_uses_head_without_manifest_cli_or_image_download(self):
        from unittest.mock import Mock
        opener = Mock()
        opener.open.side_effect = self.responses()
        ref = 'wordpress@' + self.digest
        with patch.object(bundle.urllib.request, 'build_opener', return_value=opener), patch.object(bundle, 'registry_json') as cli:
            result = bundle.source_manifest(['docker'], '/anonymous', ref, {self.digest})
            cli.assert_not_called()
        self.assertEqual(result['verification'], 'anonymous-registry-head')
        requests = [call.args[0] for call in opener.open.call_args_list]
        self.assertEqual([r.get_method() for r in requests], ['GET', 'HEAD'])
        self.assertEqual(requests[1].full_url, 'https://registry-1.docker.io/v2/library/wordpress/manifests/' + self.digest)
        self.assertNotIn('synthetic-anonymous-pull-token', str(result))
        self.assertEqual(bundle.dockerhub_repository('docker.io/library/wordpress@' + self.digest), 'library/wordpress')
        self.assertIsNone(bundle.dockerhub_repository('registry.example.com/wordpress@' + self.digest))

    def test_classic_config_identity_and_other_registries_retain_full_manifest_matching(self):
        ref = 'wordpress@' + self.digest
        with patch.object(bundle, 'registry_json', return_value={'schemaVersion': 2}) as cli, patch.object(bundle, 'dockerhub_head') as head:
            bundle.source_manifest(['docker'], '/anonymous', ref, {'sha256:' + '2' * 64})
            bundle.source_manifest(['docker'], '/anonymous', 'registry.example.com/app@' + self.digest, {self.digest})
            self.assertEqual(cli.call_count, 2)
            head.assert_not_called()

    def test_transient_head_failure_retries_and_can_recover(self):
        from unittest.mock import Mock
        opener = Mock()
        token, response = self.responses()
        opener.open.side_effect = [token, bundle.urllib.error.HTTPError('https://registry-1.docker.io/', 503, 'unavailable', {}, None), token, response]
        with patch.object(bundle.urllib.request, 'build_opener', return_value=opener), patch.object(bundle.time, 'sleep') as sleep:
            bundle.dockerhub_head('wordpress@' + self.digest)
            self.assertEqual(opener.open.call_count, 4)
            sleep.assert_called_once_with(1)

    def test_rate_limit_and_auth_server_failures_are_not_unpublished_images(self):
        from unittest.mock import Mock
        for code in (429, 403, 401, 404, 503):
            opener = Mock()
            opener.open.side_effect = bundle.urllib.error.HTTPError('https://auth.docker.io/token', code, 'private-response-marker', {}, None)
            with patch.object(bundle.urllib.request, 'build_opener', return_value=opener), patch.object(bundle.time, 'sleep'):
                with self.assertRaises(RuntimeError) as caught:
                    bundle.dockerhub_head('wordpress@' + self.digest)
                self.assertNotIsInstance(caught.exception, bundle.RegistryNotPublished)
                self.assertIn('after 3 attempts', str(caught.exception))
                self.assertIn(str(code), str(caught.exception))
                self.assertNotIn('private-response-marker', str(caught.exception))

    def test_missing_manifest_is_not_retried_but_wrong_digest_is_never_accepted(self):
        from unittest.mock import Mock
        opener = Mock()
        token, response = self.responses()
        opener.open.side_effect = [token, bundle.urllib.error.HTTPError('https://registry-1.docker.io/', 404, 'missing', {}, None)]
        with patch.object(bundle.urllib.request, 'build_opener', return_value=opener), patch.object(bundle.time, 'sleep') as sleep:
            with self.assertRaises(bundle.RegistryNotPublished):
                bundle.dockerhub_head('wordpress@' + self.digest)
            sleep.assert_not_called()
        opener.open.side_effect = self.responses('sha256:' + '2' * 64) * 3
        with patch.object(bundle.urllib.request, 'build_opener', return_value=opener), patch.object(bundle.time, 'sleep'):
            with self.assertRaisesRegex(RuntimeError, 'different manifest digest'):
                bundle.dockerhub_head('wordpress@' + self.digest)


class CompletenessTests(unittest.TestCase):
    def test_orgworks_encrypted_sidecar_is_inventoried_and_required(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as source:
            root = Path(directory)
            write_fixture(root)
            package = Path(source) / 'orgworks.age'
            package.write_bytes(b'plaintext')
            with self.assertRaisesRegex(ValueError, 'binary age'):
                bundle.stage_orgworks_package(root, package)
            package.write_bytes(b'age-encryption.org/v1\nsynthetic-envelope')
            bundle.stage_orgworks_package(root, package)
            write_sums(root)
            result = bundle.validate_bundle(root)
            self.assertIn(bundle.ORGWORKS_PACKAGE, result['required_payloads'])
            (root / bundle.ORGWORKS_PACKAGE).unlink()
            write_sums(root)
            with self.assertRaisesRegex(ValueError, 'regular file'):
                bundle.validate_bundle(root)

    def test_missing_archive_even_after_rewriting_checksums_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_fixture(root)
            bundle.validate_bundle(root)
            (root / 'volumes/librechat-kids-mongodb.tgz').unlink()
            write_sums(root)
            with self.assertRaisesRegex(ValueError, 'missing from SHA256SUMS'):
                bundle.validate_bundle(root)

    def test_contract_cannot_delete_required_payload_or_group_services(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            m = write_fixture(root)
            m['required_payloads'].remove('db/dank-wordpress-all-databases.sql.gz')
            (root / bundle.MANIFEST).write_text(json.dumps(m))
            write_sums(root)
            with self.assertRaisesRegex(ValueError, 'omits required'):
                bundle.validate_bundle(root)
            m = write_fixture(root)
            m['services'].pop()
            (root / bundle.MANIFEST).write_text(json.dumps(m))
            write_sums(root)
            with self.assertRaisesRegex(ValueError, 'service inventory'):
                bundle.validate_bundle(root)

    def test_old_snapshot_and_corrupt_image_archive_fail(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaisesRegex(ValueError, 'fresh format-2'):
                bundle.validate_bundle(root)
            write_fixture(root)
            (root / bundle.IMAGE_ARCHIVE).write_bytes(b'invalid gzip')
            write_sums(root)
            with self.assertRaises((OSError, ValueError)):
                bundle.validate_bundle(root)

    def test_prepare_images_pins_custom_and_floating_images_without_starting_apps(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            backup = root / 'backup'
            manifest = write_fixture(backup)
            output = root / 'test'
            output.mkdir()
            (output / 'TEST_ENVIRONMENT').write_text('rootedops-full-test')
            for project in ('core', 'rootedpsyche', 'dank', 'tymeslot', 'rallly'):
                path = output / ('rallly/compose.yml' if project == 'rallly' else project + '.yml')
                path.parent.mkdir(exist_ok=True)
                services = {r['service']: {'image': 'floating:latest', 'build': {'context': '.'},
                                          'ports': ['127.0.0.1:9999:80']}
                            for r in manifest['services'] if r['project'] == project}
                if project == 'core':
                    services['erpnext-apps-init'] = {'build': {'context': '.'}}
                path.write_text(yaml.safe_dump({'services': services, 'networks': {'default': {'internal': True}}}))
            def output_for(command):
                if command[1:3] == ['ps', '-aq']:
                    return ''
                name = command[-1]
                return name if name.startswith('sha256:') else 'sha256:' + name.split(':')[1]
            with patch.object(bundle, 'checked_output', side_effect=output_for), patch.object(bundle.subprocess, 'run') as run:
                bundle.prepare_images(output, backup)
                commands = [c.args[0] for c in run.call_args_list]
                self.assertTrue(any(c[:3] == ['docker', 'image', 'load'] for c in commands))
                self.assertFalse(any('up' in c or 'start' in c or 'build' in c for c in commands))
                bundle.verify_images(output, backup)
                core = yaml.safe_load((output / 'core.yml').read_text())
                rallly = yaml.safe_load((output / 'rallly/compose.yml').read_text())
                null_mount = next(m for m in rallly['services']['web']['volumes'] if m['target'] == bundle.RALLLY_NULL_CA['destination'])
                self.assertEqual(null_mount['source'], '/dev/null')
                self.assertTrue(null_mount['read_only'])
                self.assertFalse(null_mount['bind']['create_host_path'])
                for service in core['services'].values():
                    self.assertNotIn('build', service)
                    self.assertEqual(service['pull_policy'], 'never')
                self.assertEqual(core['services']['erpnext-apps-init']['image'], core['services']['erpnext-backend']['image'])
                (output / 'core.yml').write_text('tampered')
                with self.assertRaisesRegex(ValueError, 'no longer matches'):
                    bundle.verify_images(output, backup)

    def test_offline_cache_checks_identity_and_platform_without_registry_fallback(self):
        image={'image_id':'sha256:'+'1'*64,'platform':'linux/amd64'}
        correct={'Id':image['image_id'],'Os':'linux','Architecture':'amd64'}
        with patch.object(bundle,'checked_output',return_value=json.dumps([correct])):
            self.assertEqual(bundle.verified_cached_image(image),image['image_id'])
        for wrong in [dict(correct,Id='sha256:'+'2'*64),dict(correct,Architecture='arm64')]:
            with patch.object(bundle,'checked_output',return_value=json.dumps([wrong])):
                with self.assertRaisesRegex(ValueError,'identity/platform'):
                    bundle.verified_cached_image(image)
        with patch.object(bundle,'checked_output',side_effect=RuntimeError('Image absent')):
            with self.assertRaises(RuntimeError):bundle.verified_cached_image(image)

    def test_offline_preparation_preserves_clean_host_guard_and_never_pulls(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);backup=root/'backup';manifest=write_fixture(backup)
            manifest['images'][0].update(recovery='registry',reference='postgres@'+manifest['images'][0]['image_id'])
            (backup/bundle.MANIFEST).write_text(json.dumps(manifest));write_sums(backup)
            output=root/'test';output.mkdir();(output/'TEST_ENVIRONMENT').write_text('rootedops-full-test')
            for project in ('core','rootedpsyche','dank','tymeslot','rallly'):
                path=output/('rallly/compose.yml' if project=='rallly' else project+'.yml');path.parent.mkdir(exist_ok=True)
                services={r['service']:{'image':'floating:latest'} for r in manifest['services'] if r['project']==project}
                path.write_text(yaml.safe_dump({'services':services,'networks':{'default':{'internal':True}}}))
            def inspect(command):
                if command[1:]==['ps','-aq']:return ''
                if '--format' in command:return command[-1]
                return json.dumps([{'Id':command[-1],'Os':'linux','Architecture':'amd64'}])
            with patch.object(bundle,'checked_output',side_effect=inspect),patch.object(bundle.subprocess,'run') as run:
                bundle.prepare_images(output,backup,offline_cache=True)
                commands=[c.args[0] for c in run.call_args_list]
                self.assertFalse(any('pull' in c or 'up' in c or 'start' in c for c in commands))
                receipt=json.loads((output/'backup-image-receipt.json').read_text())
                self.assertTrue(receipt['offline_image_cache']);self.assertFalse(receipt['apps_started'])
            with patch.object(bundle,'checked_output',return_value='existing-container'),patch.object(bundle.subprocess,'run') as run:
                with self.assertRaisesRegex(ValueError,'empty test host'):
                    bundle.prepare_images(output,backup,offline_cache=True)
                run.assert_not_called()

    def test_merged_cli_preserves_offline_cache_and_erp_site_retention(self):
        # Execute the real CLI dispatch with stubbed backends, without Docker,
        # archives or the constructor's prerequisite filesystem reads.
        import ast
        import argparse
        import contextlib
        from unittest.mock import Mock
        tree=ast.parse((ROOT/'scripts/full_restore.py').read_text())
        main=next(n for n in tree.body if isinstance(n,ast.If) and isinstance(n.test,ast.Compare)
                  and isinstance(n.test.left,ast.Name) and n.test.left.id=='__name__')
        code=compile(ast.fix_missing_locations(ast.Module(body=[main],type_ignores=[])),'full_restore.py','exec')
        for options,retain in ((['--prepare-images','--offline-image-cache'],False),
                               (['--check-only','--retain-erp-test-site','--source-site','fixture.invalid'],True)):
            constructor=Mock();prepare=Mock()
            with patch.object(sys,'argv',['full_restore.py','/fixture-target','/fixture-source',*options]),contextlib.redirect_stdout(io.StringIO()):
                exec(code,{'__name__':'__main__','argparse':argparse,'Path':Path,'Recovery':constructor,
                           'COMMERCE_COMPONENTS':[],'prepare_images':prepare})
            self.assertIs(constructor.call_args.args[-1],retain)
            if retain:constructor.return_value.preflight.assert_called_once_with('fixture.invalid');prepare.assert_not_called()
            else:prepare.assert_called_once_with(Path('/fixture-target'),Path('/fixture-source'),offline_cache=True)

    def test_offline_flag_is_rejected_for_other_restore_actions(self):
        result=subprocess.run([sys.executable,str(ROOT/'scripts/full_restore.py'),'/missing-test','/missing-backup',
                               '--offline-image-cache','--check-only'],capture_output=True,text=True)
        self.assertEqual(result.returncode,2)
        self.assertIn('requires --prepare-images',result.stderr)


FAKE_DOCKER = r'''#!/usr/bin/env python3
import io,json,os,pathlib,sys,tarfile
args=sys.argv[1:]; root=pathlib.Path(os.environ['FIXTURE_ROOT'])
state=json.loads((root/'state.json').read_text())
with (root/'events').open('a') as f:f.write(json.dumps(args)+'\n')
if args[0]=='--config':args=args[2:]
def archive(path,filename='fixture',data=b'synthetic'):
 path.parent.mkdir(parents=True,exist_ok=True)
 with tarfile.open(path,'w:gz') as t:
  m=tarfile.TarInfo(filename);m.size=len(data);t.addfile(m,io.BytesIO(data))
if args[:2]==['ps','-aq']: print('\n'.join(c['Name'].lstrip('/') for c in state))
elif args[0]=='inspect':
 if '-f' in args:print('true')
 else:print(json.dumps([c for c in state if c['Name'].lstrip('/') in args[1:]]))
elif args[:2]==['volume','ls']: print('\n'.join(m['Name'] for c in state for m in c['Mounts'] if m['Type']=='volume'))
elif args[:2]==['volume','inspect']:pass
elif args[:2]==['image','inspect']:
 result=[]
 for image in args[2:]:
  custom=any(c['Image']==image and c['Name'] in ('/documenso','/erpnext-backend') for c in state)
  if os.environ.get('REGISTRY_ONLY'):custom=False
  result.append({'Id':image,'Size':4096,'Os':'linux','Architecture':'amd64','RepoDigests':['registry.fixture.invalid/'+('unpublished' if custom else 'runtime')+'@'+image]})
 print(json.dumps(result))
elif args[:2]==['manifest','inspect']:
 if os.environ.get('FAIL_REGISTRY'):sys.exit(25)
 if '/unpublished@' in args[-1]:print('denied: requested access to the resource is denied',file=sys.stderr);sys.exit(26)
 print(json.dumps({'schemaVersion':2,'config':{'digest':args[-1].split('@')[1]}}))
elif args[:2]==['image','save']:
 if os.environ.get('FAIL_IMAGES'):sys.exit(22)
 with tarfile.open(fileobj=sys.stdout.buffer,mode='w|') as t:
  data=json.dumps([{'Config':v.split(':')[1]+'.json','Layers':[]} for v in args[2:]]).encode()
  m=tarfile.TarInfo('manifest.json');m.size=len(data);t.addfile(m,io.BytesIO(data))
elif args[:2]==['image','ls'] or args[0] in ('version','ps'):print('synthetic metadata')
elif args[0] in ('stop','start'):
 if args[0]=='start' and args[1]==os.environ.get('FAIL_START'):sys.exit(24)
 for c in state:
  if c['Name'].lstrip('/')==args[1]:c['State']['Running']=args[0]=='start'
 (root/'state.json').write_text(json.dumps(state))
elif args[0]=='exec':
 if 'bench' in args:print('frappe 16.fixture\nerpnext 16.fixture')
 else:print('-- synthetic SQL dump\nCREATE TABLE fixture(id integer);')
elif args[0]=='run':
 mounts=[args[i+1] for i,v in enumerate(args) if v=='-v']
 dest=next(pathlib.Path(m.rsplit(':',1)[0]) for m in mounts if m.endswith(':/backup'))
 if any(m.endswith(':/volume:ro') for m in mounts):
  filename=args[-1].split('/backup/')[1].split()[0]
  if filename==os.environ.get('FAIL_ARCHIVE'):sys.exit(23)
  archive(dest/filename)
 elif args[-1].endswith('.tgz'):archive(dest/args[-1],'payload')
 elif 'rallly-selfhosted-env.tgz' in args[-1]:archive(dest/'rallly-selfhosted-env.tgz','.env',b'SECRET_PASSWORD=fixture\n')
 else:raise SystemExit('unexpected docker helper')
else:raise SystemExit('unexpected docker command')
'''


FAKE_RCLONE = r'''#!/usr/bin/env python3
import os,pathlib,shutil,sys
root=pathlib.Path(os.environ['FIXTURE_ROOT']);args=sys.argv[1:]
with (root/'remote-events').open('a') as f:f.write(' '.join(args)+'\n')
if args[0]=='listremotes':print('fixture:')
elif args[0]=='copy':
 source=pathlib.Path(args[-2])
 if (source/'latest').is_symlink() and (root/'remote').exists():(root/'remote'/'latest').symlink_to(os.readlink(source/'latest'))
 else:shutil.copytree(source,root/'remote',symlinks=True)
elif args[0] in ('mkdir','check','lsf'):pass
else:raise SystemExit('unexpected rclone action')
'''


class NightlyScriptTests(unittest.TestCase):
    def fixture(self, root):
        import shutil
        checkout = root / 'RootedOps'
        for file in ('backup/backup-stack.sh', 'backup/volume-tools.sh', 'backup/commerce-timer-fence.sh', 'scripts/recovery_bundle.py',
                     'scripts/external_mounts.py', 'scripts/backup_health.py', 'config/external-mounts/rootedpsyche-board.json',
                     'docker/docker-compose.yml', 'docker/scheduling/tymeslot.compose.yml'):
            dest = checkout / file
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / file, dest)
        rallly = checkout / 'docker/scheduling/rallly-selfhosted/.env'
        rallly.parent.mkdir()
        rallly.write_text('SECRET_PASSWORD=fixture\n')
        bin_dir = root / 'bin'
        bin_dir.mkdir()
        for name, text in [('docker', FAKE_DOCKER), ('rclone', FAKE_RCLONE)]:
            p = bin_dir / name
            p.write_text(text)
            p.chmod(0o755)
        values = {'DOCKER_BIN': str(bin_dir / 'docker'), 'RCLONE_REMOTE': 'fixture',
                  'LOCAL_STAGING_PARENT': str(root / 'stage'), 'SKIP_BACKUP_PRUNE': 'true',
                  'BACKUP_STABILITY_SECONDS': '0', 'BACKUP_READINESS_SECONDS': '1'}
        for prefix in ('SIG', 'MP_BRIDGE', 'LISTMONK', 'NC', 'DOCUMENSO'):
            for key in ('DB_NAME', 'DB_USER', 'DB_PASSWORD'):
                values[prefix + '_' + key] = 'fixture'
        for key in ('ERPNEXT_DB_ROOT_PASSWORD', 'ROOTEDPSYCHE_WP_DB_ROOT_PASSWORD', 'DANK_WP_DB_ROOT_PASSWORD'):
            values[key] = 'fixture'
        for key in ('MAILFLOW_ENCRYPTION_KEY', 'MAILFLOW_SESSION_SECRET', 'MAILFLOW_DB_PASSWORD',
                    'ROOTEDOPS_AUTHENTIK_DB_PASSWORD', 'ROOTEDOPS_AUTHENTIK_SECRET_KEY',
                    'OMNIGENT_DB_PASSWORD', 'OMNIGENT_OIDC_COOKIE_SECRET'):
            values[key] = 'fixture'
        (checkout / '.env').write_text(''.join(k + '=' + v + '\n' for k, v in values.items()))
        state = containers()
        # Preserve a deliberately stopped app; the backup must not start it.
        next(c for c in state if c['Name'] == '/librechat-kids')['State']['Running'] = False
        (root / 'state.json').write_text(json.dumps(state))
        return checkout, dict(os.environ, FIXTURE_ROOT=str(root), PATH=str(bin_dir) + ':' + os.environ['PATH'])

    def test_nightly_job_produces_complete_bundle_and_resumes_only_running_services(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            checkout, env = self.fixture(root)
            sidecar = root / 'orgworks.age'
            sidecar.write_bytes(b'age-encryption.org/v1\nfixture-ciphertext')
            env['BACKUP_ORGWORKS_PACKAGE'] = str(sidecar)
            result = subprocess.run(['bash', str(checkout / 'backup/backup-stack.sh')], env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            backup = next(p for p in (root / 'remote').iterdir() if p.is_dir() and not p.is_symlink())
            inventory = bundle.validate_bundle(backup)
            self.assertEqual(inventory['orgworks_recovery'], bundle.ORGWORKS_PACKAGE)
            self.assertEqual((backup / bundle.ORGWORKS_PACKAGE).read_bytes(), sidecar.read_bytes())
            self.assertEqual(inventory['non_data_mounts'], [bundle.RALLLY_NULL_CA])
            self.assertEqual(inventory['groups']['dank'], 'installed')
            self.assertEqual(inventory['image_summary']['archived_images'], 2)
            self.assertGreater(inventory['image_summary']['registry_images'], 2)
            self.assertGreater(inventory['image_summary']['stored_archive_bytes'], 0)
            events = [json.loads(line) for line in (root / 'events').read_text().splitlines()]
            self.assertFalse(any('source=/dev/null,' in str(c) for c in events if c[0] == 'run'))
            saved = next(c for c in events if c[:2] == ['image', 'save'])
            self.assertEqual(set(saved[2:]), {r['image_id'] for r in inventory['images'] if r['recovery'] == 'archive'})
            self.assertFalse(set(saved[2:]) & {r['image_id'] for r in inventory['images'] if r['recovery'] == 'registry'})
            self.assertNotIn(['start', 'librechat-kids'], events)
            self.assertIn(['stop', 'librechat-mongodb'], events)
            self.assertIn(['start', 'librechat-mongodb'], events)
            self.assertLess(events.index(['stop', 'n8n']), next(i for i,c in enumerate(events) if c[0]=='exec' and 'pg_dump' in c))
            self.assertLess(events.index(['start', 'librechat-mongodb']), events.index(['start', 'librechat']))
            for row in inventory['services']:
                state = next(c for c in json.loads((root / 'state.json').read_text()) if c['Name'].lstrip('/') == row['container'])
                self.assertEqual(state['State']['Running'], row['running'])
            self.assertEqual((backup / bundle.MANIFEST).stat().st_mode & 0o777, 0o600)

    def test_staging_refuses_missing_or_production_remote_and_pruning(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            checkout, env = self.fixture(root)
            prod_root = root / 'production-tree'
            prod_root.mkdir()
            env['BACKUP_SOURCE_ROOT'] = str(prod_root)
            env['BACKUP_QUIESCE_MODE'] = 'grouped'
            cmd = ['bash', str(checkout / 'backup/backup-stack.sh')]
            missing = subprocess.run(cmd, env=env, capture_output=True, text=True)
            self.assertNotEqual(missing.returncode, 0)
            self.assertIn('requires BACKUP_REMOTE_ROOT_OVERRIDE', missing.stderr)
            env['BACKUP_REMOTE_ROOT_OVERRIDE'] = 'fixture:SignatureGateBackups/rootedops'
            nested = subprocess.run(cmd, env=env, capture_output=True, text=True)
            self.assertNotEqual(nested.returncode, 0)
            self.assertIn('Refusing staging backup inside production prefix', nested.stderr)
            env['BACKUP_REMOTE_ROOT_OVERRIDE'] = 'fixture:SignatureGateBackups/rootedops-issue160-staging'
            env['SKIP_BACKUP_PRUNE'] = 'false'
            pruning = subprocess.run(cmd, env=env, capture_output=True, text=True)
            self.assertNotEqual(pruning.returncode, 0)
            self.assertIn('require SKIP_BACKUP_PRUNE=true', pruning.stderr)
            self.assertFalse((root / 'events').exists())

    def test_grouped_snapshot_restores_each_group_before_stopping_next(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            checkout, env = self.fixture(root)
            env['BACKUP_QUIESCE_MODE'] = 'grouped'
            result = subprocess.run(['bash', str(checkout / 'backup/backup-stack.sh')],
                                    env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            backup = next(p for p in (root / 'remote').iterdir() if p.is_dir() and not p.is_symlink())
            inventory = bundle.validate_bundle(backup)
            self.assertEqual(inventory['groups']['authentik'], 'installed')
            events = [json.loads(line) for line in (root / 'events').read_text().splitlines()]
            self.assertLess(events.index(['start', 'n8n']), events.index(['stop', 'documenso']))
            self.assertLess(events.index(['start', 'documenso']), events.index(['stop', 'listmonk']))
            self.assertLess(events.index(['start', 'listmonk']), events.index(['stop', 'authentik-server']))
            self.assertLess(events.index(['start', 'authentik-server']), events.index(['stop', 'librechat']))
            self.assertLess(events.index(['start', 'librechat-mongodb']), events.index(['stop', 'rootedops-tymeslot']))
            self.assertNotIn(['start', 'librechat-kids'], events)
            self.assertIn('Snapshot group complete; services restarted: scheduling', result.stdout)
            for row in inventory['services']:
                state = next(c for c in json.loads((root / 'state.json').read_text())
                             if c['Name'].lstrip('/') == row['container'])
                self.assertEqual(state['State']['Running'], row['running'])

    def test_grouped_snapshot_failure_restores_group_and_blocks_upload(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            checkout, env = self.fixture(root)
            env['BACKUP_QUIESCE_MODE'] = 'grouped'
            env['FAIL_ARCHIVE'] = 'librechat-mongodb.tgz'
            result = subprocess.run(['bash', str(checkout / 'backup/backup-stack.sh')],
                                    env=env, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('Backup FAILED', result.stdout)
            self.assertFalse((root / 'remote').exists())
            events = [json.loads(line) for line in (root / 'events').read_text().splitlines()]
            self.assertIn(['start', 'librechat-mongodb'], events)
            self.assertIn(['start', 'n8n'], events)
            self.assertNotIn(['stop', 'rootedops-tymeslot'], events)
            self.assertNotIn(['start', 'librechat-kids'], events)

    def test_snapshot_group_plan_covers_every_volume_and_bind_once(self):
        m = bundle.make_inventory(containers(), [])
        self.assertEqual(set(bundle.SNAPSHOT_GROUPS),
                         {bundle.snapshot_group(r['project'], r['service']) for r in m['services']})
        for key in ('volumes', 'binds'):
            grouped = [r for group in bundle.SNAPSHOT_GROUPS for r in m[key]
                       if bundle.snapshot_group(r['project'], r['service']) == group]
            self.assertEqual(grouped, sorted(m[key], key=lambda r: (
                bundle.SNAPSHOT_GROUPS.index(bundle.snapshot_group(r['project'], r['service'])),
                m[key].index(r))))
            self.assertCountEqual([r['archive'] for r in grouped],
                                  [r['archive'] for r in m[key]])

    def test_nightly_job_captures_shared_anonymous_assets_once(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            checkout, env = self.fixture(root)
            state = json.loads((root / 'state.json').read_text())
            for service in ('erpnext-backend', 'erpnext-frontend'):
                next(c for c in state if c['Name'] == '/' + service)['Mounts'].append(
                    {'Type': 'volume', 'Name': 'anonymous-assets-fixture', 'Destination': bundle.ERP_ASSETS_TARGET})
            (root / 'state.json').write_text(json.dumps(state))
            result = subprocess.run(['bash', str(checkout / 'backup/backup-stack.sh')], env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            backup = next(p for p in (root / 'remote').iterdir() if p.is_dir() and not p.is_symlink())
            inventory = bundle.validate_bundle(backup)
            assets = bundle.asset_volume_records(inventory)
            self.assertEqual(len(assets), 1)
            self.assertEqual(assets[0]['consumers'], ['erpnext-backend', 'erpnext-frontend'])
            self.assertTrue((backup / assets[0]['archive']).is_file())
            events = [json.loads(line) for line in (root / 'events').read_text().splitlines()]
            self.assertEqual(sum('anonymous-assets-fixture:/volume:ro' in c for c in events), 1)

    def test_failed_volume_resumes_apps_and_never_uploads_or_prunes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            checkout, env = self.fixture(root)
            env['FAIL_ARCHIVE'] = 'librechat-mongodb.tgz'
            result = subprocess.run(['bash', str(checkout / 'backup/backup-stack.sh')], env=env, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('Backup FAILED', result.stdout)
            self.assertFalse((root / 'remote').exists())
            self.assertEqual([line.split()[0] for line in (root / 'remote-events').read_text().splitlines()],
                             ['listremotes', 'mkdir'])
            events = [json.loads(line) for line in (root / 'events').read_text().splitlines()]
            self.assertIn(['start', 'n8n'], events)
            self.assertIn(['start', 'librechat-mongodb'], events)
            self.assertNotIn(['start', 'librechat-kids'], events)

    def test_failed_restart_retries_and_prevents_publication(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            checkout, env = self.fixture(root)
            env['FAIL_START'] = 'n8n'
            result = subprocess.run(['bash', str(checkout / 'backup/backup-stack.sh')], env=env, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse((root / 'remote').exists())
            events = [json.loads(line) for line in (root / 'events').read_text().splitlines()]
            self.assertEqual(events.count(['start', 'n8n']), 2)

    def test_image_export_failure_happens_before_application_pause(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            checkout, env = self.fixture(root)
            env['FAIL_IMAGES'] = '1'
            result = subprocess.run(['bash', str(checkout / 'backup/backup-stack.sh')], env=env, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            events = [json.loads(line) for line in (root / 'events').read_text().splitlines()]
            self.assertFalse(any(c[0] == 'stop' for c in events))
            self.assertFalse((root / 'remote').exists())

    def test_registry_only_snapshot_omits_image_archive_entirely(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            checkout, env = self.fixture(root)
            env['REGISTRY_ONLY'] = '1'
            result = subprocess.run(['bash', str(checkout / 'backup/backup-stack.sh')], env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            backup = next(p for p in (root / 'remote').iterdir() if p.is_dir() and not p.is_symlink())
            inventory = bundle.validate_bundle(backup)
            self.assertIsNone(inventory['image_archive'])
            self.assertEqual(inventory['image_summary']['stored_archive_bytes'], 0)
            self.assertFalse((backup / bundle.IMAGE_ARCHIVE).exists())
            events = [json.loads(line) for line in (root / 'events').read_text().splitlines()]
            self.assertFalse(any(c[:2] == ['image', 'save'] for c in events))

    def test_registry_outage_never_inflates_backup_or_pauses_apps(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            checkout, env = self.fixture(root)
            env['FAIL_REGISTRY'] = '1'
            result = subprocess.run(['bash', str(checkout / 'backup/backup-stack.sh')], env=env, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('no automatic image-archive fallback', result.stderr)
            events = [json.loads(line) for line in (root / 'events').read_text().splitlines()]
            self.assertFalse(any(c[0] == 'stop' or c[:2] == ['image', 'save'] for c in events))
            self.assertFalse((root / 'remote').exists())

    def test_image_plan_reports_selection_without_exports_pauses_or_uploads(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            checkout, env = self.fixture(root)
            env['BACKUP_IMAGE_PLAN_ONLY'] = 'true'
            result = subprocess.run(['bash', str(checkout / 'backup/backup-stack.sh')], env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn('Image selection:', result.stdout)
            self.assertIn('ARCHIVE core/documenso', result.stdout)
            self.assertIn('REGISTRY ', result.stdout)
            self.assertIn('Image plan only:', result.stdout)
            events = [json.loads(line) for line in (root / 'events').read_text().splitlines()]
            self.assertFalse(any(c[0] in ('stop', 'start', 'exec') or c[:2] == ['image', 'save'] for c in events))
            self.assertFalse((root / 'remote').exists())

    def test_cron_and_manual_runs_cannot_overlap(self):
        import fcntl
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            checkout, env = self.fixture(root)
            (root / 'stage').mkdir()
            with (root / 'stage/.rootedops-backup.lock').open('w') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                result = subprocess.run(['bash', str(checkout / 'backup/backup-stack.sh')], env=env, capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('Another RootedOps backup', result.stderr)
                self.assertFalse((root / 'events').exists())
