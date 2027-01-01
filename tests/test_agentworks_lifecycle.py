"""#368 AgentWorks 0.1.4: host admission, deletion revoking access, abandoned launches and automation requests.

Offline. The broker and the server's lifecycle code are real; GitHub, the identity provider and Omnigent's
conversation store are stand-ins. ``tests/omnigent_launch_acceptance.py`` runs the same against a real server.
"""

import asyncio
import importlib.util
from pathlib import Path
import sys
import tempfile
import types
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "docker/omnigent/enforcement"))
import rootedops_admission as admission  # noqa: E402
import rootedops_lifecycle as lifecycle  # noqa: E402

_spec = importlib.util.spec_from_file_location("launch_fixtures", ROOT / "tests/test_omnigent_launch.py")
fx = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fx)
ONE, HOST_ID, Refused = fx.ONE, fx.HOST_ID, fx.Refused


class AdmissionTests(unittest.TestCase):
    def test_only_a_harness_the_host_reports_ready_is_admitted(self):
        ready = {"claude-native": "needs-auth", "codex-native": True, "pi": False}
        self.assertIsNone(admission.refusal("codex-native", ready))
        self.assertIn("not signed in", admission.refusal("claude-native", ready))
        for harness, readiness in (("pi", ready), ("absent", ready), ("codex-native", None), ("codex-native", {}),
                                   (None, ready), ("auto", ready)):
            self.assertTrue(admission.refusal(harness, readiness), (harness, readiness))

    def test_only_managed_workspaces_are_gated(self):
        self.assertTrue(admission.is_managed("/home/a/omnigent-workspaces/managed/ui-1/One"))
        for other in ("/home/a/GitHub/One", "/home/a/agentworks-chat", None, ""):
            self.assertFalse(admission.is_managed(other))


class Store:
    """The two store calls the lifecycle uses, plus deletion of a session and its sub-agents."""

    def __init__(self, parents):
        self.parents, self.broken = dict(parents), False

    async def delete_conversation(self, session_id):
        if self.broken:
            raise RuntimeError("database unavailable")
        if session_id not in self.parents:
            return False
        doomed = [session_id]
        for found in doomed:  # as the real store does: the whole subtree, in one call
            doomed += [c for c, p in self.parents.items() if p == found]
        for found in doomed:
            del self.parents[found]
        return True

    def get_conversation(self, session_id):
        return session_id if session_id in self.parents else None

    def list_conversations(self, *, parent_conversation_id, **_):
        return types.SimpleNamespace(data=[types.SimpleNamespace(id=c) for c, p in self.parents.items()
                                           if p == parent_conversation_id])


class Socket:
    """The launcher socket in front of a real broker, which can be unavailable."""

    def __init__(self, broker):
        self.broker, self.down, self.asked = broker, False, []

    def __call__(self, op, args):
        self.asked.append(op)
        if self.down:
            raise ConnectionRefusedError("broker down")
        try:
            return {"ok": True, "result": self.broker.launch({"op": op, "args": args})}
        except Refused as exc:
            return {"ok": False, "error": str(exc)}


