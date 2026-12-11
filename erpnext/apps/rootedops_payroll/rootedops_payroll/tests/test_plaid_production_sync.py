"""Comprehensive regression suite for protected, profile-aware Plaid sync."""

from __future__ import annotations

from copy import deepcopy
from datetime import date
import json
import threading
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch

from rootedops_payroll import hooks
from rootedops_payroll.api import plaid_sync as plaid_sync_api
from rootedops_payroll.services import plaid_sync as mod
from rootedops_payroll.services.plaid_client import PlaidClientError


class _FakeDoc:
    def __init__(self, store: "_FakeERPStore", doctype: str, data: dict):
        self._store = store
        self.doctype = doctype
        self._data = dict(data)
        self.name = self._data.get("name")

    def __getattr__(self, key):
        if key in self._data:
            return self._data[key]
        raise AttributeError(key)

    def __setattr__(self, key, value):
        if key in ("_store", "doctype", "_data", "name"):
            super().__setattr__(key, value)
            if key == "name":
                self._data["name"] = value
        else:
            self._data[key] = value

    def get(self, key, default=None):
        return self._data.get(key, default)

    def insert(self, ignore_permissions=False):
        if self.doctype == "Bank Transaction":
            if self._store.fail_on_insert_txid and self._data.get("transaction_id") == self._store.fail_on_insert_txid:
                raise RuntimeError("Simulated DB insert failure")
            txid = str(self._data.get("transaction_id") or "")
            if txid and any(
                str(r.get("transaction_id") or "").casefold() == txid.casefold()
                for r in self._store.bank_transactions.values()
            ):
                raise RuntimeError(f"Duplicate transaction_id under CI collation: {txid}")
            self._store._bt_seq += 1
            self.name = f"ACC-SINV-BT-{self._store._bt_seq:04d}"
            self._data.setdefault("docstatus", 0)
            self._data.setdefault("status", "Unreconciled")
            self._data.setdefault("allocated_amount", 0.0)
            self._data["date"] = str(self._data.get("date") or "")
            self._store.bank_transactions[self.name] = dict(self._data)
        elif self.doctype == mod.INTEGRATION_EVENT_DOCTYPE:
            self.name = self._data["source_key"]
            self._store.integration_events[self.name] = dict(self._data)
        else:
            raise AssertionError(f"Unexpected insert doctype: {self.doctype}")
        return self

    def submit(self):
        self._data["docstatus"] = 1
        self._store.bank_transactions[self.name] = dict(self._data)
        return self

    def save(self, ignore_permissions=False):
        if self.doctype == "Bank Transaction":
            self._store.bank_transactions[self.name] = dict(self._data)
        elif self.doctype == mod.INTEGRATION_EVENT_DOCTYPE:
            self._store.integration_events[self.name] = dict(self._data)
        return self

    def cancel(self):
        self._data["docstatus"] = 2
        self._data["status"] = "Cancelled"
        self._store.bank_transactions[self.name] = dict(self._data)
        return self


