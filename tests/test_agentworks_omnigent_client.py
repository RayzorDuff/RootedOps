"""The Omnigent API client identifies itself (#208): a proxy may refuse urllib's default name."""

import io
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import agentworks_omnigent as omni  # noqa: E402


class ClientTest(unittest.TestCase):
    def test_every_request_names_the_client_and_carries_only_the_callers_token(self):
        seen = []

        def opener(request, timeout):
            seen.append(request)
            return io.BytesIO(b"{}")

        api = omni.Api("https://omnigent.invalid", "token", opener=opener)
        api.call("GET", "/sessions", query={"project": "RootedOps"})
        api.call("POST", "/sessions", {})
        for request in seen:
            self.assertEqual(request.get_header("User-agent"), "rootedops-agentworks")
            self.assertEqual(request.get_header("Authorization"), "Bearer token")
        self.assertEqual(seen[0].full_url, "https://omnigent.invalid/v1/sessions?project=RootedOps")


if __name__ == "__main__":
    unittest.main()
