import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "integrations/orgworks/broker"))
import credential_broker
from credential_broker import BrokerError, MailFlowMachine


class MailFlowMachineTests(unittest.TestCase):
    def setUp(self):
        self.client = MailFlowMachine("https://localhost", "mfam_fixture")
        self.client.opener = Mock()
        self.id = str(uuid4())
        self.job = {"id": str(uuid4()), "request_id": str(uuid4()), "action": "issue",
                    "mailbox": "fixture@example.invalid"}
        self.binding = {"operation": self.job["id"], "request_id": self.job["request_id"],
                        "mailbox": self.job["mailbox"], "target": {"userId": str(uuid4())}}

    def response(self, status):
        return io.BytesIO(json.dumps({"id": self.id, "email_address": self.job["mailbox"],
                                      "status": status}).encode())

    def test_create_uses_exact_key_then_reads_current_state(self):
        self.client.opener.open.side_effect = [self.response("pending"), self.response("pending")]
        self.assertEqual(self.client.deliver(self.job, self.binding, "private"), (self.id, "pending"))
        sent, followup = [entry.args[0] for entry in self.client.opener.open.call_args_list]
        self.assertEqual(sent.get_method(), "POST")
        self.assertEqual(sent.get_header("Idempotency-key"), self.job["id"])
        self.assertEqual(json.loads(sent.data)["target"], self.binding["target"])
        self.assertEqual(followup.get_method(), "GET")
        self.assertTrue(followup.full_url.endswith("/" + self.id))

    def test_replayed_create_cannot_confirm_revoked_assignment(self):
        self.client.opener.open.side_effect = [self.response("attached"), self.response("revoked")]
        with self.assertRaisesRegex(BrokerError, "unverified_assignment_state"):
            self.client.deliver(self.job, self.binding, "private")

    def test_revocation_checks_assignment_address_before_mutation(self):
        self.job["action"] = "revoke"
        self.binding["assignment_id"] = self.id
        self.client.opener.open.return_value = io.BytesIO(json.dumps({
            "id": self.id, "email_address": "unrelated@example.invalid", "status": "attached",
        }).encode())
        with self.assertRaisesRegex(BrokerError, "unverified_assignment"):
            self.client.deliver(self.job, self.binding, None)
        self.assertEqual(self.client.opener.open.call_count, 1)
        self.assertEqual(self.client.opener.open.call_args.args[0].get_method(), "GET")

    def test_wrong_request_rejected_before_transport(self):
        self.binding["request_id"] = str(uuid4())
        with self.assertRaisesRegex(BrokerError, "binding_conflict"):
            self.client.deliver(self.job, self.binding, "private")
        self.client.opener.open.assert_not_called()


class MailFlowCommandTests(unittest.TestCase):
    """The installed command must honor both documented MailFlow modes."""

    def dispatch(self, mode, document):
        with tempfile.TemporaryDirectory() as directory:
            def private(name, value):
                path = Path(directory) / name
                with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT, 0o600), "w") as target:
                    target.write(value)
                return str(path)

            config = private("config", json.dumps({
                "organization": "dank", "destination_origin": "https://localhost",
                "database_file": private("dsn", "unused"),
                "destination_token_file": private("token", "mfam_fixture"),
                mode: private("document", json.dumps(document))}))
            with patch.object(sys, "argv", ["broker", config, str(uuid4())]), \
                    patch.object(credential_broker.psycopg, "connect", return_value=MagicMock()), \
                    patch.object(credential_broker, "run") as generic, \
                    patch.object(credential_broker, "run_mailflow", return_value={"state": "awaiting_admin"}) as machine, \
                    patch("sys.stdout", new_callable=io.StringIO) as output:
                self.assertEqual(credential_broker.main(), 0)
            generic.assert_not_called()
            self.assertEqual(json.loads(output.getvalue())["state"], "awaiting_admin")
            return machine.call_args.args[4], machine.call_args.kwargs["policy"]

    def test_policy_mode_reaches_the_machine_api(self):
        policy = {"issuer": "https://identity.invalid", "provider_id": str(uuid4()), "configuration": {}}
        self.assertEqual(self.dispatch("mailflow_policy_file", policy), (None, policy))

    def test_binding_mode_reaches_the_machine_api(self):
        binding = {"operation": "fixture"}
        self.assertEqual(self.dispatch("mailflow_binding_file", binding), (binding, None))


if __name__ == "__main__":
    unittest.main()