class _FakeERPStore:
    """In-memory transactional ERPNext store for deterministic Plaid sync tests."""

    def __init__(self):
        self.banks: dict[str, dict] = {}
        self.bank_accounts: dict[str, dict] = {}
        self.bank_transactions: dict[str, dict] = {}
        self.bt_payments: dict[str, int] = {}
        self.integration_events: dict[str, dict] = {}
        self.tags: list[tuple[str, str, str]] = []
        self.passwords: dict[tuple[str, str, str], str] = {}
        self.plaid_settings: dict[str, int] = {"enabled": 1, "automatic_sync": 1}
        self._bt_seq = 0
        self.fail_on_insert_txid: str | None = None
        self.db_lock_Busy = False
        self._held_db_locks: set[str] = set()
        self._snapshot = None
        self.commit_count = 0
        self.rollback_count = 0
        self._capture_snapshot()

    def _capture_snapshot(self):
        self._snapshot = (
            deepcopy(self.banks),
            deepcopy(self.bank_accounts),
            deepcopy(self.bank_transactions),
            deepcopy(self.bt_payments),
            deepcopy(self.integration_events),
            deepcopy(self.tags),
            deepcopy(self.passwords),
            self._bt_seq,
        )

    def commit(self):
        self.commit_count += 1
        self._capture_snapshot()

    def rollback(self):
        self.rollback_count += 1
        (
            self.banks,
            self.bank_accounts,
            self.bank_transactions,
            self.bt_payments,
            self.integration_events,
            self.tags,
            self.passwords,
            self._bt_seq,
        ) = deepcopy(self._snapshot)

    def add_bank(self, name: str, *, token: str | None = "tok-1", profile: str | None = "business"):
        self.banks[name] = {
            "name": name,
            "plaid_access_token": token,
            "plaid_profile": profile,
            "plaid_sync_item_fingerprint": "",
            "plaid_last_sync_at": None,
        }
        self._capture_snapshot()

    def add_bank_account(
        self,
        name: str,
        *,
        bank: str,
        integration_id: str | None,
        disabled: int = 0,
        last_integration_date: str | None = None,
    ):
        self.bank_accounts[name] = {
            "name": name,
            "bank": bank,
            "integration_id": integration_id,
            "disabled": disabled,
            "last_integration_date": last_integration_date,
        }
        self._capture_snapshot()

    def add_bank_transaction(
        self,
        name: str,
        *,
        bank_account: str,
        tx_date: str,
        deposit: float = 0.0,
        withdrawal: float = 0.0,
        transaction_id: str = "",
        description: str = "",
        reference_number: str = "",
        transaction_type: str = "",
        currency: str = "USD",
        docstatus: int = 1,
        status: str = "Unreconciled",
        allocated_amount: float = 0.0,
        payment_entries_count: int = 0,
    ):
        self.bank_transactions[name] = {
            "name": name,
            "bank_account": bank_account,
            "date": tx_date,
            "deposit": deposit,
            "withdrawal": withdrawal,
            "currency": currency,
            "transaction_id": transaction_id,
            "transaction_type": transaction_type,
            "reference_number": reference_number,
            "description": description,
            "docstatus": docstatus,
            "status": status,
            "allocated_amount": allocated_amount,
        }
        if payment_entries_count:
            self.bt_payments[name] = payment_entries_count
        self._capture_snapshot()

    def _table(self, doctype: str) -> dict[str, dict]:
        return {
            "Bank": self.banks,
            "Bank Account": self.bank_accounts,
            "Bank Transaction": self.bank_transactions,
            mod.INTEGRATION_EVENT_DOCTYPE: self.integration_events,
        }[doctype]

    def _match_filters(self, row: dict, filters: dict | None) -> bool:
        if not filters:
            return True
        for k, expected in filters.items():
            val = row.get(k)
            if isinstance(expected, list):
                op, target = expected[0], expected[1]
                if op == "is":
                    if target == "set" and not val:
                        return False
                elif op == "!=":
                    if val == target:
                        return False
                elif op == "in":
                    if val not in target:
                        return False
            else:
                if val != expected:
                    return False
        return True

    def get_all(self, doctype, filters=None, fields=None, pluck=None, order_by=None, limit_page_length=0):
        rows = [
            dict(row)
            for row in self._table(doctype).values()
            if self._match_filters(row, filters)
        ]
        rows.sort(key=lambda r: (str(r.get("date") or ""), str(r.get("name") or "")))
        if pluck:
            return [r.get(pluck) for r in rows]
        if fields:
            return [{f: r.get(f) for f in fields} for r in rows]
        return rows

    def get_value(self, doctype, name, fieldname, as_dict=False):
        row = self._table(doctype).get(name)
        if not row:
            return None
        if isinstance(fieldname, (list, tuple)):
            data = {f: row.get(f) for f in fieldname}
            return data if as_dict else tuple(data[f] for f in fieldname)
        return row.get(fieldname)

    def set_value(self, doctype, name, fieldname, value=None, update_modified=True):
        row = self._table(doctype)[name]
        if isinstance(fieldname, dict):
            row.update(fieldname)
        else:
            row[fieldname] = str(value) if isinstance(value, date) else value

    def exists(self, doctype, name):
        if isinstance(name, dict):
            return any(self._match_filters(r, name) for r in self._table(doctype).values())
        return name in self._table(doctype)

    def count(self, doctype, filters=None):
        if doctype == "Bank Transaction Payments":
            parent = (filters or {}).get("parent")
            return self.bt_payments.get(parent, 0)
        return len(self.get_all(doctype, filters=filters))

    def get_doc(self, arg1, arg2=None):
        if isinstance(arg1, dict):
            return _FakeDoc(self, arg1["doctype"], arg1)
        row = self._table(arg1)[arg2]
        return _FakeDoc(self, arg1, row)

    def get_decrypted_password(self, doctype, name, fieldname, raise_exception=False):
        return self.passwords.get((doctype, name, fieldname))

    def set_encrypted_password(self, doctype, name, pwd, fieldname="password"):
        self.passwords[(doctype, name, fieldname)] = pwd

    def sql(self, query, params=()):
        q = str(query).upper()
        if "GET_LOCK" in q:
            key = params[0]
            if self.db_lock_Busy or key in self._held_db_locks:
                return [(0,)]
            self._held_db_locks.add(key)
            return [(1,)]
        if "RELEASE_LOCK" in q:
            self._held_db_locks.discard(params[0])
            return [(1,)]
        return []

    def add_tag(self, tag, dt, dn):
        self.tags.append((tag, dt, dn))


