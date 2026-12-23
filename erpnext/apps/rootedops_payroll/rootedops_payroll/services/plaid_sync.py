"""Protected, profile-aware Plaid transaction synchronization for RootedOps.

Provides both:
* ``verify_plaid_item_sync`` — read-only single-page Item + /transactions/sync
  verification (no database writes, no cursor persistence).
* ``build_protected_sync_plan`` / ``sync_plaid_item`` /
  ``enqueue_protected_synchronization`` / ``automatic_synchronization`` — the
  shared production synchronization path for manual and scheduled sync across
  all RootedOps Plaid Connection Profiles.

Safety invariants:
* Credentials always resolve via the Item's assigned Connection Profile.
* Current Item health, Item account membership, canonical Bank Account status
  (enabled, non-stale, non-duplicate), and global integration_id uniqueness are
  validated at execution time, not only at enqueue time.
* Existing ``services/plaid_history_matching.py`` overlap classification and
  DB-safe transaction ID allocation protect against relink duplicates and
  MariaDB case-insensitive collation collisions while preserving legitimate
  same-day, same-amount multiplicity.
* Durable transaction identity associations and unresolved review exceptions
  are persisted in ``RootedOps Integration Event`` without modifying upstream
  ERPNext source files or silently mutating/cancelling reconciled Bank
  Transactions.
* Concurrent imports affecting the same Item or Bank Account are serialized.
* Sync checkpoints (encrypted Item cursor + ``last_integration_date``) advance
  only after successful processing or durable recording of unresolved
  exceptions.
"""

from __future__ import annotations

from collections import defaultdict
from contextlib import contextmanager
from decimal import Decimal
from hashlib import sha256
import json
import threading
from typing import Any

import frappe
from frappe import _
from frappe.desk.doctype.tag.tag import add_tag
from frappe.utils import getdate, now_datetime
from frappe.utils.password import get_decrypted_password, set_encrypted_password

from rootedops_payroll.services.plaid_client import PlaidClientError, get_plaid_client_for_bank
from rootedops_payroll.services.plaid_history_matching import (
    _collision_storage_transaction_id,
    assign_db_safe_transaction_ids,
    classify_transaction_overlap,
    money,
    normalize_text,
    plaid_bank_transaction_fields,
    plaid_transaction_tags,
)
from rootedops_payroll.services.plaid_item import (
    PLAID_ACCESS_TOKEN_FIELD,
    PLAID_ITEM_DOCTYPE,
    PLAID_LAST_SYNC_AT_FIELD,
    PLAID_PROFILE_FIELD,
    PLAID_SYNC_CURSOR_FIELD,
    PLAID_SYNC_ITEM_FINGERPRINT_FIELD,
    _require_item_model,
    get_plaid_profile_for_bank,
)


INTEGRATION_EVENT_DOCTYPE = "RootedOps Integration Event"
PLAID_SOURCE_SYSTEM = "plaid"
PLAID_TX_IDENTITY_TYPE = "bank_transaction_identity"
PLAID_TX_REVIEW_TYPE = "bank_transaction_review"

MAX_SYNC_PAGES = 100
MAX_PAGINATION_MUTATION_RETRIES = 2
DEFAULT_SYNC_PAGE_COUNT = 500

_PROCESS_LOCKS_GUARD = threading.Lock()
_PROCESS_LOCKS: dict[str, threading.Lock] = {}


class PlaidSyncError(RuntimeError):
    """Raised when a profile-aware Plaid sync operation cannot safely proceed."""


def _fingerprint(value: Any) -> str | None:
    if not value:
        return None
    return sha256(str(value).encode("utf-8")).hexdigest()[:12]


def _sha256_hex(value: Any) -> str:
    return sha256(str(value).encode("utf-8")).hexdigest()


def identity_source_key(provider_transaction_id: str) -> str:
    """Case-sensitive durable key for one Plaid transaction_id."""
    txid = str(provider_transaction_id or "").strip()
    if not txid:
        raise PlaidSyncError(_("Provider transaction ID is required."))
    return f"{PLAID_SOURCE_SYSTEM}:tx:{_sha256_hex(txid)[:32]}"


def review_source_key(kind: str, bank_account: str, provider_transaction_id: str) -> str:
    """Deterministic durable key for an unresolved Plaid sync review exception."""
    digest = _sha256_hex(f"{kind}|{bank_account}|{provider_transaction_id}")[:28]
    return f"{PLAID_SOURCE_SYSTEM}:rev:{kind[:20]}:{digest}"


def _read_bank_access_token(bank_name: str) -> str | None:
    """Read Bank.plaid_access_token whether stored as Data or Password."""
    token = None
    meta = None
    try:
        meta = frappe.get_meta(PLAID_ITEM_DOCTYPE)
    except Exception:
        meta = None

    field = meta.get_field(PLAID_ACCESS_TOKEN_FIELD) if meta and hasattr(meta, "get_field") else None
    if getattr(field, "fieldtype", None) == "Password":
        token = get_decrypted_password(
            PLAID_ITEM_DOCTYPE,
            bank_name,
            PLAID_ACCESS_TOKEN_FIELD,
            raise_exception=False,
        )
    if not token:
        raw = frappe.db.get_value(PLAID_ITEM_DOCTYPE, bank_name, PLAID_ACCESS_TOKEN_FIELD)
        if raw and not str(raw).startswith("*"):
            token = raw
        elif raw:
            try:
                token = frappe.get_doc(PLAID_ITEM_DOCTYPE, bank_name).get_password(
                    PLAID_ACCESS_TOKEN_FIELD
                )
            except Exception:
                token = None
    return str(token).strip() if token else None


def _bank_has_checkpoint_fields() -> bool:
    try:
        meta = frappe.get_meta(PLAID_ITEM_DOCTYPE)
        return bool(
            meta
            and meta.has_field(PLAID_SYNC_CURSOR_FIELD)
            and meta.has_field(PLAID_SYNC_ITEM_FINGERPRINT_FIELD)
        )
    except Exception:
        return False


def _read_sync_checkpoint(bank_name: str) -> tuple[str | None, str | None]:
    """Return ``(cursor, item_id_fingerprint)`` for a Bank Item."""
    if not _bank_has_checkpoint_fields():
        return None, None
    cursor = get_decrypted_password(
        PLAID_ITEM_DOCTYPE,
        bank_name,
        PLAID_SYNC_CURSOR_FIELD,
        raise_exception=False,
    )
    item_fp = frappe.db.get_value(
        PLAID_ITEM_DOCTYPE,
        bank_name,
        PLAID_SYNC_ITEM_FINGERPRINT_FIELD,
    )
    return (str(cursor).strip() if cursor else None), (str(item_fp).strip() if item_fp else None)