class LifecycleTests(fx.LaunchMixin, fx.fx.Base):
    def setUp(self):
        super().setUp()
        self.now = None
        self.broker = self.make()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.state = Path(temporary.name)
        self.store = Store({"conv_root": None, "conv_child": "conv_root", "conv_other": None})
        self.socket = Socket(self.broker)
        self.outbox = lifecycle.Outbox(self.state)
        self.watch = lifecycle.Lifecycle(self.store, self.outbox, self.socket, backoff=(0,))
        self.watch.wrap()

    def assigned(self, session=None):
        result = self.approve(self.preview())
        held, token = result["assignment"], result["bind_token"]
        if session:
            self.launch("bind", id=held["id"], bind_token=token, session_id=session)
        return held, token

    def credential(self, held, session):
        self.cwd, self.env = held["workspace"] + "/One", {"OMNIGENT_SESSION_ID": session}
        return self.broker.handle(next(iter(self.broker.workers)), 1, {"op": "credential", "args": {}})

    def run_deletion(self, session):
        async def delete():
            done = await self.store.delete_conversation(session)
            await asyncio.gather(*list(self.watch.tasks))
            return done
        return asyncio.run(delete())

    def test_deletion_revokes_that_assignment_and_no_other(self):
        gone, token = self.assigned("conv_root")
        kept, _ = self.assigned("conv_other")
        self.assertTrue(self.credential(gone, "conv_root")["token"])
        self.assertTrue(self.run_deletion("conv_root"))
        self.assertEqual(self.broker.assignment(gone["id"])["state"], "revoked")
        with self.assertRaisesRegex(Refused, "revoked"):
            self.credential(gone, "conv_root")
        with self.assertRaisesRegex(Refused, "not active"):
            self.launch("bind", id=gone["id"], bind_token=token, session_id="conv_root")
        self.assertTrue(self.credential(kept, "conv_other")["token"])
        self.assertEqual(self.outbox.pending(), [])
        # Repeating the report, or deleting a session that is gone, changes nothing.
        again = self.launch("session-ended", session_ids=["conv_root"])
        self.assertEqual([r["state"] for r in again["ended"]], ["revoked"])
        self.assertFalse(self.run_deletion("conv_root"))

    def test_a_sub_agents_access_ends_with_its_parent_and_a_deleted_session_is_never_bound(self):
        held, _ = self.assigned("conv_child")
        self.run_deletion("conv_root")
        self.assertEqual(self.broker.assignment(held["id"])["state"], "revoked")
        later, token = self.assigned()
        with self.assertRaisesRegex(Refused, "deleted"):
            self.launch("bind", id=later["id"], bind_token=token, session_id="conv_root")

    def test_an_outage_keeps_the_revocation_until_it_is_acknowledged(self):
        held, _ = self.assigned("conv_root")
        self.socket.down = True
        self.assertTrue(self.run_deletion("conv_root"))  # the deletion is not held hostage by the broker
        self.assertEqual([e["session_id"] for e in self.outbox.pending()], ["conv_root"])
        self.socket.down = False
        asyncio.run(self.watch.reconcile())
        self.assertEqual(self.broker.assignment(held["id"])["state"], "revoked")
        self.assertEqual(self.outbox.pending(), [])

    def test_a_crash_between_intent_and_deletion_is_settled_by_the_store(self):
        kept, _ = self.assigned("conv_other")
        self.outbox.put("conv_other", ["conv_other"], False)  # the server stopped before the rows were removed
        asyncio.run(self.watch.reconcile())
        self.assertEqual(self.broker.assignment(kept["id"])["state"], "active")
        self.assertEqual(self.outbox.pending(), [])
        self.outbox.put("conv_other", ["conv_other"], False)  # ... or just after
        del self.store.parents["conv_other"]
        asyncio.run(self.watch.reconcile())
        self.assertEqual(self.broker.assignment(kept["id"])["state"], "revoked")

    def test_a_failed_deletion_revokes_nothing(self):
        held, _ = self.assigned("conv_root")
        self.store.broken = True
        with self.assertRaises(RuntimeError):
            self.run_deletion("conv_root")
        self.store.broken = False
        asyncio.run(self.watch.reconcile())
        self.assertEqual(self.broker.assignment(held["id"])["state"], "active")

    def test_a_missing_session_is_reported_but_never_revoked_on_absence_alone(self):
        held, _ = self.assigned("conv_root")
        self.store.parents.clear()  # as after restoring an empty database
        asyncio.run(self.watch.reconcile())
        asyncio.run(self.watch.reconcile())
        listed = self.admin("list")["assignments"][0]
        self.assertEqual(listed["state"], "active")
        self.assertTrue(listed["session_missing_since"])
        recorded = self.broker.db.execute("SELECT COUNT(*) FROM audit WHERE event='session_missing'").fetchone()[0]
        self.assertEqual(recorded, 1)
        self.admin("end-session", session_id="conv_root")
        self.assertEqual(self.broker.assignment(held["id"])["state"], "revoked")

    def test_a_worker_cannot_report_another_sessions_end(self):
        held, _ = self.assigned("conv_root")
        worker = next(iter(self.broker.workers))
        for op in ("launch-session-ended", "launch-bound-sessions", "launch-orphans"):
            with self.assertRaisesRegex(Refused, "Only the Omnigent server"):
                self.broker.launch({"op": op, "args": {"session_ids": ["conv_root"]}}, uid=worker)
        self.assertEqual(self.broker.assignment(held["id"])["state"], "active")

    def test_a_fork_another_account_or_an_expired_lease_gets_nothing(self):
        held, _ = self.assigned("conv_root")
        with self.assertRaisesRegex(Refused, "another session"):
            self.credential(held, "conv_fork")  # same folder, new session: nothing is inherited
        with self.assertRaisesRegex(Refused, "No assignment"):
            self.cwd, self.env = held["workspace"], {"OMNIGENT_SESSION_ID": "conv_root"}
            other = [uid for uid, name in self.broker.workers.items() if name == "ai-dank"][0]
            self.broker.handle(other, 1, {"op": "credential", "args": {}})
        real = self.broker.clock
        self.broker.clock = lambda: real() + 13 * 3600
        with self.assertRaisesRegex(Refused, "expired"):
            self.credential(held, "conv_root")

    def test_a_launch_that_never_got_a_session_loses_its_access(self):
        abandoned, _ = self.assigned()
        bound, _ = self.assigned("conv_root")
        real = self.broker.clock
        self.broker.clock = lambda: real() + 1900
        self.broker.expire()
        self.assertEqual(self.broker.assignment(abandoned["id"])["state"], "revoked")
        self.assertEqual(self.broker.assignment(bound["id"])["state"], "active")

    def test_an_unconfirmed_token_revocation_is_reported_and_retried(self):
        held, _ = self.assigned("conv_root")
        token = self.credential(held, "conv_root")["token"]
        real_api, failing = self.broker.api, [True]

        def api(path, secret, method="GET", payload=None):
            if method == "DELETE" and failing[0]:
                raise Refused("GitHub API failed: HTTP 502")
            return real_api(path, secret, method, payload)

        self.broker.api = api
        receipt = self.launch("session-ended", session_ids=["conv_root"])["ended"][0]
        self.assertEqual(receipt["unconfirmed_revocations"], 1)
        with self.assertRaisesRegex(Refused, "revoked"):  # issuance stops even though GitHub did not answer
            self.credential(held, "conv_root")
        failing[0] = False
        self.broker.retry_at = 0
        self.broker.expire()
        self.assertEqual(self.broker.unrevoked, [])
        self.assertNotIn(token, self.gh.tokens)


