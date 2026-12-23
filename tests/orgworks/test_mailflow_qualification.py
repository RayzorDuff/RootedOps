import tempfile
import unittest
from pathlib import Path

from mailflow_qualification import HISTORICAL, REVISION, check, write

NEW = ("sha256:" + "1" * 64, "sha256:" + "2" * 64)


class QualificationTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.receipt = Path(directory.name) / "receipt.json"

    def record(self):
        write(self.receipt, REVISION, *NEW, "node@x", "caddy@y", "baseline@z")

    def test_historical_pair_needs_no_receipt(self):
        self.assertEqual(check(REVISION, HISTORICAL["backend"], HISTORICAL["frontend"]), "historical")

    def test_local_pair_requires_matching_private_receipt(self):
        self.assertIsNone(check(REVISION, *NEW, self.receipt))
        self.record()
        self.assertEqual(check(REVISION, *NEW, self.receipt), "local-build")
        self.receipt.chmod(0o644)
        self.assertIsNone(check(REVISION, *NEW, self.receipt))

    def test_mixed_pairs_and_other_revisions_are_rejected(self):
        self.record()
        self.assertIsNone(check(REVISION, HISTORICAL["backend"], NEW[1], self.receipt))
        self.assertIsNone(check(REVISION, NEW[0], HISTORICAL["frontend"], self.receipt))
        self.assertIsNone(check("0" * 40, *NEW, self.receipt))

    def test_write_rejects_unreviewed_revision(self):
        with self.assertRaises(ValueError):
            write(self.receipt, "0" * 40, *NEW, "n", "f", "b")


if __name__ == "__main__":
    unittest.main()
