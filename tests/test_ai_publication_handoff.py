"""Offline publication handoff: verify a copied delivery before anything is imported (#216, #344)."""
import hashlib
import importlib.util
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("ai_publication_handoff", ROOT / "scripts/ai_publication_handoff.py")
handoff = importlib.util.module_from_spec(spec)
spec.loader.exec_module(handoff)


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@localhost", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


class HandoffTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        worker, self.recipient, self.delivery = root / "worker", root / "recipient", root / "delivery"
        subprocess.run(["git", "init", "-q", "-b", "main", str(worker)], check=True)
        (worker / "a").write_text("1\n")
        git(worker, "add", "-A")
        git(worker, "commit", "-qm", "base")
        self.base = git(worker, "rev-parse", "HEAD")
        subprocess.run(["git", "clone", "-q", str(worker), str(self.recipient)], check=True)
        git(worker, "checkout", "-qb", "feature/x")
        (worker / "a").write_text("2\n")
        git(worker, "commit", "-qam", "work")
        self.head = git(worker, "rev-parse", "HEAD")
        self.delivery.mkdir()
        git(worker, "bundle", "create", str(self.delivery / "work.bundle"), "feature/x", "^" + self.base)
        self.seal()

    def seal(self):
        lines = [f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}"
                 for p in self.delivery.iterdir() if p.name != "SHA256SUMS"]
        (self.delivery / "SHA256SUMS").write_text("\n".join(lines) + "\n")

    def receive(self, **kw):
        args = dict(bundle="work.bundle", branch="feature/x", base=self.base, head=self.head)
        args.update(kw)
        return handoff.receive(self.delivery, self.recipient, **args)

    def test_verifying_changes_nothing_and_importing_only_adds_a_review_ref(self):
        before = git(self.recipient, "for-each-ref")
        self.assertEqual(self.receive()["status"], "verified_package")
        self.assertEqual(git(self.recipient, "for-each-ref"), before)
        out = self.receive(apply=True)
        self.assertEqual(git(self.recipient, "rev-parse", out["review_ref"]), self.head)
        self.assertEqual(git(self.recipient, "rev-parse", "HEAD"), self.base)

    def test_tampered_unlisted_or_unexpected_deliveries_are_refused(self):
        for bad in ({"head": self.base}, {"branch": "main"}, {"base": "abc"}, {"bundle": "other.bundle"}):
            with self.assertRaises(ValueError):
                self.receive(**bad)
        (self.delivery / "extra").write_text("x")
        with self.assertRaisesRegex(ValueError, "unlisted"):
            self.receive()
        self.seal()
        (self.delivery / "extra").write_text("changed")
        with self.assertRaisesRegex(ValueError, "checksum"):
            self.receive()


if __name__ == "__main__":
    unittest.main()
