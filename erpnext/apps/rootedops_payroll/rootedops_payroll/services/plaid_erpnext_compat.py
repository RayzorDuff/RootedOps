"""Compatibility helpers for ERPNext's stock Plaid UI.

Issue #7 introduced explicit Plaid Connection Profiles. ERPNext's stock
"Link a new bank account" flow still writes directly to Bank and does not know
about that custom field, while stock "Sync Now" queues every Bank Account with
an integration ID even when the account is disabled or its Bank no longer has
an access token.

This module keeps those stock UI paths safe during the transition:

* a Bank linked through the stock Plaid Settings credentials is automatically
  bound to the matching legacy-backed RootedOps profile;
* stock global synchronization is limited to active Bank Accounts whose Bank
  still has an access token and is explicitly bound to that same legacy
  credential context.

Non-legacy Plaid profiles are deliberately not sent through ERPNext's stock
synchronizer because that worker resolves the global Plaid Settings credentials
rather than the Item's RootedOps profile.
"""

from __future__ import annotations

from typing import Any

import frappe

from rootedops_payroll.services.plaid_client import get_plaid_client_for_bank

from rootedops_payroll.services.plaid_item import (
    PLAID_ACCESS_TOKEN_FIELD,
    PLAID_PROFILE_FIELD,
)
from rootedops_payroll.services.plaid_profile import (
    LEGACY_PLAID_CLIENT_ID_REF,
    LEGACY_PLAID_SECRET_REF,
)


class PlaidERPNextCompatibilityError(RuntimeError):
    """Raised when the stock ERPNext Plaid path is ambiguous or unsafe."""


UPSTREAM_PLAID_AUTO_SYNC_METHOD = (
    "erpnext.erpnext_integrations.doctype.plaid_settings."
    "plaid_settings.automatic_synchronization"
)
UPSTREAM_PLAID_ENQUEUE_METHOD = (
    "erpnext.erpnext_integrations.doctype.plaid_settings."
    "plaid_settings.enqueue_synchronization"
)
UPSTREAM_PLAID_SYNC_METHOD = (
    "erpnext.erpnext_integrations.doctype.plaid_settings."
    "plaid_settings.sync_transactions"
)
ROOTEDOPS_PLAID_AUTO_SYNC_METHOD = (
    "rootedops_payroll.services.plaid_sync.automatic_synchronization"
)
BLOCKED_UPSTREAM_PLAID_METHODS = frozenset(
    {
        UPSTREAM_PLAID_AUTO_SYNC_METHOD,
        UPSTREAM_PLAID_ENQUEUE_METHOD,
        UPSTREAM_PLAID_SYNC_METHOD,
    }
)


def ensure_protected_plaid_scheduler(doc=None, method: str | None = None) -> dict[str, Any]:
    """Keep ERPNext's unprotected native Plaid Scheduled Job Type stopped.

    Upstream ERPNext's ``automatic_synchronization`` invokes module-local
    ``enqueue_synchronization()`` directly, bypassing ``override_whitelisted_methods``.
    Stopping its Scheduled Job Type ensures only RootedOps' protected
    ``rootedops_payroll.services.plaid_sync.automatic_synchronization`` runs on
    schedule without modifying upstream ERPNext source files.
    """
    upstream_stopped = 0
    if frappe.db.exists("Scheduled Job Type", {"method": UPSTREAM_PLAID_AUTO_SYNC_METHOD}):
        rows = frappe.get_all(
            "Scheduled Job Type",
            filters={"method": UPSTREAM_PLAID_AUTO_SYNC_METHOD},
            fields=["name", "stopped"],
            limit_page_length=0,
        )
        for row in rows:
            if not int(row.get("stopped") or 0):
                frappe.db.set_value(
                    "Scheduled Job Type",
                    row["name"],
                    "stopped",
                    1,
                    update_modified=False,
                )
            upstream_stopped += 1
    return {
        "upstream_method": UPSTREAM_PLAID_AUTO_SYNC_METHOD,
        "upstream_jobs_stopped": upstream_stopped,
        "protected_method": ROOTEDOPS_PLAID_AUTO_SYNC_METHOD,
    }


