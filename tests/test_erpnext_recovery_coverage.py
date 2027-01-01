"""What Compose keeps, recovery must capture (#369).

The nightly capture already refuses a mount it cannot place. This finds the gap in the pull request
that adds the volume, instead of in that night's backup.
"""
from pathlib import Path
import re
import sys
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import erpnext_image_parity as parity  # noqa: E402
import recovery_bundle as bundle  # noqa: E402

COMPOSE = yaml.safe_load((ROOT / 'docker/docker-compose.yml').read_text())


def uncovered(compose):
    archived = {(service, target) for project, service, target, _ in bundle.VOLUME_SPECS if project == 'core'}
    users = {name: [] for name in compose['volumes']}
    for service, spec in compose['services'].items():
        for mount in spec.get('volumes', []):
            source, target = mount.split(':')[:2] if isinstance(mount, str) else (mount.get('source'), mount['target'])
            if source in users:
                users[source].append((service, target))
    # Archived once through any of its services, captured by a logical dump, or declared disposable.
    return [name for name, mounts in users.items() if not any(
        m in archived or m[0] in bundle.LIVE_DATABASES or m in bundle.DISPOSABLE_MOUNTS for m in mounts)]


class RecoveryCoverage(unittest.TestCase):
    def test_every_declared_volume_is_captured(self):
        self.assertEqual([], uncovered(COMPOSE))

    def test_a_forgotten_volume_is_found(self):
        compose = {'volumes': {'erpnext_sites': None, 'erpnext_extra': None}, 'services': {'erpnext-backend': {
            'volumes': ['erpnext_sites:/home/frappe/frappe-bench/sites', 'erpnext_extra:/extra']}}}
        self.assertEqual(['erpnext_extra'], uncovered(compose))

    def test_the_image_identity_of_every_erpnext_service_is_recorded(self):
        core = {service for project, service, _ in bundle.GROUPS['core']}
        self.assertLessEqual(set(parity.SERVICES), core)
        # One-shot services run the backend's image, which prepare_images assigns to them.
        oneshot = {'erpnext-apps-init', 'erpnext-configurator', 'erpnext-bootstrap'}
        self.assertEqual({s for s in COMPOSE['services'] if s.startswith('erpnext-')}, oneshot | {
            s for s in core if s.startswith('erpnext-')})

    def test_image_acceptance_uses_the_platform_recorded_on_production(self):
        script = (ROOT / 'scripts/erpnext_parity_acceptance.sh').read_text()
        recorded = next(row for row in yaml.safe_load((ROOT / '.github/workflows/erpnext-payroll-acceptance.yml').read_text())
                        ['jobs']['versions']['strategy']['matrix']['include'] if row['name'] == 'recorded')
        defaults = dict(re.findall(r'^(\w+)="\$\{ERPNEXT_PARITY_\w+:-([^}]+)\}"', script, re.M))
        self.assertEqual({'BASE_IMAGE': recorded['image'], 'HRMS': recorded['hrms'], 'ESS': recorded['ess']}, defaults)


if __name__ == '__main__':
    unittest.main()