def _write_sync_checkpoint(bank_name: str, cursor: str, item_fingerprint: str | None) -> None:
    """Persist encrypted Item cursor and non-secret sync metadata on Bank."""
    if not _bank_has_checkpoint_fields():
        raise PlaidSyncError(
            _("Plaid sync checkpoint fields are not installed on Bank; run bench migrate.")
        )
    set_encrypted_password(
        PLAID_ITEM_DOCTYPE,
        bank_name,
        cursor,
        fieldname=PLAID_SYNC_CURSOR_FIELD,
    )
    updates: dict[str, Any] = {
        PLAID_SYNC_ITEM_FINGERPRINT_FIELD: item_fingerprint or "",
    }
    meta = frappe.get_meta(PLAID_ITEM_DOCTYPE)
    if meta and meta.has_field(PLAID_LAST_SYNC_AT_FIELD):
        updates[PLAID_LAST_SYNC_AT_FIELD] = now_datetime()
    frappe.db.set_value(PLAID_ITEM_DOCTYPE, bank_name, updates, update_modified=False)


def _get_process_lock(lock_name: str) -> threading.Lock:
    with _PROCESS_LOCKS_GUARD:
        lock = _PROCESS_LOCKS.get(lock_name)
        if lock is None:
            lock = threading.Lock()
            _PROCESS_LOCKS[lock_name] = lock
        return lock


def _db_lock_name(scope: str, identifier: str) -> str:
    return f"rootedops_plaid_sync:{scope}:{_sha256_hex(identifier)[:24]}"


@contextmanager
def _acquire_sync_locks(lock_keys: list[str]):
    """Serialize concurrent sync workers via process lock + MariaDB GET_LOCK.

    Locks are acquired in deterministic sorted order to prevent deadlocks.
    Yields ``True`` if all locks were acquired, or ``False`` if another worker
    currently holds any requested lock.
    """
    ordered = sorted(set(lock_keys))
    acquired_proc: list[threading.Lock] = []
    acquired_db: list[str] = []
    use_db_locks = hasattr(getattr(frappe, "db", None), "sql")

    try:
        for key in ordered:
            plock = _get_process_lock(key)
            if not plock.acquire(blocking=False):
                yield False
                return
            acquired_proc.append(plock)

            if use_db_locks:
                rows = frappe.db.sql("SELECT GET_LOCK(%s, %s)", (key, 0))
                if rows and rows[0] and rows[0][0] in (0, "0", False):
                    yield False
                    return
                if rows and rows[0] and rows[0][0] in (1, "1", True):
                    acquired_db.append(key)

        yield True
    finally:
        for key in reversed(acquired_db):
            try:
                frappe.db.sql("SELECT RELEASE_LOCK(%s)", (key,))
            except Exception:
                pass
        for plock in reversed(acquired_proc):
            plock.release()


def verify_plaid_item_sync(bank_name: str, *, cursor: str | None = None, count: int = 1) -> dict[str, Any]:
    """Verify Item status and transactions/sync using the Item's assigned profile.

    No ERPNext records are written and the cursor is never persisted. The
    response contains only safe metadata and counts; access tokens, cursors,
    and transaction contents are never returned.
    """
    _require_item_model()
    profile = get_plaid_profile_for_bank(bank_name)
    access_token = _read_bank_access_token(bank_name)
    if not access_token:
        raise PlaidSyncError(_("Plaid Item {0} has no access token.").format(bank_name))

    try:
        client = get_plaid_client_for_bank(bank_name)
        item_response = client.post("/item/get", {"access_token": access_token})
        item = item_response.get("item") or {}
        item_error = item.get("error") or {}
        if item_error:
            raise PlaidSyncError(
                _("Plaid Item {0} is unhealthy: {1} / {2}; request_id={3}").format(
                    bank_name,
                    item_error.get("error_type") or "UNKNOWN",
                    item_error.get("error_code") or "UNKNOWN",
                    item_response.get("request_id") or "unknown",
                )
            )

        count = int(count)
        if not 1 <= count <= 100:
            raise PlaidSyncError(_("count must be between 1 and 100."))

        payload: dict[str, Any] = {"access_token": access_token, "count": count}
        if cursor:
            payload["cursor"] = str(cursor)
        sync_response = client.post("/transactions/sync", payload)
    except PlaidClientError as exc:
        raise PlaidSyncError(str(exc)) from exc

    return {
        "bank": bank_name,
        "profile": profile,
        "item_id_fingerprint": _fingerprint(item.get("item_id")),
        "institution_id": item.get("institution_id"),
        "institution_name": item.get("institution_name"),
        "update_type": sync_response.get("update_type"),
        "added_count": len(sync_response.get("added") or []),
        "modified_count": len(sync_response.get("modified") or []),
        "removed_count": len(sync_response.get("removed") or []),
        "has_more": bool(sync_response.get("has_more")),
        "next_cursor_fingerprint": _fingerprint(sync_response.get("next_cursor")),
        "safety": {
            "bank_writes": 0,
            "bank_account_writes": 0,
            "bank_transaction_writes": 0,
            "cursor_persisted": False,
        },
    }


def _all_enabled_mapped_bank_accounts() -> list[dict[str, Any]]:
    rows = frappe.get_all(
        "Bank Account",
        filters={
            "integration_id": ["is", "set"],
            "disabled": 0,
        },
        fields=["name", "bank", "integration_id", "disabled", "last_integration_date"],
        order_by="name asc",
        limit_page_length=0,
    )
    return [dict(row) for row in rows if str(row.get("integration_id") or "").strip()]


def _find_duplicate_integration_ids(rows: list[dict[str, Any]]) -> set[str]:
    """Return every integration_id mapped to more than one enabled Bank Account."""
    by_id: dict[str, list[str]] = defaultdict(list)
    for row in rows:
        integration_id = str(row.get("integration_id") or "").strip()
        name = str(row.get("name") or "").strip()
        if integration_id and name:
            by_id[integration_id].append(name)
    return {integration_id for integration_id, names in by_id.items() if len(names) > 1}


