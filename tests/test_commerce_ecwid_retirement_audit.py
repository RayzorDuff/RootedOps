"""Tests for Work Package F/G: Ecwid retirement audit verifier and ERP persistent image script."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import commerce_ecwid_retirement_audit as audit  # noqa: E402


class EcwidRetirementAndPersistentImageTests(unittest.TestCase):
    def test_persistent_image_promotion_script_syntax_and_tag_validation(self):
        script = ROOT / 'scripts' / 'erpnext_promote_persistent_image.sh'
        self.assertEqual(subprocess.run(['bash', '-n', str(script)], check=False).returncode, 0)
        # Rejects non-candidate tag immediately
        bad = subprocess.run(['bash', str(script), '--candidate', 'rootedops-erpnext:version-16'],
                             capture_output=True, text=True, check=False)
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn('review-*', bad.stderr)

    def test_retirement_audit_blocks_until_all_gates_and_checksums_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            env_path = t / '.env'
            env_path.write_text('MP_SYNC_ECWID_ENABLED=true\n')
            mp_repo = t / 'mp'
            (mp_repo / 'n8n' / 'workflows').mkdir(parents=True)
            (mp_repo / 'n8n' / 'workflows' / 'ecwid.json').write_text(
                json.dumps({'active': True, 'nodes': [{'url': 'https://app.ecwid.com/api/v3/1'}]})
            )
            archive = t / 'archive'
            archive.mkdir()
            for fname in audit.REQUIRED_ARCHIVE_FILES:
                (archive / fname).write_text('[]\n')
            sums = '\n'.join(
                f"{hashlib.sha256((archive / f).read_bytes()).hexdigest()}  {f}"
                for f in audit.REQUIRED_ARCHIVE_FILES
            ) + '\n'
            (archive / 'SHA256SUMS').write_text(sums)

            # Initially NOT_READY: writer enabled, workflow active, attestations missing
            rep1 = audit.evaluate_gates(env_path=env_path, mp_repo=mp_repo, archive_dir=archive)
            self.assertEqual(rep1['decision'], 'NOT_READY')
            self.assertIn('ecwid_writer_flag_disabled', rep1['blockers'])
            self.assertIn('n8n_ecwid_writers_inactive', rep1['blockers'])
            self.assertIn('clover_continuity_confirmed', rep1['blockers'])

            # Tampered archive fails checksum gate
            (archive / 'ecwid-orders.json').write_text('[1]\n')
            rep_tamper = audit.evaluate_gates(env_path=env_path, mp_repo=mp_repo, archive_dir=archive)
            self.assertIn('final_ecwid_archive_verified', rep_tamper['blockers'])
            (archive / 'ecwid-orders.json').write_text('[]\n')

            # Satisfy all gates -> READY
            env_path.write_text('MP_SYNC_ECWID_ENABLED=false\n')
            (mp_repo / 'n8n' / 'workflows' / 'ecwid.json').write_text(
                json.dumps({'active': False, 'nodes': [{'url': 'https://app.ecwid.com/api/v3/1'}]})
            )
            att = {k: {'approved': True, 'reference': f'REF-{k}', 'verified_at': '2026-12-16T00:00:00Z'}
                   for k, _ in audit.OPERATOR_ATTESTATION_GATES}
            att_path = t / 'attestations.json'
            att_path.write_text(json.dumps(att))
            rep_ok = audit.evaluate_gates(env_path=env_path, mp_repo=mp_repo,
                                          archive_dir=archive, attestations_path=att_path)
            self.assertEqual(rep_ok['decision'], 'READY')
            self.assertEqual(rep_ok['blockers'], [])


if __name__ == '__main__':
    unittest.main()
