"""Session continuation and history search (#344) against a scripted Omnigent API."""
import io
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import agentworks_omnigent as omni  # noqa: E402


class Fake:
    def __init__(self, routes):
        self.routes, self.calls = routes, []

    def __call__(self, request, timeout):
        path = request.full_url.split("/v1", 1)[1].split("?")[0]
        self.calls.append((request.get_method(), path, request.data and json.loads(request.data)))
        return io.BytesIO(json.dumps(self.routes[(request.get_method(), path)]).encode())


def api(routes):
    fake = Fake(routes)
    return omni.Api("http://127.0.0.1:1", opener=fake), fake


class OmnigentTests(unittest.TestCase):
    def routes(self, status="idle", busy=False):
        return {("GET", "/sessions/sess1"): {"status": status, "title": "t"},
                ("GET", "/sessions/sess1/child_sessions"): {"data": [{"busy": busy}]},
                ("POST", "/sessions/sess1/events"): {"queued": False},
                ("POST", "/sessions/sess1/fork"): {"id": "fork1"},
                ("POST", "/hosts/h1/runners"): {}}

    def test_a_busy_session_or_child_is_never_stopped(self):
        for routes in (self.routes(status="running"), self.routes(busy=True)):
            client, fake = api(routes)
            with self.assertRaisesRegex(omni.OmnigentError, "not quiet"):
                omni.continue_session(client, "sess1", apply=True)
            self.assertFalse([c for c in fake.calls if c[0] == "POST"])

    def test_continue_stops_forks_and_launches_in_that_order(self):
        client, fake = api(self.routes())
        self.assertTrue(omni.continue_session(client, "sess1")["dry_run"])
        out = omni.continue_session(client, "sess1", host_id="h1", workspace="/w", apply=True)
        self.assertEqual((out["continuation"], out["launched"], out["files_copied"]), ("fork1", True, False))
        self.assertEqual([c[1] for c in fake.calls if c[0] == "POST"],
                         ["/sessions/sess1/events", "/sessions/sess1/fork", "/hosts/h1/runners"])

    def test_search_is_bounded_redacted_and_refuses_trivial_queries(self):
        secret = "ghp_" + "a" * 36
        items = [{"type": "message", "id": f"i{n}", "role": "user",
                  "content": [{"text": f"zebrafinch {n} {secret} " + "x" * 500}]} for n in range(5)]
        client, _ = api({("GET", "/sessions"): {"data": [{"id": "sess1", "title": "t"}]},
                         ("GET", "/sessions/sess1/items"): {"data": items, "has_more": False}})
        out = omni.search(client, "zebrafinch", budget=900, width=400)
        self.assertLessEqual(out["characters"], 900)
        self.assertTrue(out["truncated"])
        self.assertNotIn(secret, json.dumps(out))
        with self.assertRaises(omni.OmnigentError):
            omni.search(client, "a")

    def test_a_token_is_not_sent_in_clear_text_to_another_machine(self):
        with self.assertRaises(omni.OmnigentError):
            omni.Api("http://omnigent.example", "t")


if __name__ == "__main__":
    unittest.main()
