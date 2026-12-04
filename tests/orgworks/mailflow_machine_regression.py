import io
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "integrations/orgworks/broker"))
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

if __name__ == "__main__":
    unittest.main()
