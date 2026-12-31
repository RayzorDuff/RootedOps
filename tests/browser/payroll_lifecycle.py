"""Browser journey and concurrent requests against a disposable ERPNext site.

    python tests/browser/payroll_lifecycle.py http://payroll.localhost:8099 seed.json results/
"""

import json
import pathlib
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from playwright.sync_api import expect, sync_playwright

API = "rootedops_payroll.api.payroll_entry_actions."
STEPS = (
    "submit_draft_salary_slips",
    "create_consolidated_draft_journal_entry",
    "create_employee_payment_draft_journal_entry",
    "create_tax_reserve_transfer_draft_journal_entry",
)


def call(base, token, method, **values):
    request = urllib.request.Request(
        f"{base}/api/method/{method}",
        data=urllib.parse.urlencode(values).encode(),
        headers={"Authorization": f"token {token}", "Accept": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=120) as response:
        return json.load(response).get("message")


def rows(base, token, doctype, filters, fields=("name",)):
    return call(base, token, "frappe.client.get_list", doctype=doctype, filters=json.dumps(filters),
                fields=json.dumps(list(fields)), limit_page_length=100)


def vouchers(base, token, company):
    return sorted(row["name"] for row in rows(base, token, "Journal Entry",
                                              {"company": company, "docstatus": ["!=", 2]}))


def concurrent_finalization(base, seed):
    """PAY-13: two operators finalize the same Payroll Entry at once."""
    entry = seed["concurrent"]["payroll_entry"]
    failures = []

    def operator():
        for step in STEPS:
            try:
                call(base, seed["token"], API + step, payroll_entry_name=entry)
            except urllib.error.HTTPError as error:
                failures.append(f"{step}: {error.code} {error.read()[-600:]!r}")
                return

    threads = [threading.Thread(target=operator) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not failures, failures
    company = seed["concurrent"]["company"]
    # One accrual, one payment for each of two employees, one reserve transfer.
    assert len(vouchers(base, seed["token"], company)) == 4, vouchers(base, seed["token"], company)
    slips = rows(base, seed["token"], "Salary Slip", {"company": company, "docstatus": 1}, ("name", "employee"))
    assert len(slips) == len({row["employee"] for row in slips}) == 2, slips
    print("PASS PAY-13 concurrent finalization")


def ready(base, token):
    """Readiness is a served application request, not a healthy container."""
    for _attempt in range(60):
        try:
            if call(base, token, "frappe.auth.get_logged_user") == "Administrator":
                return
        except (urllib.error.URLError, ConnectionError):
            pass
        time.sleep(2)
    raise AssertionError("The ERPNext API did not become ready")


def step(label):
    print(f"STEP {label}", flush=True)


def bounded(page, function, arg=None, seconds=90):
    """page.evaluate has no timeout of its own: fail instead of waiting on a promise forever."""
    return page.evaluate(
        f"""(arg) => Promise.race([
            Promise.resolve(({function})(arg)),
            new Promise((_, reject) => setTimeout(() => reject(new Error(
                'No answer after {seconds}s. Shown: '
                + [...document.querySelectorAll('.modal.show, .desk-alert')].map((el) => el.innerText).join(' | ')
            )), {seconds * 1000}))
        ])""",
        arg,
    )


def close_dialogs(page):
    """A dialog ignores a close while it is still fading in, so repeat until none is left."""
    for _attempt in range(50):
        page.wait_for_timeout(400)
        if not page.locator(".modal:visible").count():
            return
        bounded(page, "() => { frappe.hide_msgprint(true); $('.modal.show').modal('hide'); }")
    raise AssertionError("A dialog could not be closed")


def run_button(page, label):
    step(label)
    close_dialogs(page)
    group = page.locator(".inner-group-button:visible", has_text="RootedOps Payroll")
    group.locator("button").first.click()
    item = page.get_by_text(label, exact=True).filter(visible=True)
    expect(item).to_have_count(1)
    item.click()


def dialog(page, title):
    modal = page.locator(".modal.show", has=page.locator(".modal-title", has_text=title))
    expect(modal).to_be_visible(timeout=90000)
    return modal.locator(".modal-body").inner_text()


def journey(base, seed, output):
    token = seed["token"]
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 1000}, locale="en-US")
        console = []
        page.on("console", lambda message: console.append(f"{message.type}: {message.text}"))
        page.on("pageerror", lambda error: console.append(f"pageerror: {error}"))
        try:
            login = page.request.post(f"{base}/api/method/login",
                                      form={"usr": "Administrator", "pwd": "synthetic-ci-only"})
            assert login.ok, login.status
            page.goto(f"{base}/app/payroll-entry", wait_until="domcontentloaded")
            page.wait_for_function("window.frappe && frappe.new_doc && frappe.boot", timeout=90000)

            # 1-3: open a Payroll Entry, choose company, period and employees.
            # Start a new one only after the list has finished loading, or it can replace the form.
            expect(page.get_by_role("button", name="Add Payroll Entry").first).to_be_visible(timeout=90000)
            page.wait_for_load_state("networkidle")
            page.evaluate("frappe.new_doc('Payroll Entry')")
            page.wait_for_function(
                "window.cur_frm && cur_frm.doctype === 'Payroll Entry' && cur_frm.is_new()"
                " && cur_frm.fields_dict.company && cur_frm.fields_dict.employees"
                " && frappe.get_route()[0] === 'Form'",
                timeout=90000,
            )
            page.wait_for_load_state("networkidle")
            step("fill and save a new Payroll Entry")
            bounded(
                page,
                """async (seed) => {
                    for (const [field, value] of Object.entries({
                        company: seed.company, payroll_frequency: 'Weekly', posting_date: seed.end_date, rootedops_payment_date: seed.end_date,
                        start_date: seed.start_date, end_date: seed.end_date, currency: 'USD', exchange_rate: 1,
                        cost_center: seed.cost_center, payroll_payable_account: seed.payable,
                        payment_account: seed.checking
                    })) {
                        await cur_frm.set_value(field, value);
                        await frappe.after_ajax();
                    }
                    cur_frm.set_value('end_date', seed.end_date);
                    await frappe.after_ajax();
                    cur_frm.clear_table('employees');
                    seed.employees.forEach((employee) => cur_frm.add_child('employees', { employee }));
                    cur_frm.refresh_field('employees');
                    await cur_frm.save();
                }""",
                seed,
            )
            page.wait_for_function("!cur_frm.is_new() && !cur_frm.is_dirty()", timeout=60000)
            entry = page.evaluate("cur_frm.doc.name")
            saved = rows(base, token, "Payroll Entry", {"name": entry}, ("name", "company"))
            assert saved == [{"name": entry, "company": seed["company"]}], (entry, saved)
            page.goto(f"{base}/app/payroll-entry/{urllib.parse.quote(entry)}")
            page.wait_for_function(
                "(name) => window.cur_frm && cur_frm.doc.name === name && cur_frm.fields_dict.employees",
                arg=entry, timeout=90000,
            )

            # 4-5: prepare and review.
            run_button(page, "Create / Refresh Draft Salary Slips")
            assert "Salary Slips: 2" in dialog(page, "Draft Salary Slips Created")
            run_button(page, "Preview Attendance Payroll")
            assert "55.00" in dialog(page, "Attendance Payroll Preview")

            # 6-8: finalize and inspect the vouchers.
            run_button(page, "Finalize Payroll (Safe)")
            text = dialog(page, "Payroll Finalized")
            books = vouchers(base, token, seed["company"])
            assert len(books) == 3, books
            payments = rows(base, token, "Journal Entry",
                            {"company": seed["company"], "rootedops_payroll_payment_salary_slip": ["is", "set"]})
            # PAY-19: the individual payment voucher is named in the result.
            assert len(payments) == 1 and payments[0]["name"] in text, (payments, text)
            for name in books:
                assert name in text, (name, text)
            page.screenshot(path=str(output / "finalized.png"), full_page=True)

            # 9: notification processing is separate and completes on the worker.
            slips = [row["name"] for row in rows(base, token, "Salary Slip",
                                                 {"company": seed["company"], "docstatus": 1})]
            assert len(slips) == 2, slips
            statuses = []
            for _attempt in range(60):
                statuses = rows(base, token, "RootedOps Salary Slip Notification",
                                {"salary_slip": ["in", slips]}, ("salary_slip", "status", "last_error"))
                if len(statuses) == 2 and {row["status"] for row in statuses} == {"Queued for Delivery"}:
                    break
                time.sleep(2)
            assert {row["status"] for row in statuses} == {"Queued for Delivery"}, statuses

            # PAY-20: the open form is current and saves without a timestamp error.
            close_dialogs(page)
            step("save the open form again")
            bounded(page, "async () => { cur_frm.dirty(); await cur_frm.save(); }")
            expect(page.locator(".modal.show", has_text="has been modified")).to_have_count(0)

            # 10: repeating the workflow changes nothing.
            run_button(page, "Finalize Payroll (Safe)")
            assert "Salary Slips Already Submitted: 2" in dialog(page, "Payroll Finalized")
            assert vouchers(base, token, seed["company"]) == books

            close_dialogs(page)
            step("reload and read the lifecycle panel")
            page.reload()
            panel = page.locator(".rootedops-lifecycle")
            panel.wait_for(state="attached", timeout=60000)
            content = panel.text_content()
            assert "2 of 2" in content and "2 queued for delivery" in content, content
            assert call(base, token, "frappe.client.get_value", doctype="Payroll Entry", filters=entry,
                        fieldname="docstatus")["docstatus"] == 0
            print("PASS browser journey, PAY-16, PAY-19, PAY-20")

            step("open the employer's tax settings from the Company")
            close_dialogs(page)
            page.goto(f"{base}/app/company/{urllib.parse.quote(seed['company'])}")
            page.wait_for_function(
                "(name) => window.cur_frm && cur_frm.doctype === 'Company' && cur_frm.doc.name === name",
                arg=seed["company"], timeout=90000)
            page.wait_for_load_state("networkidle")
            fields = page.evaluate("""() => ['rootedops_colorado_ui_employer_account', 'rootedops_colorado_ui_rate']
                .map((name) => cur_frm.fields_dict[name].df.read_only || 0)""")
            assert fields == [0, 1], fields
            group = page.locator(".inner-group-button:visible", has_text="RootedOps Payroll")
            group.locator("button").first.click()
            page.get_by_text("Prepare a Tax Year", exact=True).filter(visible=True).click()
            prompt = page.locator(".modal.show", has=page.locator(".modal-title", has_text="Prepare a Tax Year"))
            prompt.locator("input[data-fieldname=year]").fill("2027")
            prompt.get_by_role("button", name="Submit").click()
            page.wait_for_function(
                "window.cur_frm && cur_frm.doctype === 'RootedOps Employer Tax Setting' && !cur_frm.is_new()",
                timeout=90000)
            shown = page.evaluate("""() => [cur_frm.fields_dict.ui_employer_account.df.hidden,
                cur_frm.fields_dict.famli_employee_rate.df.read_only, cur_frm.doc.company]""")
            assert shown == [1, 1, seed["company"]], shown
            page.screenshot(path=str(output / "tax-setting.png"), full_page=True)
            print("PASS employer tax setting navigation")
        except Exception:
            page.screenshot(path=str(output / "failure.png"), full_page=True)
            raise
        finally:
            (output / "browser-console.log").write_text("\n".join(console))
            browser.close()


def main(base, seed_path, output_path):
    seed = json.loads(pathlib.Path(seed_path).read_text())
    output = pathlib.Path(output_path)
    output.mkdir(parents=True, exist_ok=True)
    ready(base, seed["token"])
    concurrent_finalization(base, seed)
    journey(base, seed, output)


if __name__ == "__main__":
    main(*sys.argv[1:])
