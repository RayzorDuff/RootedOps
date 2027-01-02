"""An Error Log title that sanitizing lengthens must not lose the error (#360)."""
import unittest

from rootedops_payroll.overrides.error_log import RootedOpsErrorLogMixin, plain_title

try:
    import frappe
    # The app's own tests run on a site; the others need no Frappe at all.
    ON_A_SITE = bool(getattr(frappe.local, "db", None))
except ImportError:
    ON_A_SITE = False

# Exactly the 140 characters Frappe allows, and longer once the tag is closed or "&" is escaped.
OPEN_TAG = ("<b>Salary Slip & Payroll Entry " + "x" * 140)[:140]
LONG = '<a href="/app/salary-slip/SYNTHETIC">Synthetic slip</a> could not be submitted: ' + "a & b < c " * 30


class TooLong(Exception):
    pass


class NativeErrorLog:
    """Frappe's order of work. `length_first` is Frappe 16 before 16.35."""
    length_first = True

    def __init__(self, method, error):
        self.method, self.error = method, error

    def validate(self):
        if len(self.method) > 140:
            self.error = f"{self.method}\n{self.error}"
            self.method = self.method[:140]

    def _validate_length(self):
        if len(self.method) > 140:
            raise TooLong(self.method)

    def _sanitize_content(self, action=None):
        if "<" in self.method:
            self.method = self.method.replace("&", "&amp;") + "</b>"

    def insert(self):
        self.validate()
        steps = [self._validate_length, self._sanitize_content]
        for step in steps if self.length_first else reversed(steps):
            step()
        self._validate_length()  # the database column
        return self


class ErrorLog(RootedOpsErrorLogMixin, NativeErrorLog):
    pass


class ErrorLogTitle(unittest.TestCase):
    def test_the_error_survives_in_both_validation_orders(self):
        for length_first in (True, False):
            for title in (OPEN_TAG, LONG):
                with self.subTest(length_first=length_first, title=title[:20]):
                    native, log = NativeErrorLog(title, "Traceback: original"), ErrorLog(title, "Traceback: original")
                    native.length_first = log.length_first = length_first
                    with self.assertRaises(TooLong):
                        native.insert()
                    log.insert()
                    self.assertLessEqual(len(log.method), 140)
                    self.assertEqual(log.error, f"{title}\nTraceback: original")

    def test_a_title_that_fits_is_left_to_frappe(self):
        for title in ("Salary slip notification failed", "<b>Short</b> & safe", "y" * 300):
            native = NativeErrorLog(title, "Traceback: original").insert()
            log = ErrorLog(title, "Traceback: original").insert()
            self.assertEqual((log.method, log.error), (native.method, native.error))

    def test_the_replacement_title_has_no_markup(self):
        self.assertEqual(plain_title('<a href="/x">Slip</a> failed: 1 < 2 <b'), "Slip failed: 1 2 b")
        self.assertEqual(plain_title("<br>"), "Error")
        self.assertEqual(len(plain_title("z" * 200)), 140)


@unittest.skipUnless(ON_A_SITE, "needs a Frappe site")
class NativeErrorLogTitle(unittest.TestCase):
    """The same on the installed Frappe, its hooks and its database."""

    def setUp(self):
        frappe.db.rollback()
        self.addCleanup(frappe.db.rollback)

    def test_frappe_alone_loses_the_error(self):
        from frappe.core.doctype.error_log.error_log import ErrorLog as Native

        for title in (OPEN_TAG, LONG):
            with self.assertRaises((frappe.CharacterLengthExceededError, frappe.db.DataError)):
                Native({"doctype": "Error Log", "method": title, "error": "original"}).insert(ignore_permissions=True)
            frappe.db.rollback()

    def test_log_error_keeps_the_original(self):
        for title in (OPEN_TAG, LONG):
            name = frappe.log_error(title=title, message="Traceback\noriginal").name
            method, error = frappe.db.get_value("Error Log", name, ["method", "error"])
            self.assertLessEqual(len(method), 140)
            self.assertNotIn("<", method)
            self.assertEqual(error, f"{title}\nTraceback\noriginal")

    def test_a_deferred_entry_is_stored(self):
        from frappe.deferred_insert import insert_record

        marker = frappe.generate_hash()
        insert_record({"method": OPEN_TAG, "error": marker}, "Error Log")
        self.assertEqual(frappe.db.count("Error Log", {"error": ["like", f"%{marker}"]}), 1)


if __name__ == "__main__":
    unittest.main()
