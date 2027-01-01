"""Form W-2 box amounts for one employee, from the amounts recorded on salary slips.

Nothing here imports Frappe. Amounts are what payroll recorded; a difference
from what the boxes should hold is reported, never corrected.

Sources: 2026 General Instructions for Forms W-2 and W-3, 2026 Instructions for
Schedule H, and Revenue Ruling 2025-4 (state paid family leave premiums).
"""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

# Everything RootedOps pays is taxable wages and it takes no pre-tax deductions.
# Any other component was added outside it and needs a person to classify it.
WAGE_COMPONENTS = ("Hourly Wage", "Overnight Shift Pay")
DEDUCTION_BOXES = {
    "Federal Withholding": "box_2",
    "Social Security": "box_4",
    "Medicare": "box_6",
    "Colorado Withholding": "box_17",
    "Colorado FAMLI": "famli_withheld",
}
AMOUNTS = ("box_1", "box_2", "box_3", "box_4", "box_5", "box_6", "box_16", "box_17", "famli_withheld",
           "famli_not_withheld")


def dec(value):
    return Decimal(str(value or 0))


def cents(value):
    return dec(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def famli_premiums_due(rules, wages):
    """The employee's own FAMLI premium on each payment of the year, in payment order."""
    famli = rules["colorado_famli"]
    left, due = dec(famli["wage_base"]), []
    for amount in wages:
        taxable = max(Decimal(0), min(dec(amount), left))
        left -= taxable
        due.append(cents(taxable * dec(famli["employee_rate_percent"]) / 100))
    return due


def employee_boxes(rules, slips, household=False):
    """``(boxes, problems)`` for one employee's slips paid in the rules' year.

    Each slip has ``gross_pay``, ``earnings`` and ``deductions`` as lists of
    ``(component, amount)``, and ``famli_not_withheld``: the part of the
    employee's own FAMLI premium that was not taken from pay.
    """
    boxes = dict.fromkeys(AMOUNTS, Decimal("0.00"))
    other_earnings, other_deductions, inconsistent = set(), set(), 0
    for slip in slips:
        gross = cents(slip["gross_pay"])
        boxes["box_1"] += gross
        boxes["famli_not_withheld"] += cents(slip.get("famli_not_withheld"))
        if abs(gross - sum((cents(amount) for _name, amount in slip["earnings"]), Decimal(0))) >= Decimal("0.01"):
            inconsistent += 1
        other_earnings |= {name for name, amount in slip["earnings"] if name not in WAGE_COMPONENTS and dec(amount)}
        for name, amount in slip["deductions"]:
            if name in DEDUCTION_BOXES:
                boxes[DEDUCTION_BOXES[name]] += cents(amount)
            elif dec(amount):
                other_deductions.add(name)

    problems = []
    wages = boxes["box_1"]
    base = dec(rules["social_security"]["wage_base"])
    boxes.update(box_3=min(wages, base), box_5=wages, box_16=wages)

    if inconsistent:
        problems.append(f"{inconsistent} salary slip(s) where gross pay differs from the earnings listed.")
    if other_earnings:
        problems.append(f"Counted as taxable wages: {', '.join(sorted(other_earnings))}. Confirm, or remove from the boxes.")
    if other_deductions:
        problems.append(f"Not in any box: {', '.join(sorted(other_deductions))}. Check whether it is pre-tax or needs box 12.")
    if any(boxes[name] < 0 for name in AMOUNTS):
        problems.append("A total is negative.")

    threshold = dec(rules["household"]["fica_cash_wage_threshold"])
    if household and wages < threshold:
        withheld = boxes["box_4"] + boxes["box_6"]
        boxes.update(box_3=None, box_4=None, box_5=None, box_6=None)
        if withheld:
            problems.append(
                f"Household wages are below {threshold:,.0f}, so boxes 3 to 6 stay blank. Repay the employee the "
                f"{withheld:,.2f} of Social Security and Medicare withheld.")
        if not boxes["box_2"]:
            problems.append("No W-2 is required by the IRS for this employee. Check whether Colorado needs one.")
    else:
        # Payroll rounds each slip to the cent, so the year can differ by a cent for each slip.
        tolerance = Decimal("0.01") * max(1, len(slips))
        medicare = rules["medicare"]
        extra = max(Decimal(0), wages - dec(medicare["additional_threshold"])) * dec(medicare["additional_rate"])
        for box, label, expected in (
            ("box_4", "Social Security", boxes["box_3"] * dec(rules["social_security"]["rate"])),
            ("box_6", "Medicare", wages * dec(medicare["rate"]) + extra),
        ):
            if abs(boxes[box] - expected) > tolerance:
                problems.append(f"{label} withheld is {boxes[box]:,.2f}; these wages call for {cents(expected):,.2f}.")

    if boxes["famli_not_withheld"]:
        days = sorted(str(slip["paid_on"]) for slip in slips if cents(slip.get("famli_not_withheld")))
        problems.append(
            f"FAMLI was not withheld on {len(days)} salary slip(s) dated {days[0]} to {days[-1]}; the employee's share is "
            f"{boxes['famli_not_withheld']:,.2f}. If the employer paid it, the IRS counts it as wages in boxes 1, 3 and 5. "
            "It is not included here.")
    return boxes, problems
