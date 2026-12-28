"""Salary slip notifications, separate from payroll finalization.

Finalization records one durable request per salary slip in the same transaction
as the slip itself. A Frappe background job then runs the native HRMS
notification (template, sender, PDF, password) after that transaction commits.
Nothing here changes payroll documents or accounting.
"""

from contextlib import contextmanager

import frappe
from frappe import _
from frappe.utils import add_to_date, cint, now_datetime

NOTIFICATION = "RootedOps Salary Slip Notification"
REQUESTED = "Requested"
PROCESSING = "Processing"
QUEUED = "Queued for Delivery"
FAILED = "Failed"
SKIPPED = "Skipped"
UNKNOWN = "Unknown"
JOB = "rootedops_payroll.services.notifications.process_notification"
STALE_REQUEST_MINUTES = 5
STALE_PROCESSING_MINUTES = 30


def automatic_email_enabled() -> bool:
    return bool(cint(frappe.db.get_single_value("Payroll Settings", "email_salary_slip_to_employee")))


def request_salary_slip_notification(slip, *, operator: bool = False):
    """Record a notification request; it becomes eligible when the caller commits."""
    if not operator and not automatic_email_enabled():
        return None
    if frappe.db.exists(NOTIFICATION, slip.name):
        return slip.name

    frappe.get_doc(
        {
            "doctype": NOTIFICATION,
            "salary_slip": slip.name,
            "company": slip.company,
            "employee": slip.employee,
            "status": REQUESTED,
            "operator_requested": cint(operator),
            "requested_on": now_datetime(),
        }
    ).insert(ignore_permissions=True)
    enqueue_after_commit(slip.name)
    return slip.name


def enqueue_after_commit(name: str):
    def enqueue():
        try:
            frappe.enqueue(
                JOB,
                queue="short",
                timeout=600,
                job_id=f"rootedops-salary-slip-notification::{name}",
                deduplicate=True,
                notification=name,
            )
        except Exception:
            # The request row stays; the scheduled sweep queues it again.
            frappe.logger().warning("Salary slip notification could not be queued", exc_info=True)

    frappe.db.after_commit.add(enqueue)


@contextmanager
def _queue_email_inside_this_job():
    """Run the native inner enqueue directly, so the Email Queue row is observable.

    HRMS renders the PDF and then enqueues ``frappe.sendmail`` as a second job.
    This already is a background job, so that step runs here and its result is
    committed together with the notification state.
    """
    from hrms.payroll.doctype.salary_slip import salary_slip

    original = salary_slip.enqueue

    def direct(method, queue=None, timeout=None, is_async=None, **kwargs):
        return method(**kwargs)

    salary_slip.enqueue = direct
    try:
        yield
    finally:
        salary_slip.enqueue = original


def latest_email_queue(salary_slip: str):
    rows = frappe.db.sql(
        """select name, status from `tabEmail Queue`
        where reference_doctype='Salary Slip' and reference_name=%s
        order by creation desc, name desc limit 1""",
        (salary_slip,),
        as_dict=True,
    )
    return rows[0] if rows else None


def _finish(name: str, status: str, **values):
    values.update(status=status, processed_on=now_datetime())
    frappe.db.set_value(NOTIFICATION, name, values)
    frappe.db.commit()


def process_notification(notification: str):
    """Background job: render and queue one finalized salary slip."""
    row = frappe.db.get_value(
        NOTIFICATION,
        notification,
        ["status", "attempts", "operator_requested"],
        as_dict=True,
        for_update=True,
    )
    if not row or row.status != REQUESTED:
        frappe.db.rollback()
        return
    frappe.db.set_value(
        NOTIFICATION,
        notification,
        {"status": PROCESSING, "attempts": cint(row.attempts) + 1, "processed_on": now_datetime()},
    )
    frappe.db.commit()

    try:
        if frappe.db.get_value("Salary Slip", notification, "docstatus") != 1:
            return _finish(notification, SKIPPED, last_error="The Salary Slip is not submitted.")
        if not row.operator_requested and not automatic_email_enabled():
            return _finish(notification, SKIPPED, last_error="Automatic salary slip email is disabled.")

        slip = frappe.get_doc("Salary Slip", notification)
        if not frappe.db.get_value("Employee", slip.employee, "prefered_email"):
            return _finish(notification, FAILED, last_error="The employee has no preferred email address.")

        before = latest_email_queue(notification)
        with _queue_email_inside_this_job():
            slip.email_salary_slip()
        queued = latest_email_queue(notification)
        if not queued or (before and queued.name == before.name):
            return _finish(notification, FAILED, last_error="No Email Queue entry was created.")
        _finish(notification, QUEUED, email_queue=queued.name, pdf_generated=1, last_error=None)
    except Exception as error:
        traceback = frappe.get_traceback()
        frappe.db.rollback()
        _finish(notification, FAILED, last_error=f"{type(error).__name__}: {error}"[:500])
        frappe.log_error(title="Salary slip notification failed", message=traceback)
        frappe.db.commit()


