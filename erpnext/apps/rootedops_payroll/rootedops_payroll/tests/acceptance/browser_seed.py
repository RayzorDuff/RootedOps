"""State for the browser journey and the concurrent HTTP requests."""

import json

import frappe

from rootedops_payroll.tests.acceptance import fixtures
from rootedops_payroll.tests.acceptance.lifecycle import prepare, scenario


def seed(legacy_client_script=None):
    fixtures.email_setup(True)
    frappe.db.set_single_value("System Settings", "setup_complete", 1)
    frappe.db.sql("update `tabInstalled Application` set is_setup_complete=1")

    # The browser creates its own Payroll Entry for these employees.
    firm = fixtures.company()
    people = []
    for index, worked in enumerate((False, True)):
        person = fixtures.employee(firm, f"Browser{index}")
        if worked:
            fixtures.work(person, fixtures.WEEK[0])
        people.append(person)

    concurrent_firm, _people, concurrent_entry = scenario((True, True))
    prepare(concurrent_entry)

    # Existing installations still store the earlier button script in the database.
    if legacy_client_script:
        with open(legacy_client_script, encoding="utf-8") as handle:
            script = handle.read()
        fixtures.make("Client Script", __newname="Legacy RootedOps Payroll", dt="Payroll Entry",
                      view="Form", enabled=1, script=script)

    user = frappe.get_doc("User", "Administrator")
    secret = frappe.generate_hash(length=30)
    user.api_key = frappe.generate_hash(length=15)
    user.api_secret = secret
    user.save(ignore_permissions=True)
    frappe.db.commit()
    frappe.clear_cache()

    print("SEED " + json.dumps({
        "token": f"{user.api_key}:{secret}",
        "company": firm.name,
        "payable": firm.payable,
        "checking": firm.checking,
        "cost_center": firm.cost_center,
        "employees": people,
        "start_date": fixtures.WEEK[0],
        "end_date": fixtures.WEEK[1],
        "concurrent": {"company": concurrent_firm.name, "payroll_entry": concurrent_entry},
    }))