def _plaid_tx(
    txid: str,
    account_id: str,
    *,
    tx_date: str = "2026-11-10",
    amount: float = 25.00,
    name: str = "Coffee Roasters",
    pending: bool = False,
    reference_number: str | None = None,
    transaction_code: str = "purchase",
    category: list[str] | None = None,
    category_id: str | None = None,
) -> dict:
    return {
        "transaction_id": txid,
        "account_id": account_id,
        "date": tx_date,
        "amount": amount,
        "iso_currency_code": "USD",
        "name": name,
        "pending": pending,
        "transaction_code": transaction_code,
        "check_number": None,
        "payment_meta": {"reference_number": reference_number, "payment_method": None},
        "category": category or [],
        "category_id": category_id,
    }


class _PlaidTestMixin:
    def _patch_store(self, store: _FakeERPStore, client_factory):
        meta = MagicMock()
        meta.has_field.return_value = True
        meta.get_field.return_value = MagicMock(fieldtype="Data")

        fake_db = SimpleNamespace(
            get_value=store.get_value,
            set_value=store.set_value,
            exists=store.exists,
            count=store.count,
            sql=store.sql,
            commit=store.commit,
            rollback=store.rollback,
        )
        fake_frappe = SimpleNamespace(
            db=fake_db,
            get_meta=lambda _dt: meta,
            get_all=store.get_all,
            get_doc=store.get_doc,
        )

        return [
            patch.object(mod, "_require_item_model"),
            patch.object(mod, "frappe", fake_frappe),
            patch.object(mod, "now_datetime", return_value="2026-12-10 12:00:00"),
            patch.object(mod, "get_decrypted_password", side_effect=store.get_decrypted_password),
            patch.object(mod, "set_encrypted_password", side_effect=store.set_encrypted_password),
            patch.object(mod, "add_tag", side_effect=store.add_tag),
            patch.object(mod, "get_plaid_profile_for_bank", side_effect=lambda b: store.banks[b]["plaid_profile"] or (_ for _ in ()).throw(RuntimeError("no profile"))),
            patch.object(mod, "get_plaid_client_for_bank", side_effect=client_factory),
        ]

    def _run_with_store(self, store: _FakeERPStore, client_factory, fn):
        patches = self._patch_store(store, client_factory)
        for p in patches:
            p.start()
        try:
            return fn()
        finally:
            for p in reversed(patches):
                p.stop()


