"""Image acceptance must prove recovery on the platform production is recorded to run (#369)."""
from pathlib import Path
import re
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]


class RecordedPlatform(unittest.TestCase):
    def test_image_acceptance_uses_the_pins_of_payroll_acceptance(self):
        script = (ROOT / 'scripts/erpnext_parity_acceptance.sh').read_text()
        workflow = yaml.safe_load((ROOT / '.github/workflows/erpnext-payroll-acceptance.yml').read_text())
        recorded = next(row for row in workflow['jobs']['versions']['strategy']['matrix']['include']
                        if row['name'] == 'recorded')
        defaults = dict(re.findall(r'^(\w+)="\$\{ERPNEXT_PARITY_\w+:-([^}]+)\}"', script, re.M))
        self.assertEqual({'BASE_IMAGE': recorded['image'], 'HRMS': recorded['hrms'], 'ESS': recorded['ess']}, defaults)


if __name__ == '__main__':
    unittest.main()
