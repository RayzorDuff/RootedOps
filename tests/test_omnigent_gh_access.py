"""Offline tests for the operator lease helper."""
import datetime as dt
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

p = Path(__file__).resolve().parent / "omnigent_gh_access.py"
if not p.exists():
    p = Path(__file__).resolve().parents[1] / "scripts/omnigent_gh_access.py"
spec = importlib.util.spec_from_file_location("gh_access", p)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


class ScopeTests(unittest.TestCase):
    def test_repos(self):
        self.assertEqual(m.parse_repos(["RayzorDuff/RootedOps=123"]), {"rayzorduff/rootedops": 123})
        for bad in [[], ["other/RootedOps=123"], ["RayzorDuff/a=1", "RayzorDuff/b=1"],
                    ["RayzorDuff/a=1", "RayzorDuff/A=2"], ["RayzorDuff/a=0"]]:
            with self.subTest(bad=bad), self.assertRaises(m.Refused):
                m.parse_repos(bad)

    def test_scope(self):
        expected = {"rayzorduff/rootedops": 123}
        response = {"permissions": m.READ.copy(), "expires_at":
                    (dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=59)).isoformat()}
        listing = {"total_count": 1, "repositories": [{"full_name": "RayzorDuff/RootedOps", "id": 123}]}
        with patch.object(m, "api", return_value=listing):
            self.assertGreater(m.verify_scope("synthetic", m.READ, expected, response), 0)
            response["permissions"]["issues"] = "write"
            with self.assertRaises(m.Refused):
                m.verify_scope("synthetic", m.READ, expected, response)
            response["permissions"]["issues"] = "read"
            listing["repositories"][0]["id"] = 456
            with self.assertRaises(m.Refused):
                m.verify_scope("synthetic", m.READ, expected, response)
            listing["repositories"][0]["id"] = 123
            listing["total_count"] = 2
            with self.assertRaises(m.Refused):
                m.verify_scope("synthetic", m.READ, expected, response)

    def test_expiry(self):
        response = {"permissions": m.READ, "expires_at": "2000-01-01T00:00:00Z"}
        with patch.object(m, "api", return_value={"total_count": 1, "repositories": [
                {"full_name": "RayzorDuff/RootedOps", "id": 123}]}), self.assertRaises(m.Refused):
            m.verify_scope("synthetic", m.READ, {"rayzorduff/rootedops": 123}, response)

    def test_redirect_refused(self):
        with self.assertRaises(m.Refused):
            m.NoRedirect().redirect_request(None, None, None, None, None, None)

    def test_non_root_refused(self):
        with patch.object(m.os, "geteuid", return_value=1000), self.assertRaises(m.Refused):
            m.grant(None)


if __name__ == "__main__":
    unittest.main()
