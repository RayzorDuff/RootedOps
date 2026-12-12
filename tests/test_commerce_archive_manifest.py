import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from commerce_history_inventory import ARCHIVE_DATASETS, verify_archive


class ArchiveManifestTests(unittest.TestCase):
    def test_original_hashes_and_independent_dataset_counts(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)

            def entry(path, content):
                raw = content.encode()
                (root / path).write_bytes(raw)
                return {'path': path, 'sha256': hashlib.sha256(raw).hexdigest()}

            combined = entry('export.json', '{"original": true}')
            counts = entry('source-counts.json', '{"source": "independent fixture enumeration"}')
            manifest = {'store_id': 'fixture', 'cutoff_utc': '2026-12-12T00:00:00Z',
                        'exported_at_utc': '2026-12-12T01:00:00Z',
                        'datasets': {}}
            for name in ARCHIVE_DATASETS:
                rows = [] if name == 'refund_evidence' else [{'id': name}]
                manifest['datasets'][name] = {
                    'expected_count': len(rows), 'count_evidence': counts,
                    'raw': [combined], 'normalized': entry(name + '.json', json.dumps(rows)),
                }
            self.assertEqual(verify_archive(root, manifest)['files_verified'], len(ARCHIVE_DATASETS) + 2)
            refunds = manifest['datasets'].pop('refund_evidence')
            with self.assertRaisesRegex(ValueError, 'dataset coverage'):
                verify_archive(root, manifest)
            manifest['datasets']['refund_evidence'] = refunds
            manifest['datasets']['customers']['raw'].append(refunds['normalized'])
            with self.assertRaisesRegex(ValueError, 'separate from original exports'):
                verify_archive(root, manifest)
            manifest['datasets']['customers']['raw'].pop()
            manifest['datasets']['customers']['expected_count'] += 1
            with self.assertRaisesRegex(ValueError, 'count mismatch'):
                verify_archive(root, manifest)
            manifest['datasets']['customers']['expected_count'] -= 1
            (root / 'export.json').write_text('changed after capture')
            with self.assertRaisesRegex(ValueError, 'checksum mismatch'):
                verify_archive(root, manifest)