def _validate_item_and_accounts(
    bank_name: str,
    *,
    all_enabled_rows: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Validate a Plaid Item and resolve its canonical active Bank Accounts.

    Called both during read-only planning AND again at execution time inside
    the sync lock so stale, disabled, unprofiled, or duplicate account mappings
    can never be imported.
    """
    _require_item_model()
    if all_enabled_rows is None:
        all_enabled_rows = _all_enabled_mapped_bank_accounts()

    duplicate_ids = _find_duplicate_integration_ids(all_enabled_rows)
    bank_rows = [row for row in all_enabled_rows if row.get("bank") == bank_name]

    skipped: list[dict[str, str]] = []

    access_token = _read_bank_access_token(bank_name)
    if not access_token:
        for row in bank_rows:
            skipped.append(
                {
                    "bank_account": row["name"],
                    "bank": bank_name,
                    "reason": "Bank has no Plaid access token",
                }
            )
        return {
            "ok": False,
            "error": "Bank has no Plaid access token",
            "bank": bank_name,
            "profile": None,
            "client": None,
            "access_token": None,
            "item": {},
            "item_id_fingerprint": None,
            "available_account_ids": set(),
            "accounts_by_integration_id": {},
            "duplicate_live_account_ids": set(),
            "skipped": skipped,
        }

    try:
        profile = get_plaid_profile_for_bank(bank_name)
    except Exception:
        for row in bank_rows:
            skipped.append(
                {
                    "bank_account": row["name"],
                    "bank": bank_name,
                    "reason": "Bank has no RootedOps Plaid profile",
                }
            )
        return {
            "ok": False,
            "error": "Bank has no RootedOps Plaid profile",
            "bank": bank_name,
            "profile": None,
            "client": None,
            "access_token": None,
            "item": {},
            "item_id_fingerprint": None,
            "available_account_ids": set(),
            "accounts_by_integration_id": {},
            "duplicate_live_account_ids": set(),
            "skipped": skipped,
        }

    try:
        client = get_plaid_client_for_bank(bank_name)
        item_response = client.post("/item/get", {"access_token": access_token})
        item = item_response.get("item") or {}
        item_error = item.get("error") or {}
        if item_error:
            reason = (
                f"Plaid Item unhealthy ({item_error.get('error_type') or 'UNKNOWN'} / "
                f"{item_error.get('error_code') or 'UNKNOWN'})"
            )
            for row in bank_rows:
                skipped.append({"bank_account": row["name"], "bank": bank_name, "reason": reason})
            return {
                "ok": False,
                "error": reason,
                "bank": bank_name,
                "profile": profile,
                "client": client,
                "access_token": None,
                "item": item,
                "item_id_fingerprint": _fingerprint(item.get("item_id")),
                "available_account_ids": set(),
                "accounts_by_integration_id": {},
                "duplicate_live_account_ids": set(),
                "skipped": skipped,
            }

        accounts_response = client.post("/accounts/get", {"access_token": access_token})
        available_ids = {
            str(acct.get("account_id")).strip()
            for acct in (accounts_response.get("accounts") or [])
            if acct.get("account_id")
        }
    except Exception:
        reason = "Plaid Item or account membership verification failed"
        for row in bank_rows:
            skipped.append({"bank_account": row["name"], "bank": bank_name, "reason": reason})
        return {
            "ok": False,
            "error": reason,
            "bank": bank_name,
            "profile": profile,
            "client": None,
            "access_token": None,
            "item": {},
            "item_id_fingerprint": None,
            "available_account_ids": set(),
            "accounts_by_integration_id": {},
            "duplicate_live_account_ids": set(),
            "skipped": skipped,
        }

    accounts_by_integration_id: dict[str, dict[str, Any]] = {}
    duplicate_live_account_ids: set[str] = set()

    for row in bank_rows:
        bank_account = row["name"]
        integration_id = str(row.get("integration_id") or "").strip()
        if integration_id in duplicate_ids:
            if integration_id in available_ids:
                duplicate_live_account_ids.add(integration_id)
            skipped.append(
                {
                    "bank_account": bank_account,
                    "bank": bank_name,
                    "reason": "Duplicate active Plaid Item/account mapping",
                }
            )
            continue
        if not integration_id or integration_id not in available_ids:
            skipped.append(
                {
                    "bank_account": bank_account,
                    "bank": bank_name,
                    "reason": "Bank Account integration ID is absent from current Plaid Item",
                }
            )
            continue
        accounts_by_integration_id[integration_id] = row

    return {
        "ok": True,
        "error": None,
        "bank": bank_name,
        "profile": profile,
        "client": client,
        "access_token": access_token,
        "item": item,
        "item_id_fingerprint": _fingerprint(item.get("item_id")),
        "available_account_ids": available_ids,
        "accounts_by_integration_id": accounts_by_integration_id,
        "duplicate_live_account_ids": duplicate_live_account_ids,
        "skipped": skipped,
    }


def build_protected_sync_plan(
    *,
    bank: str | None = None,
    bank_account: str | None = None,
) -> dict[str, Any]:
    """Build a read-only, profile-aware synchronization plan across all profiles.

    Unlike the earlier legacy-only stock planner, this plan covers every
    RootedOps Plaid Connection Profile (both legacy-backed and non-default
    profiles). No database writes are performed and no secrets or cursors are
    returned.
    """
    all_enabled_rows = _all_enabled_mapped_bank_accounts()
    candidates: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []

    if bank_account:
        explicit = frappe.db.get_value(
            "Bank Account",
            bank_account,
            ["name", "bank", "integration_id", "disabled"],
            as_dict=True,
        )
        if not explicit:
            skipped.append(
                {
                    "bank_account": bank_account,
                    "bank": bank or "",
                    "reason": "Bank Account does not exist",
                }
            )
            return {"items": [], "candidates": [], "skipped": skipped}
        if int(explicit.get("disabled") or 0):
            skipped.append(
                {
                    "bank_account": explicit["name"],
                    "bank": explicit.get("bank") or "",
                    "reason": "Bank Account is disabled",
                }
            )
            return {"items": [], "candidates": [], "skipped": skipped}
        if not str(explicit.get("integration_id") or "").strip():
            skipped.append(
                {
                    "bank_account": explicit["name"],
                    "bank": explicit.get("bank") or "",
                    "reason": "Bank Account has no Plaid integration ID",
                }
            )
            return {"items": [], "candidates": [], "skipped": skipped}
        if bank and explicit.get("bank") != bank:
            skipped.append(
                {
                    "bank_account": explicit["name"],
                    "bank": explicit.get("bank") or "",
                    "reason": "Bank Account does not belong to requested Bank",
                }
            )
            return {"items": [], "candidates": [], "skipped": skipped}
        target_banks = [explicit["bank"]] if explicit.get("bank") else []
        if not target_banks:
            skipped.append(
                {
                    "bank_account": explicit["name"],
                    "bank": "",
                    "reason": "Bank Account has no Bank",
                }
            )
            return {"items": [], "candidates": [], "skipped": skipped}
    else:
        for row in all_enabled_rows:
            if not row.get("bank"):
                skipped.append(
                    {
                        "bank_account": row["name"],
                        "bank": "",
                        "reason": "Bank Account has no Bank",
                    }
                )
        target_banks = sorted(
            {
                row["bank"]
                for row in all_enabled_rows
                if row.get("bank") and (not bank or row["bank"] == bank)
            }
        )

    items_plan: list[dict[str, Any]] = []
    for target_bank in target_banks:
        validation = _validate_item_and_accounts(target_bank, all_enabled_rows=all_enabled_rows)
        for skip_row in validation["skipped"]:
            if not bank_account or skip_row["bank_account"] == bank_account:
                skipped.append(skip_row)

        if not validation["ok"]:
            continue

        item_candidates = []
        for integration_id, row in sorted(
            validation["accounts_by_integration_id"].items(),
            key=lambda pair: pair[1]["name"],
        ):
            if bank_account and row["name"] != bank_account:
                continue
            entry = {
                "bank_account": row["name"],
                "bank": target_bank,
                "profile": validation["profile"],
                "item_id_fingerprint": validation["item_id_fingerprint"],
                "last_integration_date": str(row.get("last_integration_date") or "") or None,
            }
            item_candidates.append(entry)
            candidates.append(entry)

        if item_candidates:
            stored_cursor, stored_item_fp = _read_sync_checkpoint(target_bank)
            items_plan.append(
                {
                    "bank": target_bank,
                    "profile": validation["profile"],
                    "item_id_fingerprint": validation["item_id_fingerprint"],
                    "has_cursor": bool(stored_cursor),
                    "relink_detected": bool(
                        stored_item_fp
                        and validation["item_id_fingerprint"]
                        and stored_item_fp != validation["item_id_fingerprint"]
                    ),
                    "has_duplicate_live_mapping": bool(validation["duplicate_live_account_ids"]),
                    "bank_accounts": [c["bank_account"] for c in item_candidates],
                }
            )

    return {
        "items": items_plan,
        "candidates": candidates,
        "skipped": skipped,
    }


def _fetch_all_sync_pages(
    client,
    access_token: str,
    starting_cursor: str | None,
    *,
    count: int = DEFAULT_SYNC_PAGE_COUNT,
) -> dict[str, Any]:
    """Fetch all /transactions/sync pages safely, restarting on pagination mutation."""
    count = max(1, min(int(count or DEFAULT_SYNC_PAGE_COUNT), 500))
    for attempt in range(MAX_PAGINATION_MUTATION_RETRIES + 1):
        cursor = starting_cursor
        added: list[dict[str, Any]] = []
        modified: list[dict[str, Any]] = []
        removed: list[dict[str, Any]] = []
        pages = 0
        try:
            while True:
                pages += 1
                if pages > MAX_SYNC_PAGES:
                    raise PlaidSyncError(
                        _("Plaid /transactions/sync exceeded maximum page limit ({0}).").format(
                            MAX_SYNC_PAGES
                        )
                    )
                payload: dict[str, Any] = {"access_token": access_token, "count": count}
                if cursor:
                    payload["cursor"] = cursor
                response = client.post("/transactions/sync", payload)
                added.extend(response.get("added") or [])
                modified.extend(response.get("modified") or [])
                removed.extend(response.get("removed") or [])
                next_cursor = response.get("next_cursor")
                has_more = bool(response.get("has_more"))
                if not has_more:
                    return {
                        "added": added,
                        "modified": modified,
                        "removed": removed,
                        "next_cursor": next_cursor,
                        "pages": pages,
                    }
                if not next_cursor or next_cursor == cursor:
                    raise PlaidSyncError(
                        _("Plaid /transactions/sync returned has_more=True without advancing cursor.")
                    )
                cursor = next_cursor
        except PlaidClientError as exc:
            if (
                "TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION" in str(exc)
                and attempt < MAX_PAGINATION_MUTATION_RETRIES
            ):
                continue
            raise PlaidSyncError(str(exc)) from exc

    raise PlaidSyncError(_("Plaid /transactions/sync pagination failed after retries."))


def _parse_json(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if not value:
        return {}
    try:
        parsed = json.loads(value)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _is_bank_transaction_reconciled(bt_row: dict[str, Any]) -> bool:
    """Return True if a Bank Transaction is reconciled or has any allocations."""
    status = str(bt_row.get("status") or "").strip().casefold()
    if status and status not in {"unreconciled", "pending"}:
        return True
    if abs(float(bt_row.get("allocated_amount") or 0.0)) > 0.0:
        return True
    bt_name = bt_row.get("name")
    if bt_name and frappe.db.count("Bank Transaction Payments", {"parent": bt_name}):
        return True
    return False


def _get_bank_transaction_summary(bt_name: str) -> dict[str, Any] | None:
    row = frappe.db.get_value(
        "Bank Transaction",
        bt_name,
        [
            "name",
            "bank_account",
            "date",
            "deposit",
            "withdrawal",
            "currency",
            "transaction_id",
            "transaction_type",
            "reference_number",
            "description",
            "docstatus",
            "status",
            "allocated_amount",
        ],
        as_dict=True,
    )
    return dict(row) if row else None


def _lookup_identity_event(provider_tx_id: str) -> dict[str, Any] | None:
    key = identity_source_key(provider_tx_id)
    row = frappe.db.get_value(
        INTEGRATION_EVENT_DOCTYPE,
        key,
        ["name", "source_id", "status", "erp_doctype", "erp_name", "metadata_json"],
        as_dict=True,
    )
    return dict(row) if row else None


def _upsert_integration_event(
    *,
    source_key: str,
    source_type: str,
    source_id: str,
    status: str,
    erp_doctype: str,
    erp_name: str,
    metadata: dict[str, Any],
    last_error: str | None = None,
) -> str:
    """Persist durable Plaid identity or review state in RootedOps Integration Event."""
    serialized_meta = json.dumps(metadata, sort_keys=True, default=str)
    fingerprint = _sha256_hex(f"{source_key}|{erp_doctype}|{erp_name}|{serialized_meta}")
    now = now_datetime()

    if frappe.db.exists(INTEGRATION_EVENT_DOCTYPE, source_key):
        doc = frappe.get_doc(INTEGRATION_EVENT_DOCTYPE, source_key)
        doc.status = status
        doc.request_fingerprint = fingerprint
        doc.attempt_count = int(doc.attempt_count or 0) + 1
        doc.last_attempt_at = now
        if status == "Succeeded":
            doc.completed_at = now
        doc.erp_doctype = erp_doctype
        doc.erp_name = erp_name
        doc.last_error = (last_error or "")[:1000]
        doc.metadata_json = serialized_meta
        doc.save(ignore_permissions=True)
        return doc.name

    doc = frappe.get_doc(
        {
            "doctype": INTEGRATION_EVENT_DOCTYPE,
            "source_key": source_key,
            "source_system": PLAID_SOURCE_SYSTEM,
            "source_type": source_type,
            "source_id": str(source_id)[:140],
            "status": status,
            "request_fingerprint": fingerprint,
            "attempt_count": 1,
            "last_attempt_at": now,
            "completed_at": now if status == "Succeeded" else None,
            "erp_doctype": erp_doctype,
            "erp_name": erp_name,
            "last_error": (last_error or "")[:1000],
            "metadata_json": serialized_meta,
        }
    )
    doc.insert(ignore_permissions=True)
    return doc.name


def _record_identity_association(
    *,
    provider_tx_id: str,
    bank_transaction: str,
    bank_account: str,
    bank: str,
    item_fingerprint: str | None,
    storage_transaction_id: str | None,
    match_method: str,
    extra: dict[str, Any] | None = None,
) -> str:
    metadata = {
        "bank": bank,
        "bank_account": bank_account,
        "item_fingerprint": item_fingerprint,
        "storage_transaction_id": storage_transaction_id or provider_tx_id,
        "match_method": match_method,
    }
    if extra:
        metadata.update(extra)
    return _upsert_integration_event(
        source_key=identity_source_key(provider_tx_id),
        source_type=PLAID_TX_IDENTITY_TYPE,
        source_id=provider_tx_id,
        status="Succeeded",
        erp_doctype="Bank Transaction",
        erp_name=bank_transaction,
        metadata=metadata,
    )


def _record_review_exception(
    *,
    kind: str,
    bank_account: str,
    bank: str,
    provider_tx_id: str,
    reason: str,
    details: dict[str, Any] | None = None,
) -> str:
    metadata = {
        "kind": kind,
        "bank": bank,
        "bank_account": bank_account,
        "reason": reason,
    }
    if details:
        metadata.update(details)
    return _upsert_integration_event(
        source_key=review_source_key(kind, bank_account, provider_tx_id),
        source_type=PLAID_TX_REVIEW_TYPE,
        source_id=provider_tx_id,
        status="Failed",
        erp_doctype="Bank Account",
        erp_name=bank_account,
        metadata=metadata,
        last_error=reason,
    )


def _find_exact_bank_transaction(provider_tx_id: str) -> dict[str, Any] | None:
    """Resolve one non-cancelled Bank Transaction by exact case-sensitive ID.

    Checks both durable RootedOps Integration Event aliases and native
    Bank Transaction.transaction_id (raw and ``~cs-`` collision storage ID)
    using exact Python equality to avoid MariaDB case-insensitive false hits.
    """
    event = _lookup_identity_event(provider_tx_id)
    if event and event.get("erp_doctype") == "Bank Transaction" and event.get("erp_name"):
        bt = _get_bank_transaction_summary(event["erp_name"])
        if bt and int(bt.get("docstatus") or 0) != 2:
            return bt

    collision_id = _collision_storage_transaction_id(provider_tx_id)
    rows = frappe.get_all(
        "Bank Transaction",
        filters={
            "transaction_id": ["in", [provider_tx_id, collision_id]],
            "docstatus": ["!=", 2],
        },
        fields=[
            "name",
            "bank_account",
            "date",
            "deposit",
            "withdrawal",
            "currency",
            "transaction_id",
            "transaction_type",
            "reference_number",
            "description",
            "docstatus",
            "status",
            "allocated_amount",
        ],
        limit_page_length=0,
    )
    for row in rows:
        stored = str(row.get("transaction_id") or "")
        if stored == provider_tx_id or stored == collision_id:
            return dict(row)
    return None


def _existing_bank_transactions_for_account(bank_account: str) -> list[dict[str, Any]]:
    rows = frappe.get_all(
        "Bank Transaction",
        filters={"bank_account": bank_account, "docstatus": ["!=", 2]},
        fields=[
            "name",
            "bank_account",
            "date",
            "deposit",
            "withdrawal",
            "currency",
            "transaction_id",
            "transaction_type",
            "reference_number",
            "description",
            "docstatus",
            "status",
            "allocated_amount",
        ],
        order_by="date asc, name asc",
        limit_page_length=0,
    )
    result = []
    for row in rows:
        item = dict(row)
        item["date"] = str(item.get("date") or "")
        result.append(item)
    return result


def _same_item_bound_transaction_names(
    bank_account: str,
    item_fingerprint: str | None,
) -> set[str]:
    """Return Bank Transaction names already bound to this live Plaid Item.

    When an existing Bank Transaction is already bound via a durable identity
    association to the *same* live Plaid Item (with its own distinct Plaid
    ``transaction_id``), a newly arrived transaction on the same Item with the
    same date/amount/description is a legitimate second identical transaction
    (multiplicity > 1), not a relink duplicate.
    """
    if not item_fingerprint:
        return set()
    rows = frappe.get_all(
        INTEGRATION_EVENT_DOCTYPE,
        filters={
            "source_system": PLAID_SOURCE_SYSTEM,
            "source_type": PLAID_TX_IDENTITY_TYPE,
            "status": "Succeeded",
            "erp_doctype": "Bank Transaction",
        },
        fields=["erp_name", "metadata_json"],
        limit_page_length=0,
    )
    bound: set[str] = set()
    for row in rows:
        meta = _parse_json(row.get("metadata_json"))
        if (
            meta.get("bank_account") == bank_account
            and meta.get("item_fingerprint") == item_fingerprint
            and row.get("erp_name")
        ):
            bound.add(str(row["erp_name"]))
    return bound


def _all_existing_transaction_ids() -> list[str]:
    rows = frappe.get_all(
        "Bank Transaction",
        filters={"transaction_id": ["is", "set"]},
        pluck="transaction_id",
        limit_page_length=0,
    )
    return [str(val) for val in rows if val]


def _fields_changed(existing: dict[str, Any], new_fields: dict[str, Any]) -> tuple[bool, bool]:
    """Return ``(core_changed, metadata_only_changed)`` for a modified Plaid tx.

    In ERPNext Bank Transaction, only ``reference_number`` has
    ``allow_on_submit = 1``; date/deposit/withdrawal/description/type/currency
    are immutable after submission.
    """
    core_changed = any(
        [
            str(existing.get("date") or "") != str(new_fields.get("date") or ""),
            money(existing.get("deposit")) != money(new_fields.get("deposit")),
            money(existing.get("withdrawal")) != money(new_fields.get("withdrawal")),
            normalize_text(existing.get("description")) != normalize_text(new_fields.get("description")),
            normalize_text(existing.get("transaction_type"))
            != normalize_text(new_fields.get("transaction_type")),
            str(existing.get("currency") or "").strip().upper()
            != str(new_fields.get("currency") or "").strip().upper()
            and bool(new_fields.get("currency")),
        ]
    )
    ref_changed = str(existing.get("reference_number") or "").strip() != str(
        new_fields.get("reference_number") or ""
    ).strip()
    return core_changed, (ref_changed and not core_changed)


def _insert_native_bank_transaction(bank_account: str, row: dict[str, Any]) -> str:
    """Create and submit a native ERPNext Bank Transaction with Plaid tags."""
    doc = frappe.get_doc(
        {
            "doctype": "Bank Transaction",
            "date": getdate(row["date"]),
            "bank_account": bank_account,
            "deposit": float(money(row["deposit"])),
            "withdrawal": float(money(row["withdrawal"])),
            "currency": row.get("currency") or "",
            "transaction_id": row.get("storage_transaction_id") or row["transaction_id"],
            "transaction_type": row.get("transaction_type") or "",
            "reference_number": row.get("reference_number") or "",
            "description": row.get("description") or "",
        }
    )
    doc.insert()
    doc.submit()
    for tag in row.get("tags") or []:
        add_tag(tag, "Bank Transaction", doc.name)
    return doc.name


def _update_account_last_integration_date(bank_account: str, candidate_date: str | None) -> None:
    if not candidate_date:
        return
    new_dt = getdate(candidate_date)
    current = frappe.db.get_value("Bank Account", bank_account, "last_integration_date")
    if current and getdate(current) >= new_dt:
        return
    frappe.db.set_value("Bank Account", bank_account, "last_integration_date", new_dt)


def sync_plaid_item(
    bank_name: str,
    *,
    bank_account: str | None = None,
    dry_run: bool = False,
    count: int = DEFAULT_SYNC_PAGE_COUNT,
) -> dict[str, Any]:
    """Execute protected, profile-aware Plaid synchronization for one Item.

    Validates profile credentials, Item health, live account membership, and
    canonical non-duplicate Bank Account mappings at execution time under an
    exclusive serialization lock.
    """
    lock_keys = [_db_lock_name("bank", bank_name)]
    if bank_account:
        lock_keys.append(_db_lock_name("bank_account", bank_account))

    with _acquire_sync_locks(lock_keys) as acquired:
        if not acquired:
            return {
                "status": "locked",
                "bank": bank_name,
                "bank_account": bank_account,
                "dry_run": bool(dry_run),
                "message": "Concurrent Plaid synchronization already holds the lock for this account/Item.",
            }

        all_enabled_rows = _all_enabled_mapped_bank_accounts()
        validation = _validate_item_and_accounts(bank_name, all_enabled_rows=all_enabled_rows)
        if not validation["ok"]:
            raise PlaidSyncError(
                _("Plaid sync rejected for {0}: {1}").format(bank_name, validation["error"])
            )

        accounts_map: dict[str, dict[str, Any]] = dict(validation["accounts_by_integration_id"])
        if bank_account:
            explicit = frappe.db.get_value(
                "Bank Account",
                bank_account,
                ["name", "bank", "integration_id", "disabled"],
                as_dict=True,
            )
            if not explicit:
                raise PlaidSyncError(_("Bank Account {0} does not exist.").format(bank_account))
            if int(explicit.get("disabled") or 0):
                raise PlaidSyncError(_("Bank Account {0} is disabled.").format(bank_account))
            if explicit.get("bank") != bank_name:
                raise PlaidSyncError(
                    _("Bank Account {0} does not belong to Bank {1}.").format(
                        bank_account, bank_name
                    )
                )
            matching_ids = [
                acct_id for acct_id, row in accounts_map.items() if row["name"] == bank_account
            ]
            if len(matching_ids) != 1:
                raise PlaidSyncError(
                    _(
                        "Bank Account {0} is not a unique active member of current Plaid Item {1}."
                    ).format(bank_account, bank_name)
                )
            scoped_accounts_map = {matching_ids[0]: accounts_map[matching_ids[0]]}
        else:
            scoped_accounts_map = accounts_map

        if not scoped_accounts_map:
            return {
                "status": "no_eligible_accounts",
                "bank": bank_name,
                "profile": validation["profile"],
                "item_id_fingerprint": validation["item_id_fingerprint"],
                "dry_run": bool(dry_run),
                "skipped_accounts": validation["skipped"],
                "checkpoint_advanced": False,
            }

        # Advance the Item-level cursor ONLY when every active live account on
        # this Item is in scope and no live account has an ambiguous duplicate
        # mapping that could be skipped over by advancing the cursor.
        can_advance_item_cursor = (
            len(scoped_accounts_map) == len(accounts_map)
            and not validation["duplicate_live_account_ids"]
        )

        stored_cursor, stored_item_fp = _read_sync_checkpoint(bank_name)
        live_item_fp = validation["item_id_fingerprint"]
        relink_detected = bool(stored_item_fp and live_item_fp and stored_item_fp != live_item_fp)
        starting_cursor = None if relink_detected else stored_cursor

        sync_data = _fetch_all_sync_pages(
            validation["client"],
            validation["access_token"],
            starting_cursor,
            count=count,
        )

        counts: dict[str, int] = defaultdict(int)
        created_names: list[str] = []
        review_events: list[str] = []
        max_date_by_account: dict[str, str] = {}

        def _track_date(acct_name: str, tx_date: str | None) -> None:
            if not tx_date:
                return
            current_max = max_date_by_account.get(acct_name)
            if not current_max or str(tx_date) > current_max:
                max_date_by_account[acct_name] = str(tx_date)

        try:
            # 1. Process removed transactions explicitly (never silently cancel reconciled).
            for removed_tx in sync_data["removed"]:
                txid = str(removed_tx.get("transaction_id") or "").strip()
                if not txid:
                    continue
                acct_id = str(removed_tx.get("account_id") or "").strip()
                if acct_id and acct_id not in scoped_accounts_map:
                    counts["removed_unmapped_or_disabled"] += 1
                    continue

                existing_bt = _find_exact_bank_transaction(txid)
                if not existing_bt:
                    counts["removed_not_found"] += 1
                    continue

                if acct_id and existing_bt["bank_account"] != scoped_accounts_map[acct_id]["name"]:
                    counts["cross_account_conflicts"] += 1
                    if not dry_run:
                        review_events.append(
                            _record_review_exception(
                                kind="removed_conflict",
                                bank_account=scoped_accounts_map[acct_id]["name"],
                                bank=bank_name,
                                provider_tx_id=txid,
                                reason="Removed Plaid transaction ID belongs to a different Bank Account",
                                details={"existing_bank_transaction": existing_bt["name"]},
                            )
                        )
                    continue

                if _is_bank_transaction_reconciled(existing_bt):
                    counts["removed_reconciled_preserved"] += 1
                    if not dry_run:
                        review_events.append(
                            _record_review_exception(
                                kind="removed_reconciled",
                                bank_account=existing_bt["bank_account"],
                                bank=bank_name,
                                provider_tx_id=txid,
                                reason="Plaid removed a reconciled Bank Transaction; preserved unchanged for operator review",
                                details={"existing_bank_transaction": existing_bt["name"]},
                            )
                        )
                    continue

                counts["removed_cancelled"] += 1
                if not dry_run:
                    bt_doc = frappe.get_doc("Bank Transaction", existing_bt["name"])
                    if int(bt_doc.docstatus or 0) == 1:
                        bt_doc.cancel()
                    _record_identity_association(
                        provider_tx_id=txid,
                        bank_transaction=existing_bt["name"],
                        bank_account=existing_bt["bank_account"],
                        bank=bank_name,
                        item_fingerprint=live_item_fp,
                        storage_transaction_id=existing_bt.get("transaction_id"),
                        match_method="removed_cancelled",
                        extra={"removed_by_plaid": True, "cancelled": True},
                    )

            # 2. Process modified transactions explicitly.
            added_from_modified: list[dict[str, Any]] = []
            for mod_tx in sync_data["modified"]:
                if mod_tx.get("pending"):
                    counts["pending_skipped"] += 1
                    continue
                acct_id = str(mod_tx.get("account_id") or "").strip()
                if acct_id not in scoped_accounts_map:
                    counts["unmapped_or_disabled_skipped"] += 1
                    continue
                canonical_account = scoped_accounts_map[acct_id]["name"]
                txid = str(mod_tx.get("transaction_id") or "").strip()
                if not txid:
                    counts["invalid_skipped"] += 1
                    continue

                existing_bt = _find_exact_bank_transaction(txid)
                if not existing_bt:
                    # Previously pending transaction transitioning to posted.
                    added_from_modified.append(mod_tx)
                    continue

                if existing_bt["bank_account"] != canonical_account:
                    counts["cross_account_conflicts"] += 1
                    if not dry_run:
                        review_events.append(
                            _record_review_exception(
                                kind="modified_conflict",
                                bank_account=canonical_account,
                                bank=bank_name,
                                provider_tx_id=txid,
                                reason="Modified Plaid transaction ID belongs to a different Bank Account",
                                details={"existing_bank_transaction": existing_bt["name"]},
                            )
                        )
                    continue

                new_fields = plaid_bank_transaction_fields(mod_tx)
                core_changed, metadata_only_changed = _fields_changed(existing_bt, new_fields)
                _track_date(canonical_account, new_fields.get("date"))

                if not core_changed and not metadata_only_changed:
                    counts["modified_unchanged"] += 1
                    if not dry_run:
                        _record_identity_association(
                            provider_tx_id=txid,
                            bank_transaction=existing_bt["name"],
                            bank_account=canonical_account,
                            bank=bank_name,
                            item_fingerprint=live_item_fp,
                            storage_transaction_id=existing_bt.get("transaction_id"),
                            match_method="modified_unchanged",
                        )
                    continue

                if _is_bank_transaction_reconciled(existing_bt):
                    counts["modified_reconciled_preserved"] += 1
                    if not dry_run:
                        review_events.append(
                            _record_review_exception(
                                kind="modified_reconciled",
                                bank_account=canonical_account,
                                bank=bank_name,
                                provider_tx_id=txid,
                                reason="Plaid modified a reconciled Bank Transaction; preserved unchanged for operator review",
                                details={
                                    "existing_bank_transaction": existing_bt["name"],
                                    "core_changed": core_changed,
                                },
                            )
                        )
                    continue

                if metadata_only_changed:
                    counts["modified_updated"] += 1
                    if not dry_run:
                        bt_doc = frappe.get_doc("Bank Transaction", existing_bt["name"])
                        bt_doc.reference_number = new_fields["reference_number"]
                        bt_doc.save()
                        _record_identity_association(
                            provider_tx_id=txid,
                            bank_transaction=existing_bt["name"],
                            bank_account=canonical_account,
                            bank=bank_name,
                            item_fingerprint=live_item_fp,
                            storage_transaction_id=existing_bt.get("transaction_id"),
                            match_method="modified_reference_updated",
                        )
                else:
                    counts["modified_requires_review"] += 1
                    if not dry_run:
                        review_events.append(
                            _record_review_exception(
                                kind="modified_submitted",
                                bank_account=canonical_account,
                                bank=bank_name,
                                provider_tx_id=txid,
                                reason=(
                                    "Plaid modified submitted Bank Transaction core fields "
                                    "(date/amount/description); preserved for operator review"
                                ),
                                details={"existing_bank_transaction": existing_bt["name"]},
                            )
                        )

            # 3. Process added transactions (plus unrecorded posted modifications)
            # grouped by canonical Bank Account for multiplicity-aware matching.
            candidates_by_account: dict[str, list[dict[str, Any]]] = defaultdict(list)
            seen_in_batch: set[str] = set()

            for tx in list(sync_data["added"]) + added_from_modified:
                if tx.get("pending"):
                    counts["pending_skipped"] += 1
                    continue
                acct_id = str(tx.get("account_id") or "").strip()
                if acct_id not in scoped_accounts_map:
                    counts["unmapped_or_disabled_skipped"] += 1
                    continue
                canonical_account = scoped_accounts_map[acct_id]["name"]
                fields = plaid_bank_transaction_fields(tx)
                txid = str(fields.get("transaction_id") or "").strip()
                if not txid:
                    counts["invalid_skipped"] += 1
                    continue
                if txid in seen_in_batch:
                    counts["batch_duplicates_skipped"] += 1
                    continue
                seen_in_batch.add(txid)

                if money(fields["deposit"]) == Decimal("0.00") and money(fields["withdrawal"]) == Decimal("0.00"):
                    counts["zero_amount_review"] += 1
                    if not dry_run:
                        review_events.append(
                            _record_review_exception(
                                kind="zero_amount",
                                bank_account=canonical_account,
                                bank=bank_name,
                                provider_tx_id=txid,
                                reason="Plaid transaction has zero deposit and withdrawal; skipped for review",
                                details={"date": fields["date"]},
                            )
                        )
                    continue

                # Authoritative exact identity / transaction_id check first
                # (including cross-account conflict protection).
                existing_exact = _find_exact_bank_transaction(txid)
                if existing_exact:
                    if existing_exact["bank_account"] != canonical_account:
                        counts["cross_account_conflicts"] += 1
                        if not dry_run:
                            review_events.append(
                                _record_review_exception(
                                    kind="id_account_conflict",
                                    bank_account=canonical_account,
                                    bank=bank_name,
                                    provider_tx_id=txid,
                                    reason="Plaid transaction ID already belongs to a different Bank Account",
                                    details={"existing_bank_transaction": existing_exact["name"]},
                                )
                            )
                    else:
                        counts["exact_id_matched"] += 1
                        _track_date(canonical_account, fields["date"])
                        if not dry_run:
                            _record_identity_association(
                                provider_tx_id=txid,
                                bank_transaction=existing_exact["name"],
                                bank_account=canonical_account,
                                bank=bank_name,
                                item_fingerprint=live_item_fp,
                                storage_transaction_id=existing_exact.get("transaction_id"),
                                match_method="exact_transaction_id",
                            )
                    continue

                candidates_by_account[canonical_account].append(
                    {
                        "bank_account": canonical_account,
                        **fields,
                        "tags": plaid_transaction_tags(tx),
                    }
                )

            existing_tx_ids_cache: list[str] | None = None

            for canonical_account in sorted(candidates_by_account):
                account_candidates = candidates_by_account[canonical_account]
                existing_rows = _existing_bank_transactions_for_account(canonical_account)

                # Exclude existing Bank Transactions already bound to THIS SAME
                # live Plaid Item (with their own distinct transaction_ids) so
                # legitimate identical same-day, same-amount transactions are
                # preserved with full multiplicity.
                same_item_bound = _same_item_bound_transaction_names(
                    canonical_account, live_item_fp
                )
                overlap_existing = [
                    row for row in existing_rows if row["name"] not in same_item_bound
                ]

                classifications = classify_transaction_overlap(account_candidates, overlap_existing)

                # Group strong fallback matches by their existing_names set so
                # multiplicity-N relink groups pair deterministically 1-to-1.
                strong_groups: dict[tuple[str, ...], list[dict[str, Any]]] = defaultdict(list)
                new_rows: list[dict[str, Any]] = []

                for row in classifications:
                    status = row.get("status")
                    txid = row["transaction_id"]
                    if status == "exact_transaction_id_match":
                        counts["exact_id_matched"] += 1
                        _track_date(canonical_account, row["date"])
                        if not dry_run and row.get("existing_names"):
                            _record_identity_association(
                                provider_tx_id=txid,
                                bank_transaction=row["existing_names"][0],
                                bank_account=canonical_account,
                                bank=bank_name,
                                item_fingerprint=live_item_fp,
                                storage_transaction_id=txid,
                                match_method="exact_transaction_id",
                            )
                    elif status == "transaction_id_account_conflict":
                        counts["cross_account_conflicts"] += 1
                        if not dry_run:
                            review_events.append(
                                _record_review_exception(
                                    kind="id_account_conflict",
                                    bank_account=canonical_account,
                                    bank=bank_name,
                                    provider_tx_id=txid,
                                    reason="Plaid transaction ID conflict across Bank Accounts",
                                    details={"existing_names": row.get("existing_names") or []},
                                )
                            )
                    elif status == "strong_fallback_match":
                        key = tuple(sorted(row.get("existing_names") or []))
                        strong_groups[key].append(row)
                    elif status in {"secondary_fallback_match", "ambiguous_amount_date_match"}:
                        counts["ambiguous_review"] += 1
                        if not dry_run:
                            review_events.append(
                                _record_review_exception(
                                    kind="ambiguous_match",
                                    bank_account=canonical_account,
                                    bank=bank_name,
                                    provider_tx_id=txid,
                                    reason=f"Preserved for operator review ({status})",
                                    details={
                                        "status": status,
                                        "match_method": row.get("match_method"),
                                        "existing_names": sorted(row.get("existing_names") or []),
                                        "date": row["date"],
                                    },
                                )
                            )
                    elif status == "new":
                        new_rows.append(row)
                    else:
                        counts["unknown_review"] += 1
                        if not dry_run:
                            review_events.append(
                                _record_review_exception(
                                    kind="unknown_status",
                                    bank_account=canonical_account,
                                    bank=bank_name,
                                    provider_tx_id=txid,
                                    reason=f"Unexpected classification status: {status}",
                                )
                            )

                for existing_names_tuple, matched_rows in sorted(strong_groups.items()):
                    ordered_rows = sorted(matched_rows, key=lambda r: r["transaction_id"])
                    for row, existing_bt_name in zip(ordered_rows, existing_names_tuple):
                        counts["strong_overlap_aliased"] += 1
                        _track_date(canonical_account, row["date"])
                        if not dry_run:
                            existing_bt = _get_bank_transaction_summary(existing_bt_name)
                            _record_identity_association(
                                provider_tx_id=row["transaction_id"],
                                bank_transaction=existing_bt_name,
                                bank_account=canonical_account,
                                bank=bank_name,
                                item_fingerprint=live_item_fp,
                                storage_transaction_id=(
                                    existing_bt.get("transaction_id")
                                    if existing_bt
                                    else row["transaction_id"]
                                ),
                                match_method="strong_fallback_match",
                                extra={"group_multiplicity": len(ordered_rows)},
                            )

                if new_rows:
                    if existing_tx_ids_cache is None:
                        existing_tx_ids_cache = _all_existing_transaction_ids()
                    assigned = assign_db_safe_transaction_ids(
                        new_rows,
                        existing_transaction_ids=existing_tx_ids_cache,
                    )
                    for row in sorted(
                        assigned["rows"],
                        key=lambda item: (str(item.get("date") or ""), item.get("transaction_id") or ""),
                    ):
                        storage_id = row["storage_transaction_id"]
                        existing_tx_ids_cache.append(storage_id)
                        counts["created"] += 1
                        _track_date(canonical_account, row["date"])
                        if not dry_run:
                            bt_name = _insert_native_bank_transaction(canonical_account, row)
                            created_names.append(bt_name)
                            _record_identity_association(
                                provider_tx_id=row["source_transaction_id"],
                                bank_transaction=bt_name,
                                bank_account=canonical_account,
                                bank=bank_name,
                                item_fingerprint=live_item_fp,
                                storage_transaction_id=storage_id,
                                match_method="new_import",
                            )

            checkpoint_advanced = False
            if dry_run:
                frappe.db.rollback()
            else:
                for acct_name, max_dt in sorted(max_date_by_account.items()):
                    _update_account_last_integration_date(acct_name, max_dt)

                if can_advance_item_cursor and sync_data.get("next_cursor"):
                    _write_sync_checkpoint(
                        bank_name,
                        sync_data["next_cursor"],
                        live_item_fp,
                    )
                    checkpoint_advanced = True

                frappe.db.commit()

            return {
                "status": "dry_run" if dry_run else "completed",
                "bank": bank_name,
                "profile": validation["profile"],
                "item_id_fingerprint": live_item_fp,
                "relink_detected": relink_detected,
                "pages": sync_data["pages"],
                "dry_run": bool(dry_run),
                "synced_accounts": sorted(row["name"] for row in scoped_accounts_map.values()),
                "skipped_accounts": validation["skipped"],
                "counts": dict(sorted(counts.items())),
                "created_count": counts["created"],
                "created_names": created_names,
                "review_event_count": len(review_events),
                "review_events": review_events,
                "checkpoint_advanced": checkpoint_advanced,
                "next_cursor_fingerprint": _fingerprint(sync_data.get("next_cursor")),
            }
        except Exception:
            frappe.db.rollback()
            raise


def sync_plaid_item_job(bank: str, bank_account: str | None = None) -> dict[str, Any]:
    """RQ worker entrypoint for protected Plaid synchronization."""
    return sync_plaid_item(bank, bank_account=bank_account, dry_run=False)


def enqueue_protected_synchronization(
    *,
    bank: str | None = None,
    bank_account: str | None = None,
) -> dict[str, Any]:
    """Shared enqueue path used by both manual Sync Now and scheduled sync."""
    from rootedops_payroll.services.plaid_erpnext_compat import ensure_protected_plaid_scheduler

    ensure_protected_plaid_scheduler()
    plan = build_protected_sync_plan(bank=bank, bank_account=bank_account)

    queued_items: list[dict[str, Any]] = []
    for item in plan["items"]:
        target_account = bank_account if bank_account else None
        frappe.enqueue(
            "rootedops_payroll.services.plaid_sync.sync_plaid_item_job",
            bank=item["bank"],
            bank_account=target_account,
            queue="long",
        )
        queued_items.append(item)

    return {
        "queued_count": len(plan["candidates"]),
        "queued_item_count": len(queued_items),
        "queued": plan["candidates"],
        "queued_items": queued_items,
        "skipped_count": len(plan["skipped"]),
        "skipped": plan["skipped"],
    }


def automatic_synchronization() -> dict[str, Any]:
    """Protected hourly scheduled Plaid synchronization entrypoint.

    Replaces ERPNext's unprotected native automatic_synchronization so scheduled
    runs invoke the exact same protected, profile-aware path as manual Sync Now.
    """
    from rootedops_payroll.services.plaid_erpnext_compat import ensure_protected_plaid_scheduler

    ensure_protected_plaid_scheduler()
    settings = frappe.get_single("Plaid Settings")
    if int(getattr(settings, "enabled", 0) or 0) != 1 or int(
        getattr(settings, "automatic_sync", 0) or 0
    ) != 1:
        return {
            "enabled": False,
            "queued_count": 0,
            "queued_item_count": 0,
            "queued": [],
            "skipped_count": 0,
            "skipped": [],
        }
    result = enqueue_protected_synchronization()
    return {"enabled": True, **result}


def production_sync_dry_run(
    *,
    bank: str | None = None,
    bank_account: str | None = None,
) -> dict[str, Any]:
    """Run a non-mutating sync plan + dry-run preview across eligible Items."""
    plan = build_protected_sync_plan(bank=bank, bank_account=bank_account)
    previews: list[dict[str, Any]] = []
    for item in plan["items"]:
        previews.append(
            sync_plaid_item(
                item["bank"],
                bank_account=bank_account,
                dry_run=True,
            )
        )
    return {
        "dry_run": True,
        "plan": plan,
        "item_previews": previews,
    }
