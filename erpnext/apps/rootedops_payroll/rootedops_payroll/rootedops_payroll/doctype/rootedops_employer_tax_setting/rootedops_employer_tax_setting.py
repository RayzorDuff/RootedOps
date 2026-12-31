"""One employer's Colorado payroll settings for a range of payment dates.

A new year or a new rate notice is a new record. Earlier records stay, so
earlier payrolls remain explainable.
"""

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt, getdate

from rootedops_payroll.tax import calc, rules as tax_rules


class RootedOpsEmployerTaxSetting(Document):
    def validate(self):
        start, end = getdate(self.effective_from), getdate(self.effective_to)
        if end < start or start.year != end.year:
            frappe.throw(_("A setting covers payment dates within one calendar year."))
        overlapping = frappe.get_all(
            self.doctype,
            filters={"company": self.company, "name": ["!=", self.name or ""],
                     "effective_from": ["<=", end], "effective_to": [">=", start]},
            pluck="name",
        )
        if overlapping:
            frappe.throw(_("These payment dates overlap {0}.").format(", ".join(overlapping)))
        try:
            rules = tax_rules.rules_for(start)
        except tax_rules.RulesError as exc:
            frappe.throw(str(exc))
        problems = self.problems(rules)
        if problems:
            frappe.throw("<br>".join(problems))

    def problems(self, rules):
        """Why these settings cannot be used with ``rules``."""
        found = []
        famli = rules["colorado_famli"]
        if self.famli_participation not in ("Participating", "Not participating"):
            found.append("State whether the employer participates in FAMLI.")
        elif self.famli_participation == "Participating":
            if not self.famli_employer_size:
                found.append("State the employer size for FAMLI.")
            if abs(flt(self.famli_employee_rate) - flt(famli["employee_rate_percent"])) > 0.00001:
                found.append(f"The FAMLI employee rate for {rules['tax_year']} is {famli['employee_rate_percent']}%.")
            allowed = [flt(famli["employer_rate_percent"])]
            if self.famli_employer_size == "Fewer than 10 employees":
                allowed.append(0.0)
            if not any(abs(flt(self.famli_employer_rate) - value) <= 0.00001 for value in allowed):
                found.append("The FAMLI employer rate does not match the rules for this employer size.")
        if self.ui_status not in ("Liable", "Not liable"):
            found.append("State whether the employer is liable for Colorado UI.")
        elif self.ui_status == "Liable":
            if flt(self.ui_rate) <= 0 or not self.ui_employer_account:
                found.append("Enter the UI account and the rate from this year's rate notice.")
            problem = calc.ui_component_problem(
                self.ui_rate, {name: self.get(name) for name in calc.UI_RATE_COMPONENTS})
            if problem:
                found.append(problem)
            if not rules["colorado_ui"].get("wage_base_verified") and not self.ui_wage_base_confirmed:
                found.append(
                    f"Confirm the {rules['tax_year']} UI wage base of {rules['colorado_ui']['wage_base']} "
                    "against a CDLE notice."
                )
        return found
