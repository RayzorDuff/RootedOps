"""Whitelisted protected Plaid synchronization endpoints."""

import frappe

from rootedops_payroll.services.plaid_sync import (
    build_protected_sync_plan as _build_plan,
    enqueue_protected_synchronization as _enqueue_protected_sync,
    production_sync_dry_run as _production_dry_run,
    sync_plaid_item as _sync_plaid_item,
    verify_plaid_item_sync as _verify,
)


@frappe.whitelist()
def verify_plaid_item_sync(bank_name: str, cursor: str | None = None, count: int = 1):
    """Verify profile-aware Plaid Item sync without importing or persisting data."""
    frappe.has_permission("Plaid Settings", throw=True)
    return _verify(bank_name, cursor=cursor, count=count)


@frappe.whitelist()
def get_sync_plan(bank: str | None = None, bank_account: str | None = None):
    """Return the read-only protected Plaid sync plan across all profiles."""
    frappe.has_permission("Plaid Settings", throw=True)
    return _build_plan(bank=bank, bank_account=bank_account)


@frappe.whitelist()
def dry_run_synchronization(bank: str | None = None, bank_account: str | None = None):
    """Execute a non-mutating protected Plaid synchronization dry run."""
    frappe.has_permission("Plaid Settings", throw=True)
    return _production_dry_run(bank=bank, bank_account=bank_account)


@frappe.whitelist(methods=["POST"])
def enqueue_synchronization(bank: str | None = None, bank_account: str | None = None):
    """Safely service ERPNext Plaid Settings -> Sync Now via the shared protected path."""
    frappe.has_permission("Plaid Settings", throw=True)
    return _enqueue_protected_sync(bank=bank, bank_account=bank_account)


@frappe.whitelist(methods=["POST"])
def sync_transactions(bank: str, bank_account: str | None = None):
    """Override direct RPC calls to ERPNext plaid_settings.sync_transactions."""
    frappe.has_permission("Plaid Settings", throw=True)
    return _sync_plaid_item(bank, bank_account=bank_account, dry_run=False)