def _resolved_job_method(method: Any, kwargs: dict[str, Any] | None) -> str:
    method_name = str(method or "").strip()
    if method_name in BLOCKED_UPSTREAM_PLAID_METHODS:
        return method_name

    params = kwargs if isinstance(kwargs, dict) else {}
    job_type = str(params.get("job_type") or "").strip()
    if job_type in BLOCKED_UPSTREAM_PLAID_METHODS:
        return job_type

    if method_name.endswith("run_scheduled_job") and params.get("scheduled_job_type"):
        try:
            scheduled_method = frappe.db.get_value(
                "Scheduled Job Type",
                params["scheduled_job_type"],
                "method",
            )
            if str(scheduled_method or "").strip() in BLOCKED_UPSTREAM_PLAID_METHODS:
                return str(scheduled_method).strip()
        except Exception:
            pass
    return method_name


def block_unprotected_native_plaid_job(
    method: Any = None,
    kwargs: dict[str, Any] | None = None,
    **_extra: Any,
) -> None:
    """Frappe ``before_job`` fail-closed guard against unprotected Plaid jobs."""
    target = _resolved_job_method(method, kwargs)
    if target in BLOCKED_UPSTREAM_PLAID_METHODS:
        raise PlaidERPNextCompatibilityError(
            f"Blocked unprotected upstream ERPNext Plaid job ({target}); "
            "use RootedOps protected Plaid synchronization instead."
        )


def _legacy_profile_rows() -> list[Any]:
    """Return enabled profiles backed by the stock ERPNext Plaid Settings."""
    return list(
        frappe.get_all(
            "RootedOps Plaid Connection Profile",
            filters={
                "enabled": 1,
                "client_id_secret_ref": LEGACY_PLAID_CLIENT_ID_REF,
                "secret_secret_ref": LEGACY_PLAID_SECRET_REF,
            },
            fields=["name", "is_default"],
            order_by="is_default desc, name asc",
            limit_page_length=0,
        )
    )


def get_stock_plaid_profile() -> str | None:
    """Resolve the one profile that represents ERPNext's global Plaid Settings.

    A unique default wins when multiple legacy-backed profiles exist. Otherwise
    exactly one matching profile is required. Returning None keeps a stock
    Link operation usable on installations that have not yet bootstrapped
    RootedOps profiles; an ambiguous configuration is rejected rather than
    silently assigning the wrong credential context.
    """
    rows = _legacy_profile_rows()
    if not rows:
        return None

    defaults = [row for row in rows if bool(row.get("is_default"))]
    if len(defaults) == 1:
        return defaults[0].get("name")

    if len(rows) == 1:
        return rows[0].get("name")

    raise PlaidERPNextCompatibilityError(
        "Multiple enabled RootedOps Plaid profiles reference the stock "
        "ERPNext Plaid Settings credentials and none is uniquely default."
    )


def bind_stock_linked_bank_profile(doc, method: str | None = None) -> None:
    """Populate Bank.plaid_profile during ERPNext's stock Link save.

    The stock Link flow obtains its token from the global Plaid Settings
    credentials. It therefore may only be associated with the RootedOps profile
    that explicitly references those same legacy credentials.

    Existing profile assignments are never changed.
    """
    if not getattr(doc, "meta", None) or not doc.meta.has_field(PLAID_PROFILE_FIELD):
        return
    if doc.get(PLAID_PROFILE_FIELD) or not doc.get(PLAID_ACCESS_TOKEN_FIELD):
        return

    profile = get_stock_plaid_profile()
    if profile:
        doc.set(PLAID_PROFILE_FIELD, profile)