class TestPlaidProductionSync(TestCase, _PlaidTestMixin):
    def test_manual_and_scheduled_sync_use_same_protected_path(self):
        # Verify hooks route BOTH scheduled and manual sync into rootedops_payroll.
        self.assertIn(
            "rootedops_payroll.services.plaid_sync.automatic_synchronization",
            hooks.scheduler_events["hourly_maintenance"],
        )
        self.assertEqual(
            hooks.override_whitelisted_methods[
                "erpnext.erpnext_integrations.doctype.plaid_settings.plaid_settings.enqueue_synchronization"
            ],
            "rootedops_payroll.api.plaid_sync.enqueue_synchronization",
        )
        self.assertEqual(
            hooks.override_whitelisted_methods[
                "erpnext.erpnext_integrations.doctype.plaid_settings.plaid_settings.sync_transactions"
            ],
            "rootedops_payroll.api.plaid_sync.sync_transactions",
        )
        self.assertIn(
            "rootedops_payroll.services.plaid_erpnext_compat.block_unprotected_native_plaid_job",
            hooks.before_job,
        )

        plan_value = {
            "items": [
                {
                    "bank": "Personal Bank",
                    "profile": "personal",
                    "item_id_fingerprint": "aaa111",
                    "has_cursor": False,
                    "relink_detected": False,
                    "has_duplicate_live_mapping": False,
                    "bank_accounts": ["Personal Checking"],
                }
            ],
            "candidates": [
                {"bank_account": "Personal Checking", "bank": "Personal Bank", "profile": "personal"}
            ],
            "skipped": [],
        }

        with (
            patch("rootedops_payroll.services.plaid_erpnext_compat.ensure_protected_plaid_scheduler") as stop_sched,
            patch.object(mod, "build_protected_sync_plan", return_value=plan_value),
            patch.object(mod.frappe, "enqueue") as enqueue,
            patch.object(mod.frappe, "get_single", return_value=MagicMock(enabled=1, automatic_sync=1)),
            patch.object(plaid_sync_api.frappe, "has_permission"),
        ):
            manual = plaid_sync_api.enqueue_synchronization()
            scheduled = mod.automatic_synchronization()

        self.assertEqual(manual["queued_count"], 1)
        self.assertEqual(scheduled["queued_count"], 1)
        self.assertTrue(scheduled["enabled"])
        self.assertGreaterEqual(stop_sched.call_count, 2)
        self.assertEqual(enqueue.call_count, 2)
        for call_obj in enqueue.call_args_list:
            self.assertEqual(
                call_obj.args[0],
                "rootedops_payroll.services.plaid_sync.sync_plaid_item_job",
            )
            self.assertEqual(call_obj.kwargs["bank"], "Personal Bank")

    def test_disabled_accounts_are_never_imported(self):
        store = _FakeERPStore()
        store.add_bank("Main Bank", token="tok-main", profile="business")
        store.add_bank_account("Active Checking", bank="Main Bank", integration_id="acct-active", disabled=0)
        store.add_bank_account("Disabled Savings", bank="Main Bank", integration_id="acct-disabled", disabled=1)

        client = MagicMock()
        client.post.side_effect = [
            {"item": {"item_id": "item-main"}},
            {"accounts": [{"account_id": "acct-active"}, {"account_id": "acct-disabled"}]},
            {
                "added": [
                    _plaid_tx("tx-active-1", "acct-active", amount=10.00),
                    _plaid_tx("tx-disabled-1", "acct-disabled", amount=99.00),
                ],
                "modified": [],
                "removed": [],
                "has_more": False,
                "next_cursor": "cur-1",
            },
        ]

        result = self._run_with_store(store, lambda _b: client, lambda: mod.sync_plaid_item("Main Bank"))

        self.assertEqual(result["created_count"], 1)
        self.assertEqual(result["counts"]["unmapped_or_disabled_skipped"], 1)
        self.assertEqual(
            [bt["bank_account"] for bt in store.bank_transactions.values()],
            ["Active Checking"],
        )

        # Explicitly targeting a disabled account at execution time must fail closed.
        client_explicit = MagicMock()
        client_explicit.post.side_effect = [
            {"item": {"item_id": "item-main"}},
            {"accounts": [{"account_id": "acct-active"}, {"account_id": "acct-disabled"}]},
        ]
        with self.assertRaises(mod.PlaidSyncError):
            self._run_with_store(
                store,
                lambda _b: client_explicit,
                lambda: mod.sync_plaid_item("Main Bank", bank_account="Disabled Savings"),
            )

    def test_stale_item_mappings_are_rejected_at_plan_and_execution_time(self):
        store = _FakeERPStore()
        store.add_bank("Main Bank", token="tok-main", profile="business")
        store.add_bank_account("Stale Checking", bank="Main Bank", integration_id="old-acct-id", disabled=0)

        def make_client(_b):
            c = MagicMock()
            c.post.side_effect = [
                {"item": {"item_id": "item-new"}},
                {"accounts": [{"account_id": "new-acct-id"}]},
            ]
            return c

        plan = self._run_with_store(store, make_client, lambda: mod.build_protected_sync_plan())
        self.assertEqual(plan["candidates"], [])
        self.assertEqual(len(plan["skipped"]), 1)
        self.assertIn("absent from current Plaid Item", plan["skipped"][0]["reason"])

        exec_res = self._run_with_store(store, make_client, lambda: mod.sync_plaid_item("Main Bank"))
        self.assertEqual(exec_res["status"], "no_eligible_accounts")
        self.assertFalse(exec_res["checkpoint_advanced"])
        self.assertEqual(store.bank_transactions, {})

        with self.assertRaises(mod.PlaidSyncError):
            self._run_with_store(
                store,
                make_client,
                lambda: mod.sync_plaid_item("Main Bank", bank_account="Stale Checking"),
            )

    def test_non_default_connection_profile_resolves_assigned_credentials(self):
        store = _FakeERPStore()
        store.add_bank("Secondary Bank", token="tok-sec", profile="personal")
        store.add_bank_account("Personal Checking", bank="Secondary Bank", integration_id="acct-pers")

        requested_banks = []

        def make_client(bank_name):
            requested_banks.append(bank_name)
            c = MagicMock()
            c.profile = store.banks[bank_name]["plaid_profile"]
            c.post.side_effect = [
                {"item": {"item_id": "item-pers"}},
                {"accounts": [{"account_id": "acct-pers"}]},
                {
                    "added": [_plaid_tx("tx-pers-1", "acct-pers", amount=42.50)],
                    "modified": [],
                    "removed": [],
                    "has_more": False,
                    "next_cursor": "cur-pers-1",
                },
            ]
            return c

        res = self._run_with_store(store, make_client, lambda: mod.sync_plaid_item("Secondary Bank"))
        self.assertEqual(res["profile"], "personal")
        self.assertEqual(res["created_count"], 1)
        self.assertEqual(requested_banks, ["Secondary Bank"])
        self.assertTrue(res["checkpoint_advanced"])

    def test_repeated_synchronization_is_idempotent(self):
        store = _FakeERPStore()
        store.add_bank("Main Bank", token="tok-main", profile="business")
        store.add_bank_account("Main Checking", bank="Main Bank", integration_id="acct-1")

        tx = _plaid_tx("tx-idem-1", "acct-1", amount=15.00, name="Vendor A")

        def make_client(_b):
            c = MagicMock()
            c.post.side_effect = [
                {"item": {"item_id": "item-1"}},
                {"accounts": [{"account_id": "acct-1"}]},
                {
                    "added": [tx],
                    "modified": [],
                    "removed": [],
                    "has_more": False,
                    "next_cursor": "cur-1",
                },
            ]
            return c

        first = self._run_with_store(store, make_client, lambda: mod.sync_plaid_item("Main Bank"))
        second = self._run_with_store(store, make_client, lambda: mod.sync_plaid_item("Main Bank"))

        self.assertEqual(first["created_count"], 1)
        self.assertEqual(second["created_count"], 0)
        self.assertEqual(second["counts"]["exact_id_matched"], 1)
        self.assertEqual(len(store.bank_transactions), 1)

    def test_relinking_with_changed_transaction_ids_does_not_duplicate_history(self):
        store = _FakeERPStore()
        store.add_bank("Main Bank", token="tok-relinked", profile="business")
        store.add_bank_account("Main Checking", bank="Main Bank", integration_id="acct-relinked")
        # Historical reconciled Bank Transaction from prior Plaid Item.
        store.add_bank_transaction(
            "BT-HIST-1",
            bank_account="Main Checking",
            tx_date="2026-10-05",
            withdrawal=55.00,
            transaction_id="old-item-tx-1",
            description="Cloud Host",
            reference_number="Cloud Host",
            transaction_type="purchase",
            status="Reconciled",
            allocated_amount=55.00,
            payment_entries_count=1,
        )
        store.banks["Main Bank"]["plaid_sync_item_fingerprint"] = mod._fingerprint("item-old")
        store.passwords[("Bank", "Main Bank", mod.PLAID_SYNC_CURSOR_FIELD)] = "old-cursor"
        store._capture_snapshot()

        def make_client(_b):
            c = MagicMock()
            c.post.side_effect = [
                {"item": {"item_id": "item-new"}},
                {"accounts": [{"account_id": "acct-relinked"}]},
                {
                    "added": [
                        _plaid_tx("new-item-tx-1", "acct-relinked", tx_date="2026-10-05", amount=55.00, name="Cloud Host"),
                        _plaid_tx("new-item-tx-2", "acct-relinked", tx_date="2026-11-12", amount=12.00, name="New Charge"),
                    ],
                    "modified": [],
                    "removed": [],
                    "has_more": False,
                    "next_cursor": "new-cursor-1",
                },
            ]
            return c

        res = self._run_with_store(store, make_client, lambda: mod.sync_plaid_item("Main Bank"))

        self.assertTrue(res["relink_detected"])
        self.assertEqual(res["created_count"], 1)
        self.assertEqual(res["counts"]["strong_overlap_aliased"], 1)
        self.assertEqual(len(store.bank_transactions), 2)
        # Reconciled historical BT untouched.
        self.assertEqual(store.bank_transactions["BT-HIST-1"]["transaction_id"], "old-item-tx-1")
        self.assertEqual(store.bank_transactions["BT-HIST-1"]["status"], "Reconciled")
        # Durable alias recorded for the new relinked ID -> BT-HIST-1.
        alias_key = mod.identity_source_key("new-item-tx-1")
        self.assertIn(alias_key, store.integration_events)
        self.assertEqual(store.integration_events[alias_key]["erp_name"], "BT-HIST-1")

        # Subsequent sync seeing new-item-tx-1 resolves immediately via durable alias.
        res2 = self._run_with_store(store, make_client, lambda: mod.sync_plaid_item("Main Bank"))
        self.assertEqual(res2["created_count"], 0)
        self.assertEqual(res2["counts"]["exact_id_matched"], 2)

    def test_legitimate_identical_same_day_transactions_retain_multiplicity(self):
        store = _FakeERPStore()
        store.add_bank("Main Bank", token="tok-1", profile="business")
        store.add_bank_account("Main Checking", bank="Main Bank", integration_id="acct-1")

        # Sync 1: two legitimate identical same-day, same-amount transactions.
        client1 = MagicMock()
        client1.post.side_effect = [
            {"item": {"item_id": "item-1"}},
            {"accounts": [{"account_id": "acct-1"}]},
            {
                "added": [
                    _plaid_tx("tx-coffee-1", "acct-1", tx_date="2026-11-10", amount=6.50, name="Corner Coffee"),
                    _plaid_tx("tx-coffee-2", "acct-1", tx_date="2026-11-10", amount=6.50, name="Corner Coffee"),
                ],
                "modified": [],
                "removed": [],
                "has_more": False,
                "next_cursor": "cur-1",
            },
        ]
        res1 = self._run_with_store(store, lambda _b: client1, lambda: mod.sync_plaid_item("Main Bank"))
        self.assertEqual(res1["created_count"], 2)
        self.assertEqual(len(store.bank_transactions), 2)

        # Sync 2 (same Item, incremental): a 3rd legitimate identical same-day transaction.
        client2 = MagicMock()
        client2.post.side_effect = [
            {"item": {"item_id": "item-1"}},
            {"accounts": [{"account_id": "acct-1"}]},
            {
                "added": [
                    _plaid_tx("tx-coffee-3", "acct-1", tx_date="2026-11-10", amount=6.50, name="Corner Coffee"),
                ],
                "modified": [],
                "removed": [],
                "has_more": False,
                "next_cursor": "cur-2",
            },
        ]
        res2 = self._run_with_store(store, lambda _b: client2, lambda: mod.sync_plaid_item("Main Bank"))
        self.assertEqual(res2["created_count"], 1)
        self.assertEqual(len(store.bank_transactions), 3)

    def test_ambiguous_matches_are_preserved_for_review(self):
        store = _FakeERPStore()
        store.add_bank("Main Bank", token="tok-1", profile="business")
        store.add_bank_account("Main Checking", bank="Main Bank", integration_id="acct-1")
        store.add_bank_transaction(
            "BT-EXISTING-1",
            bank_account="Main Checking",
            tx_date="2026-11-10",
            withdrawal=100.00,
            transaction_id="manual-entry-1",
            description="Original Manual Label",
            reference_number="REF-1",
        )

        client = MagicMock()
        client.post.side_effect = [
            {"item": {"item_id": "item-1"}},
            {"accounts": [{"account_id": "acct-1"}]},
            {
                "added": [
                    _plaid_tx("tx-ambig-1", "acct-1", tx_date="2026-11-10", amount=100.00, name="Different Bank Memo"),
                ],
                "modified": [],
                "removed": [],
                "has_more": False,
                "next_cursor": "cur-ambig",
            },
        ]
        res = self._run_with_store(store, lambda _b: client, lambda: mod.sync_plaid_item("Main Bank"))

        self.assertEqual(res["created_count"], 0)
        self.assertEqual(res["counts"]["ambiguous_review"], 1)
        self.assertEqual(res["review_event_count"], 1)
        self.assertEqual(len(store.bank_transactions), 1)
        # Durable review event stored, so checkpoint may safely advance.
        self.assertTrue(res["checkpoint_advanced"])
        review = store.integration_events[res["review_events"][0]]
        self.assertEqual(review["source_type"], mod.PLAID_TX_REVIEW_TYPE)
        self.assertEqual(review["status"], "Failed")
        self.assertIn("BT-EXISTING-1", review["metadata_json"])

    def test_cross_account_transaction_identity_conflict_fails_safely(self):
        store = _FakeERPStore()
        store.add_bank("Main Bank", token="tok-1", profile="business")
        store.add_bank_account("Checking A", bank="Main Bank", integration_id="acct-a")
        store.add_bank_account("Savings B", bank="Main Bank", integration_id="acct-b")
        store.add_bank_transaction(
            "BT-SAVINGS-1",
            bank_account="Savings B",
            tx_date="2026-11-10",
            withdrawal=75.00,
            transaction_id="tx-shared-conflict",
            description="Transfer",
        )

        client = MagicMock()
        client.post.side_effect = [
            {"item": {"item_id": "item-1"}},
            {"accounts": [{"account_id": "acct-a"}, {"account_id": "acct-b"}]},
            {
                "added": [
                    _plaid_tx("tx-shared-conflict", "acct-a", tx_date="2026-11-10", amount=75.00, name="Transfer"),
                ],
                "modified": [],
                "removed": [],
                "has_more": False,
                "next_cursor": "cur-conflict",
            },
        ]
        res = self._run_with_store(store, lambda _b: client, lambda: mod.sync_plaid_item("Main Bank"))

        self.assertEqual(res["created_count"], 0)
        self.assertEqual(res["counts"]["cross_account_conflicts"], 1)
        self.assertEqual(res["review_event_count"], 1)
        self.assertEqual(len(store.bank_transactions), 1)
        self.assertEqual(store.bank_transactions["BT-SAVINGS-1"]["bank_account"], "Savings B")

    def test_concurrent_synchronization_cannot_create_duplicates(self):
        store = _FakeERPStore()
        store.add_bank("Main Bank", token="tok-1", profile="business")
        store.add_bank_account("Main Checking", bank="Main Bank", integration_id="acct-1")

        # Test DB-level lock contention (e.g. second worker process).
        store.db_lock_Busy = True
        client = MagicMock()
        res_locked = self._run_with_store(store, lambda _b: client, lambda: mod.sync_plaid_item("Main Bank"))
        self.assertEqual(res_locked["status"], "locked")
        client.post.assert_not_called()
        self.assertEqual(len(store.bank_transactions), 0)

        # Test real same-process thread contention.
        store.db_lock_Busy = False
        entered = threading.Event()
        release = threading.Event()
        results = []

        def slow_client(_b):
            c = MagicMock()
            def post(path, payload):
                if path == "/item/get":
                    entered.set()
                    release.wait(timeout=5)
                    return {"item": {"item_id": "item-1"}}
                if path == "/accounts/get":
                    return {"accounts": [{"account_id": "acct-1"}]}
                return {
                    "added": [_plaid_tx("tx-conc-1", "acct-1", amount=20.00)],
                    "modified": [],
                    "removed": [],
                    "has_more": False,
                    "next_cursor": "cur-conc",
                }
            c.post.side_effect = post
            return c

        patches = self._patch_store(store, slow_client)
        for p in patches:
            p.start()
        try:
            t1 = threading.Thread(target=lambda: results.append(("t1", mod.sync_plaid_item("Main Bank"))))
            t1.start()
            self.assertTrue(entered.wait(timeout=5))
            res_t2 = mod.sync_plaid_item("Main Bank")
            release.set()
            t1.join(timeout=5)
        finally:
            for p in reversed(patches):
                p.stop()

        self.assertEqual(res_t2["status"], "locked")
        self.assertEqual(results[0][1]["status"], "completed")
        self.assertEqual(len(store.bank_transactions), 1)

    def test_failed_import_rolls_back_and_does_not_advance_checkpoints(self):
        store = _FakeERPStore()
        store.add_bank("Main Bank", token="tok-1", profile="business")
        store.add_bank_account("Main Checking", bank="Main Bank", integration_id="acct-1", last_integration_date="2026-10-01")
        store.passwords[("Bank", "Main Bank", mod.PLAID_SYNC_CURSOR_FIELD)] = "prior-cursor"
        store.banks["Main Bank"]["plaid_sync_item_fingerprint"] = mod._fingerprint("item-1")
        store.fail_on_insert_txid = "tx-fail-2"
        store._capture_snapshot()

        client = MagicMock()
        client.post.side_effect = [
            {"item": {"item_id": "item-1"}},
            {"accounts": [{"account_id": "acct-1"}]},
            {
                "added": [
                    _plaid_tx("tx-ok-1", "acct-1", tx_date="2026-11-10", amount=10.00),
                    _plaid_tx("tx-fail-2", "acct-1", tx_date="2026-11-11", amount=20.00),
                ],
                "modified": [],
                "removed": [],
                "has_more": False,
                "next_cursor": "should-not-persist",
            },
        ]

        with self.assertRaises(RuntimeError):
            self._run_with_store(store, lambda _b: client, lambda: mod.sync_plaid_item("Main Bank"))

        # Full rollback: 0 new transactions, cursor and last_integration_date unchanged.
        self.assertEqual(len(store.bank_transactions), 0)
        self.assertEqual(
            store.passwords[("Bank", "Main Bank", mod.PLAID_SYNC_CURSOR_FIELD)],
            "prior-cursor",
        )
        self.assertEqual(store.bank_accounts["Main Checking"]["last_integration_date"], "2026-10-01")

    def test_pending_modified_removed_and_reconciled_transactions_handled_safely(self):
        store = _FakeERPStore()
        store.add_bank("Main Bank", token="tok-1", profile="business")
        store.add_bank_account("Main Checking", bank="Main Bank", integration_id="acct-1")

        # 1. Unreconciled BT eligible for reference_number metadata update.
        store.add_bank_transaction(
            "BT-UNREC-REF",
            bank_account="Main Checking",
            tx_date="2026-11-01",
            withdrawal=30.00,
            transaction_id="tx-mod-ref",
            description="Supplies",
            reference_number="OLD-REF",
            transaction_type="purchase",
            status="Unreconciled",
        )
        # 2. Unreconciled BT whose core amount changed -> preserved for review.
        store.add_bank_transaction(
            "BT-UNREC-CORE",
            bank_account="Main Checking",
            tx_date="2026-11-02",
            withdrawal=40.00,
            transaction_id="tx-mod-core",
            description="Shipping",
            reference_number="SHIP-1",
            transaction_type="purchase",
            status="Unreconciled",
        )
        # 3. Reconciled BT modified by Plaid -> NEVER modified or cancelled.
        store.add_bank_transaction(
            "BT-REC-MOD",
            bank_account="Main Checking",
            tx_date="2026-11-03",
            withdrawal=50.00,
            transaction_id="tx-rec-mod",
            description="Payroll Fee",
            reference_number="FEE-1",
            transaction_type="purchase",
            status="Reconciled",
            allocated_amount=50.00,
            payment_entries_count=1,
        )
        # 4. Unreconciled unallocated BT removed by Plaid -> cancelled safely.
        store.add_bank_transaction(
            "BT-UNREC-REM",
            bank_account="Main Checking",
            tx_date="2026-11-04",
            withdrawal=60.00,
            transaction_id="tx-unrec-rem",
            description="Reversed Auth",
            reference_number="REV-1",
            transaction_type="purchase",
            status="Unreconciled",
        )
        # 5. Reconciled BT removed by Plaid -> NEVER cancelled, preserved for review.
        store.add_bank_transaction(
            "BT-REC-REM",
            bank_account="Main Checking",
            tx_date="2026-11-05",
            withdrawal=70.00,
            transaction_id="tx-rec-rem",
            description="Cleared Rent",
            reference_number="RENT-1",
            transaction_type="purchase",
            status="Reconciled",
            allocated_amount=70.00,
            payment_entries_count=1,
        )

        client = MagicMock()
        client.post.side_effect = [
            {"item": {"item_id": "item-1"}},
            {"accounts": [{"account_id": "acct-1"}]},
            {
                "added": [
                    _plaid_tx("tx-pending-1", "acct-1", amount=19.99, pending=True),
                ],
                "modified": [
                    _plaid_tx("tx-mod-ref", "acct-1", tx_date="2026-11-01", amount=30.00, name="Supplies", reference_number="NEW-REF"),
                    _plaid_tx("tx-mod-core", "acct-1", tx_date="2026-11-02", amount=45.00, name="Shipping", reference_number="SHIP-1"),
                    _plaid_tx("tx-rec-mod", "acct-1", tx_date="2026-11-03", amount=55.00, name="Payroll Fee", reference_number="FEE-2"),
                    _plaid_tx("tx-mod-new-posted", "acct-1", tx_date="2026-11-06", amount=11.00, name="Cleared Pending"),
                ],
                "removed": [
                    {"transaction_id": "tx-unrec-rem", "account_id": "acct-1"},
                    {"transaction_id": "tx-rec-rem", "account_id": "acct-1"},
                    {"transaction_id": "tx-never-imported", "account_id": "acct-1"},
                ],
                "has_more": False,
                "next_cursor": "cur-lifecycle",
            },
        ]

        res = self._run_with_store(store, lambda _b: client, lambda: mod.sync_plaid_item("Main Bank"))

        self.assertEqual(res["counts"]["pending_skipped"], 1)
        self.assertEqual(res["counts"]["modified_updated"], 1)
        self.assertEqual(res["counts"]["modified_requires_review"], 1)
        self.assertEqual(res["counts"]["modified_reconciled_preserved"], 1)
        self.assertEqual(res["counts"]["removed_cancelled"], 1)
        self.assertEqual(res["counts"]["removed_reconciled_preserved"], 1)
        self.assertEqual(res["counts"]["removed_not_found"], 1)
        self.assertEqual(res["created_count"], 1)

        # Verify exact ERPNext state mutations & immutability:
        self.assertEqual(store.bank_transactions["BT-UNREC-REF"]["reference_number"], "NEW-REF")
        self.assertEqual(store.bank_transactions["BT-UNREC-CORE"]["withdrawal"], 40.00)
        self.assertEqual(store.bank_transactions["BT-REC-MOD"]["withdrawal"], 50.00)
        self.assertEqual(store.bank_transactions["BT-REC-MOD"]["reference_number"], "FEE-1")
        self.assertEqual(store.bank_transactions["BT-REC-MOD"]["docstatus"], 1)
        self.assertEqual(store.bank_transactions["BT-UNREC-REM"]["docstatus"], 2)
        self.assertEqual(store.bank_transactions["BT-REC-REM"]["docstatus"], 1)
        self.assertEqual(store.bank_transactions["BT-REC-REM"]["status"], "Reconciled")
        self.assertEqual(res["review_event_count"], 3)

    def test_duplicate_active_mapping_blocks_import_and_item_cursor_advance(self):
        store = _FakeERPStore()
        store.add_bank("Main Bank", token="tok-1", profile="business")
        store.add_bank_account("Dup Checking A", bank="Main Bank", integration_id="acct-dup")
        store.add_bank_account("Dup Checking B", bank="Main Bank", integration_id="acct-dup")
        store.add_bank_account("Clean Savings", bank="Main Bank", integration_id="acct-clean")

        client = MagicMock()
        client.post.side_effect = [
            {"item": {"item_id": "item-1"}},
            {"accounts": [{"account_id": "acct-dup"}, {"account_id": "acct-clean"}]},
            {
                "added": [
                    _plaid_tx("tx-dup-1", "acct-dup", amount=99.00),
                    _plaid_tx("tx-clean-1", "acct-clean", amount=10.00),
                ],
                "modified": [],
                "removed": [],
                "has_more": False,
                "next_cursor": "cur-should-hold",
            },
        ]

        res = self._run_with_store(store, lambda _b: client, lambda: mod.sync_plaid_item("Main Bank"))

        # Only Clean Savings imports; duplicate accounts skipped; Item cursor held back!
        self.assertEqual(res["created_count"], 1)
        self.assertEqual(res["counts"]["unmapped_or_disabled_skipped"], 1)
        self.assertFalse(res["checkpoint_advanced"])
        self.assertNotIn(("Bank", "Main Bank", mod.PLAID_SYNC_CURSOR_FIELD), store.passwords)
