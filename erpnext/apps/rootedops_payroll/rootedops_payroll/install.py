from rootedops_payroll.services import tax_context
from rootedops_payroll.services.payroll_entry_fields import ensure_payroll_entry_custom_fields
from rootedops_payroll.services.employee_payments import ensure_employee_payment_custom_fields
from rootedops_payroll.services.plaid_erpnext_compat import ensure_protected_plaid_scheduler
from rootedops_payroll.services.plaid_item import ensure_plaid_item_custom_fields
from rootedops_payroll.services.payroll_engine import ensure_employee_tax_profile_custom_fields
from rootedops_payroll.services.tax_compliance import ensure_tax_payment_custom_fields


def after_migrate():
    tax_context.ensure_custom_fields()
    ensure_employee_tax_profile_custom_fields()
    ensure_payroll_entry_custom_fields()
    ensure_employee_payment_custom_fields()
    ensure_tax_payment_custom_fields()
    ensure_plaid_item_custom_fields()
    ensure_protected_plaid_scheduler()
