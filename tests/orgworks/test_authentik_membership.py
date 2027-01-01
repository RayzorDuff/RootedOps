import unittest
from unittest.mock import patch

from authentik_membership import AuthentikMembership, ReconciliationRequired


class MembershipTest(unittest.TestCase):
    def setUp(self):
        self.group = "78000000-0000-4000-8000-000000000001"
        self.path = f"/api/v3/core/groups/{self.group}/"
        self.adapter = AuthentikMembership("https://auth.test.invalid", "synthetic",
                                          {("psyche", "employee"): self.group})

    def result(self, *users):
        return {"pk": self.group, "users": list(users), "is_superuser": False}

    def test_approved_group_only_with_read_after_write(self):
        with patch.object(self.adapter, "_call", side_effect=[self.result(8), None, self.result(8, 4)]) as api:
            self.assertTrue(self.adapter.reconcile("psyche", "employee", 4, True)["active"])
        self.assertEqual([c.args for c in api.call_args_list],
                         [(self.path,), (self.path + "add_user/", {"pk": 4}), (self.path,)])
        with self.assertRaises(KeyError):
            self.adapter.reconcile("psyche", "board_director", 4, True)

    def test_lost_response_is_reconciled_before_another_write(self):
        with patch.object(self.adapter, "_call", side_effect=[self.result(), ReconciliationRequired()]):
            with self.assertRaises(ReconciliationRequired):
                self.adapter.reconcile("psyche", "employee", 4, True)
        with patch.object(self.adapter, "_call", return_value=self.result(4)) as api:
            self.adapter.reconcile("psyche", "employee", 4, True)
        api.assert_called_once_with(self.path)

    def test_offboarding_removes_only_the_selected_group(self):
        with patch.object(self.adapter, "_call", side_effect=[self.result(8, 4), None, self.result(8)]) as api:
            self.assertFalse(self.adapter.reconcile("psyche", "employee", 4, False)["active"])
        self.assertEqual(api.call_args_list[1].args, (self.path + "remove_user/", {"pk": 4}))

    def test_rejects_superuser_group(self):
        managed = self.result()
        managed["is_superuser"] = True
        with patch.object(self.adapter, "_call", return_value=managed) as api:
            with self.assertRaises(ReconciliationRequired):
                self.adapter.reconcile("psyche", "employee", 4, True)
        api.assert_called_once_with(self.path)
