"""Image acceptance must prove recovery on the platform production is recorded to run (#369)."""
import json
from pathlib import Path
import re
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]


class RecordedPlatform(unittest.TestCase):
    def test_image_acceptance_uses_the_pins_of_payroll_acceptance(self):
        script = (ROOT / 'scripts/erpnext_parity_acceptance.sh').read_text()
        workflow = yaml.safe_load((ROOT / '.github/workflows/erpnext-payroll-acceptance.yml').read_text())
        # The matrix is an expression choosing between two literal lists; both must hold the same recorded row.
        expression = workflow['jobs']['versions']['strategy']['matrix']['versions']
        choices = [json.loads(found) for found in re.findall(r"'(\[.*?\])'", expression)]
        rows = [row for choice in choices for row in choice if row['name'] == 'recorded']
        self.assertEqual((len(choices), len(rows)), (2, 2))
        self.assertEqual(rows[0], rows[1])
        recorded = rows[0]
        upgrade = '\n'.join(step.get('run', '') for step in workflow['jobs']['upgrade']['steps'])
        for pin in ('image', 'hrms', 'ess'):
            self.assertIn(recorded[pin], upgrade)
        defaults = dict(re.findall(r'^(\w+)="\$\{ERPNEXT_PARITY_\w+:-([^}]+)\}"', script, re.M))
        self.assertEqual({'BASE_IMAGE': recorded['image'], 'HRMS': recorded['hrms'], 'ESS': recorded['ess']}, defaults)


if __name__ == '__main__':
    unittest.main()
