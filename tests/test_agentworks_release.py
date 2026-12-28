"""AgentWorks release identity (#344)."""
import importlib.util
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("agentworks_release", ROOT / "scripts" / "agentworks_release.py")
rel = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rel)

COPIED = (rel.VERSION_FILE, rel.COMPATIBILITY, rel.CHANGELOG, rel.NOTES.format(version=rel.version()),
          ".env.example", "scripts/install_omnigent_host.sh", *rel.ARTIFACTS)


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name).resolve() / "repo"
        for name in COPIED:
            (self.repo / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, self.repo / name)
        for args in (["init", "-q"], ["add", "-A"],
                     ["-c", "user.name=t", "-c", "user.email=t@localhost", "commit", "-qm", "r"]):
            subprocess.run(["git", "-C", str(self.repo), *args], check=True)

    def test_this_checkout_is_consistent(self):
        self.assertEqual(rel.problems(ROOT), [])

    def test_manifest_names_the_exact_commit_and_refuses_a_dirty_checkout(self):
        out = rel.manifest(self.repo)
        head = subprocess.run(["git", "-C", str(self.repo), "rev-parse", "HEAD"], capture_output=True,
                              text=True, check=True).stdout.strip()
        self.assertEqual((out["version"], out["revision"]), (rel.version(), head))
        self.assertEqual(set(out["artifacts"]), set(rel.ARTIFACTS))
        (self.repo / "untracked").write_text("x")
        with self.assertRaisesRegex(rel.ReleaseError, "uncommitted"):
            rel.manifest(self.repo)

    def test_drift_between_pins_and_code_is_reported(self):
        launcher = self.repo / "scripts/omnigent_github_host.py"
        launcher.write_text(launcher.read_text().replace('SUPPORTED = ("0.24.0",)', 'SUPPORTED = ("0.25.0",)'))
        self.assertIn("host launcher", " ".join(rel.problems(self.repo)))
        (self.repo / rel.VERSION_FILE).write_text("0.9.0\n")
        self.assertIn("no section for 0.9.0", " ".join(rel.problems(self.repo)))

    def test_installed_stamp_identifies_source_or_says_unknown(self):
        target = self.repo.parent / "installed"
        target.mkdir()
        self.assertIsNone(rel.installed(target))
        self.assertEqual(rel.stamp(target, self.repo), rel.identity(self.repo))
        self.assertEqual(rel.installed(target)["version"], rel.version())
        self.assertEqual(rel.stamp(target, self.repo.parent / "installed")["revision"], "unknown")

    def test_broker_installer_stamps_what_it_installs(self):
        dest = self.repo.parent / "dest"
        dest.mkdir()
        subprocess.run(["bash", str(ROOT / "scripts/install_omnigent_github_broker.sh")], check=True,
                       env={"PATH": "/usr/bin:/bin", "DESTDIR": str(dest)}, capture_output=True)
        found = rel.installed(dest / "usr/local/libexec/rootedops-github")
        self.assertEqual(found["revision"], rel.identity(ROOT)["revision"])


if __name__ == "__main__":
    unittest.main()
