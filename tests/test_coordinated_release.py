"""Historical compatibility must survive future versions, unlike candidate checks."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]

class CoordinationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.repo = Path(cls.tmp.name) / 'RootedOps'
        subprocess.run(['git', 'clone', '--quiet', '--shared', str(ROOT), str(cls.repo)], check=True)
        for path in ('scripts/validate_coordinated_release.py', 'scripts/write_coordinated_release_receipt.py'):
            shutil.copy2(ROOT / path, cls.repo / path)
        shutil.copytree(ROOT / 'releases/archive/coordinated', cls.repo / 'releases/archive/coordinated', dirs_exist_ok=True)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_validator(self, *args):
        return subprocess.run(['python3', str(self.repo / 'scripts/validate_coordinated_release.py'), *map(str, args)], capture_output=True, text=True)

    def test_history_ignores_future_working_version_and_artifacts(self):
        version = self.repo / 'VERSION'
        manifest = json.loads((self.repo / 'releases/archive/coordinated/2026.12/manifest.json').read_text())
        entry = next(e for e in manifest['erp_components'] if e['repository'] == 'RootedOps')
        artifact = self.repo / entry['path']
        old_version, old_artifact = version.read_bytes(), artifact.read_bytes()
        try:
            version.write_text('9.8.7\n')
            artifact.write_text('future implementation\n')
            result = self.run_validator()
            self.assertEqual(result.returncode, 0, result.stderr)
        finally:
            version.write_bytes(old_version)
            artifact.write_bytes(old_artifact)

    def test_current_published_coordination_allows_development_but_preserves_manifest(self):
        version = self.repo / 'VERSION'
        original_version = version.read_bytes()
        manifest = self.repo / 'releases/v1.7.0/coordination.json'
        original_manifest = manifest.read_bytes()
        runtime = self.repo / 'backup/backup-stack.sh'
        original_runtime = runtime.read_bytes()
        try:
            version.write_text('1.7.0\n')
            runtime.write_bytes(original_runtime + b'\n# post-release development\n')
            result = self.run_validator('--current')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('Published coordination preserved', result.stdout)
            manifest.write_bytes(original_manifest + b'\n')
            self.assertNotEqual(self.run_validator('--current').returncode, 0)
            manifest.unlink()
            self.assertNotEqual(self.run_validator('--current').returncode, 0)
        finally:
            version.write_bytes(original_version)
            manifest.write_bytes(original_manifest)
            runtime.write_bytes(original_runtime)

    def test_current_unpublished_coordination_remains_strict(self):
        version = self.repo / 'VERSION'
        original = version.read_bytes()
        candidate = self.repo / 'releases/v9.8.7/coordination.json'
        candidate.parent.mkdir(parents=True, exist_ok=True)
        revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=self.repo, text=True).strip()
        path = 'backup/backup-stack.sh'
        data = (self.repo / path).read_bytes()
        digest = hashlib.sha256((path + '\0' + hashlib.sha256(data).hexdigest() + '\n').encode()).hexdigest()
        manifest = {'release': 'future', 'components': {'RootedOps': {
            'version': '9.8.7', 'proposed_tag': 'v9.8.7', 'accepted_base': revision}},
            'runtime_inventories': [{'repository': 'RootedOps', 'previous_commit': revision,
                'prefixes': [path], 'files': 1, 'sha256': digest}]}
        try:
            version.write_text('9.8.7\n')
            candidate.write_text(json.dumps(manifest))
            result = self.run_validator('--current')
            self.assertEqual(result.returncode, 0, result.stderr)
            (self.repo / path).write_bytes(data + b'\n# changed candidate\n')
            self.assertNotEqual(self.run_validator('--current').returncode, 0)
        finally:
            version.write_bytes(original)
            (self.repo / path).write_bytes(data)
            candidate.unlink()
            candidate.parent.rmdir()

    def test_candidate_uses_its_own_version_and_hashes(self):
        version = self.repo / 'VERSION'
        original = version.read_bytes()
        manifest = json.loads((self.repo / 'releases/archive/coordinated/2026.12/manifest.json').read_text())
        manifest['release'] = 'future'
        manifest['components']['RootedOps'].update(version='9.8.7', proposed_tag='v9.8.7')
        for section in ('artifacts', 'migrations', 'compatible_workflows', 'erp_components'):
            for e in manifest[section]:
                if e['repository'] == 'RootedOps':
                    e['sha256'] = hashlib.sha256((self.repo / e['path']).read_bytes()).hexdigest()
        candidate = self.repo / 'candidate.json'
        candidate.write_text(json.dumps(manifest))
        try:
            version.write_text('9.8.7\n')
            result = self.run_validator('--manifest', candidate)
            self.assertEqual(result.returncode, 0, result.stderr)
            manifest['erp_components'][0]['sha256'] = '0' * 64
            candidate.write_text(json.dumps(manifest))
            self.assertNotEqual(self.run_validator('--manifest', candidate).returncode, 0)
        finally:
            version.write_bytes(original)
            candidate.unlink()

    def test_documentation_candidate_needs_no_new_recovery_gate(self):
        version = (self.repo / 'VERSION').read_text().strip()
        manifest = {'release': 'documentation', 'components': {'RootedOps': {
            'version': version, 'proposed_tag': 'v' + version,
            'accepted_base': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=self.repo, text=True).strip()}},
            'new_release_migrations': []}
        candidate = self.repo / 'candidate.json'
        candidate.write_text(json.dumps(manifest))
        try:
            result = self.run_validator('--manifest', candidate)
            self.assertEqual(result.returncode, 0, result.stderr)
        finally:
            candidate.unlink()

    def test_runtime_inventory_detects_changed_bytes(self):
        revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=self.repo, text=True).strip()
        path = next(str(p.relative_to(self.repo)) for p in (self.repo / 'backup').rglob('*.sh'))
        data = (self.repo / path).read_bytes()
        digest = hashlib.sha256((path + '\0' + hashlib.sha256(data).hexdigest() + '\n').encode()).hexdigest()
        version = (self.repo / 'VERSION').read_text().strip()
        manifest = {'release': 'documentation', 'components': {'RootedOps': {
            'version': version, 'proposed_tag': 'v' + version, 'accepted_base': revision}},
            'runtime_inventories': [{'repository': 'RootedOps', 'previous_commit': revision,
                'prefixes': [path], 'files': 1, 'sha256': digest}]}
        candidate = self.repo / 'candidate.json'
        candidate.write_text(json.dumps(manifest))
        try:
            result = self.run_validator('--manifest', candidate)
            self.assertEqual(result.returncode, 0, result.stderr)
            (self.repo / path).write_bytes(data + b'changed runtime')
            self.assertNotEqual(self.run_validator('--manifest', candidate).returncode, 0)
        finally:
            (self.repo / path).write_bytes(data)
            candidate.unlink()

    def test_modified_archive_is_rejected(self):
        path = self.repo / 'releases/archive/coordinated/2026.12/REVIEW.md'
        original = path.read_bytes()
        try:
            path.write_bytes(original + b'\nchanged\n')
            self.assertNotEqual(self.run_validator().returncode, 0)
        finally:
            path.write_bytes(original)

    def test_new_receipt_hash_and_exclusive_output(self):
        with tempfile.TemporaryDirectory() as workspace:
            root = Path(workspace) / 'RootedOps'
            root.mkdir()
            def git(*args):
                return subprocess.check_output(['git', '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid', *args], cwd=root, text=True).strip()
            git('init', '--quiet')
            (root / 'VERSION').write_text('2.0.0\n')
            git('add', 'VERSION')
            git('commit', '--quiet', '-m', 'synthetic version')
            accepted = git('rev-parse', 'HEAD')
            packet = root / 'packet'
            packet.mkdir()
            raw = (json.dumps({'release': 'future', 'components': {'RootedOps': {
                'version': '2.0.0', 'accepted_base': accepted, 'proposed_tag': 'v2.0.0'}}}) + '\n').encode()
            (packet / 'manifest.json').write_bytes(raw)
            git('add', 'packet')
            git('commit', '--quiet', '-m', 'synthetic packet')
            git('tag', '-a', 'v2.0.0', '-m', 'synthetic tag')
            output = Path(workspace) / 'receipt.json'
            command = ['python3', str(self.repo / 'scripts/write_coordinated_release_receipt.py'),
                       '--workspace', workspace, '--manifest', 'packet/manifest.json', '--output', str(output)]
            result = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            receipt = output.read_bytes()
            self.assertEqual(json.loads(receipt)['manifest_sha256'], hashlib.sha256(raw).hexdigest())
            self.assertNotEqual(subprocess.run(command, capture_output=True).returncode, 0)
            self.assertEqual(output.read_bytes(), receipt)

    def test_published_receipt_cannot_be_regenerated(self):
        output = Path(self.tmp.name) / 'receipt.json'
        output.write_text('preserve existing output')
        result = subprocess.run(['python3', str(self.repo / 'scripts/write_coordinated_release_receipt.py'),
                                 '--workspace', self.tmp.name, '--manifest', 'releases/archive/coordinated/2026.12/manifest.json',
                                 '--output', str(output)], capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('must not be regenerated', result.stderr)
        self.assertEqual(output.read_text(), 'preserve existing output')

if __name__ == '__main__':
    unittest.main()
