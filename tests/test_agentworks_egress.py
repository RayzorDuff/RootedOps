"""The worker egress gate (#335): deny by default, and never a private address."""
import asyncio
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import agentworks_egress_proxy as proxy  # noqa: E402


class EgressTests(unittest.TestCase):
    def test_shipped_allowlist_admits_only_exact_names_and_ports(self):
        entries = proxy.load_allowlist(ROOT / "config/agentworks/egress-allowlist.txt")
        self.assertTrue(proxy.allowed(entries, "GitHub.com.", 443))
        for host, port in (("github.com", 22), ("evil-github.com", 443), ("github.com.example", 443),
                           ("openrouter.ai", 443), ("api.openai.com", 443)):
            self.assertFalse(proxy.allowed(entries, host, port), (host, port))

    def test_wildcard_matches_subdomains_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "list"
            path.write_text("*.example.com:443\n")
            entries = proxy.load_allowlist(path)
        self.assertTrue(proxy.allowed(entries, "a.example.com", 443))
        self.assertFalse(proxy.allowed(entries, "example.com", 443))

    def test_an_allowed_name_that_resolves_inward_is_refused(self):
        def resolver(*addresses):
            async def resolve(host, port, **kw):
                return [(2, 1, 6, "", (a, port)) for a in addresses]
            return resolve

        for addresses in (("10.0.0.1",), ("127.0.0.1",), ("169.254.169.254",), ("140.82.112.3", "172.17.0.1")):
            self.assertIsNone(asyncio.run(proxy.public_address("github.com", 443, resolver(*addresses))), addresses)
        self.assertEqual(asyncio.run(proxy.public_address("github.com", 443, resolver("140.82.112.3"))),
                         "140.82.112.3")


if __name__ == "__main__":
    unittest.main()