class RequestTests(fx.LaunchMixin, fx.fx.Base):
    def setUp(self):
        super().setUp()
        self.broker = self.make()
        self.broker.launcher.templates = {"issues": {"host_id": HOST_ID, "repositories": {ONE: ["read"]},
                                                     "primary": ONE, "hours": 1, "max_open": 1}}

    def ask(self, issue=7, template="issues", repository=ONE):
        return self.launch("request", template=template, repository=repository, issue=issue)

    def grant(self, request, repositories=None):
        pending = self.launch("plan", host_id=HOST_ID, request=request, repositories=repositories, primary=ONE)
        if pending["plan"]["action"] == "authorize":
            self.approve(pending)
            pending = self.launch("plan", host_id=HOST_ID, request=request)
        return self.approve(pending)

    def test_a_request_grants_nothing_and_repeats_are_one_request(self):
        first = self.ask()
        self.assertEqual(first, self.ask())
        self.assertEqual(first["status"], "awaiting-approval")
        listed = self.admin("list")
        self.assertEqual((listed["repositories"], listed["assignments"]), ({}, []))

    def test_templates_holds_and_quota_are_enforced(self):
        for args in ({"template": "other"}, {"repository": fx.fx.TWO}, {"issue": 0}, {"issue": "7"}):
            with self.assertRaises(Refused):
                self.ask(**args)
        self.admin("hold-launches", reason="synthetic maintenance")
        with self.assertRaisesRegex(Refused, "maintenance"):
            self.ask()
        self.admin("resume-launches")
        self.ask(7)
        with self.assertRaisesRegex(Refused, "as many"):
            self.ask(8)

    def test_approval_grants_the_template_whatever_the_caller_names_and_only_once(self):
        request = self.ask()["id"]
        held = self.grant(request, repositories={ONE: ["develop", "workflows"]})["assignment"]
        self.assertEqual(held["repositories"], {ONE: ["read"]})
        self.assertEqual(held["task"], f"{ONE}#7")
        self.assertEqual(self.launch("request-status", request=request)["status"], "active")
        with self.assertRaisesRegex(Refused, "active"):
            self.launch("plan", host_id=HOST_ID, request=request)
        self.admin("revoke", id=held["id"])
        self.assertEqual(self.ask()["status"], "ended")  # a late duplicate event does not start it again
        self.assertEqual(self.ask(8)["status"], "awaiting-approval")
        self.admin("clear-request", request=request)
        self.assertEqual([r["issue"] for r in self.admin("requests")["requests"]], [8])


if __name__ == "__main__":
    unittest.main()