def sweep_notifications():
    """Scheduled: queue lost requests and surface jobs that died while processing."""
    for name in frappe.get_all(
        NOTIFICATION,
        filters={"status": REQUESTED, "modified": ["<", add_to_date(now_datetime(), minutes=-STALE_REQUEST_MINUTES)]},
        pluck="name",
        limit=200,
    ):
        enqueue_after_commit(name)

    for name in frappe.get_all(
        NOTIFICATION,
        filters={"status": PROCESSING, "processed_on": ["<", add_to_date(now_datetime(), minutes=-STALE_PROCESSING_MINUTES)]},
        pluck="name",
    ):
        frappe.db.set_value(
            NOTIFICATION,
            name,
            {"status": UNKNOWN, "last_error": "The job ended without recording an outcome. Review the Email Queue."},
        )
    frappe.db.commit()


def notification_statuses(salary_slips):
    if not salary_slips:
        return []
    rows = frappe.get_all(
        NOTIFICATION,
        filters={"name": ["in", salary_slips]},
        fields=["salary_slip", "status", "attempts", "last_error", "email_queue"],
    )
    for row in rows:
        # Frappe can report that SMTP accepted a message, never that it was read or delivered.
        row["email_status"] = (
            frappe.db.get_value("Email Queue", row.email_queue, "status") if row.email_queue else None
        )
    return rows


def retry_notification(salary_slip: str, *, allow_duplicate: bool = False):
    """Send a missed or failed notification again without touching payroll."""
    if frappe.db.get_value("Salary Slip", salary_slip, "docstatus") != 1:
        frappe.throw(_("Only a submitted Salary Slip can be sent."))
    if not frappe.db.exists(NOTIFICATION, salary_slip):
        frappe.throw(_("No notification exists for {0}. Use the backfill preview.").format(salary_slip))
    row = frappe.db.get_value(NOTIFICATION, salary_slip, ["status"], as_dict=True, for_update=True)

    queued = latest_email_queue(salary_slip)
    if queued and queued.status == "Error":
        # Retry the message that already exists instead of creating another one.
        frappe.db.set_value("Email Queue", queued.name, {"status": "Not Sent", "retry": 0})
        frappe.db.set_value(
            NOTIFICATION, salary_slip, {"status": QUEUED, "email_queue": queued.name, "last_error": None}
        )
        return {"salary_slip": salary_slip, "action": "requeued_email"}
    if row.status in (REQUESTED, PROCESSING) and not allow_duplicate:
        enqueue_after_commit(salary_slip)
        return {"salary_slip": salary_slip, "action": "already_pending"}
    if queued and not allow_duplicate:
        frappe.throw(
            _("Email Queue {0} for {1} is {2}. Sending again could duplicate it.").format(
                queued.name, salary_slip, queued.status
            )
        )
    frappe.db.set_value(NOTIFICATION, salary_slip, {"status": REQUESTED, "operator_requested": 1, "last_error": None})
    enqueue_after_commit(salary_slip)
    return {"salary_slip": salary_slip, "action": "requested"}


def missed_notifications(from_date, to_date, company=None):
    """Submitted slips in a pay-date range with no trace of any notification."""
    values = {"from_date": from_date, "to_date": to_date, "company": company}
    company_filter = "and slip.company=%(company)s" if company else ""
    return frappe.db.sql(
        f"""select slip.name as salary_slip, slip.company, slip.employee, slip.end_date
        from `tabSalary Slip` slip
        where slip.docstatus=1 and slip.end_date between %(from_date)s and %(to_date)s {company_filter}
          and not exists (select 1 from `tab{NOTIFICATION}` n where n.name=slip.name)
          and not exists (select 1 from `tabEmail Queue` q
                          where q.reference_doctype='Salary Slip' and q.reference_name=slip.name)
          and not exists (select 1 from `tabCommunication` c
                          where c.reference_doctype='Salary Slip' and c.reference_name=slip.name
                            and c.sent_or_received='Sent')
        order by slip.end_date, slip.name""",
        values,
        as_dict=True,
    )