def stock_sync_plan() -> dict[str, list[dict[str, str]]]:
    """Build a safe plan for ERPNext Plaid Settings -> Sync Now.

    This function is read-only. Disabled Bank Accounts are filtered at query
    time. Tokenless, unprofiled, and non-legacy-profile Items are reported as
    skipped rather than queued into ERPNext's global-credential synchronizer.
    """
    legacy_profiles = {row.get("name") for row in _legacy_profile_rows()}
    rows = frappe.get_all(
        "Bank Account",
        filters={
            "integration_id": ["is", "set"],
            "disabled": 0,
        },
        fields=["name", "bank", "integration_id"],
        order_by="name asc",
        limit_page_length=0,
    )

    candidates: list[dict[str, str]] = []
    skipped: list[dict[str, str]] = []

    membership_cache: dict[str, tuple[set[str] | None, str | None]] = {}

    for row in rows:
        bank_account = row.get("name")
        bank = row.get("bank")
        if not bank:
            skipped.append(
                {
                    "bank_account": bank_account,
                    "bank": "",
                    "reason": "Bank Account has no Bank",
                }
            )
            continue

        access_token = frappe.db.get_value("Bank", bank, PLAID_ACCESS_TOKEN_FIELD)
        profile = frappe.db.get_value("Bank", bank, PLAID_PROFILE_FIELD)

        if not access_token:
            skipped.append(
                {
                    "bank_account": bank_account,
                    "bank": bank,
                    "reason": "Bank has no Plaid access token",
                }
            )
            continue

        if not profile:
            skipped.append(
                {
                    "bank_account": bank_account,
                    "bank": bank,
                    "reason": "Bank has no RootedOps Plaid profile",
                }
            )
            continue

        if profile not in legacy_profiles:
            skipped.append(
                {
                    "bank_account": bank_account,
                    "bank": bank,
                    "reason": (
                        "Bank uses a non-legacy Plaid profile; stock ERPNext "
                        "synchronization is intentionally not used"
                    ),
                }
            )
            continue

        # A Plaid account ID is scoped to its Item. A Bank can still have a
        # valid token after relinking to a DIFFERENT Item, making old account
        # IDs unsafe. Fail closed on any lookup error, with one lookup per Bank.
        if bank not in membership_cache:
            try:
                token = frappe.get_doc("Bank", bank).get_password(PLAID_ACCESS_TOKEN_FIELD)
                if not token:
                    raise PlaidERPNextCompatibilityError("No readable Plaid token")
                client = get_plaid_client_for_bank(bank)
                response = client.post("/accounts/get", {"access_token": token})
                membership_cache[bank] = (
                    {a["account_id"] for a in response["accounts"] if a.get("account_id")},
                    None,
                )
            except Exception:
                # Do not expose remote errors, credentials or account metadata in
                # user-facing sync plans.
                membership_cache[bank] = (None, "Plaid account membership verification failed")
        available_ids, membership_error = membership_cache[bank]
        if membership_error:
            skipped.append({"bank_account": bank_account, "bank": bank, "reason": membership_error})
            continue
        if not row.get("integration_id") or row["integration_id"] not in available_ids:
            skipped.append({
                "bank_account": bank_account,
                "bank": bank,
                "reason": "Bank Account integration ID is absent from current Plaid Item",
            })
            continue

        candidates.append(
            {
                "bank_account": bank_account,
                "bank": bank,
                "profile": profile,
            }
        )

    # Two enabled Bank Account records pointing at the same Plaid Item/account
    # would enqueue two imports of the same real-world transactions. Refuse
    # both mappings until the operator disables or corrects the duplicate.
    mappings: dict[tuple[str, str], list[str]] = {}
    for row in rows:
        bank, account_id = row.get("bank"), row.get("integration_id")
        if bank and account_id:
            mappings.setdefault((bank, account_id), []).append(row.get("name"))
    duplicate_names = {
        name
        for names in mappings.values()
        if len(names) > 1
        for name in names
    }
    if duplicate_names:
        safe_candidates = []
        for candidate in candidates:
            if candidate["bank_account"] in duplicate_names:
                skipped.append({
                    "bank_account": candidate["bank_account"],
                    "bank": candidate["bank"],
                    "reason": "Duplicate active Plaid Item/account mapping",
                })
            else:
                safe_candidates.append(candidate)
        candidates = safe_candidates

    return {
        "candidates": candidates,
        "skipped": skipped,
    }


def enqueue_stock_compatible_synchronization(
    *,
    bank: str | None = None,
    bank_account: str | None = None,
) -> dict[str, Any]:
    """Delegate stock Sync Now to RootedOps' shared protected Plaid sync path."""
    from rootedops_payroll.services.plaid_sync import enqueue_protected_synchronization

    return enqueue_protected_synchronization(bank=bank, bank_account=bank_account)
