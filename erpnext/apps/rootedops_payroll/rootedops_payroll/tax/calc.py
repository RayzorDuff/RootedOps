"""Deterministic payroll tax calculations for one payment.

Each function follows the line numbering of the official worksheet it
implements. ``money`` rounds to cents; the caller may supply the accounting
system's rounding.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from .rules import RulesError


def money(value) -> float:
    return float(Decimal(repr(float(value))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _row(rows, amount):
    """The last row whose "at least" threshold the amount reaches."""
    chosen = rows[0]
    for row in rows:
        if amount >= float(row[0]):
            chosen = row
    return chosen


UI_RATE_COMPONENTS = (
    "ui_base_rate", "ui_employment_support_rate", "ui_benefit_recovery_rate",
    "ui_program_support_rate", "ui_workforce_development_rate", "ui_solvency_surcharge_rate",
)


def ui_component_problem(total_rate, components):
    """The notice's components, when entered, must add up to its total rate."""
    values = [Decimal(str(value or 0)) for value in components.values()]
    if not any(values):
        return None
    difference = sum(values) - Decimal(str(total_rate or 0))
    if abs(difference) >= Decimal("0.00005"):
        return f"The UI rate components add up to {sum(values):.4f}%, not the total rate {float(total_rate or 0):.4f}%."
    return None


def ui_premium_reconciliation(total_rate, components, taxable, sum_of_payments, money=money):
    """Compare per-payment premiums with the rate applied once to the quarter."""
    on_quarter = money(float(taxable) * float(total_rate) / 100.0)
    return {
        "total_rate": total_rate,
        "taxable_wages": money(taxable),
        "premium_on_quarter_total": on_quarter,
        "sum_of_payment_premiums": money(sum_of_payments),
        "rounding_difference": money(on_quarter - float(sum_of_payments)),
        # Each is rounded by itself, so these may not add up to the total to the cent.
        "components": {name: money(float(taxable) * float(rate) / 100.0) for name, rate in components.items()},
    }


def capped_wages(gross, ytd_before, wage_base, money=money) -> float:
    """The part of this payment still under an annual wage limit."""
    remaining = max(0.0, float(wage_base) - float(ytd_before or 0))
    return money(min(max(0.0, float(gross)), remaining))


def social_security(rules, gross, ytd_before, money=money) -> float:
    """Employee and employer shares are equal and each use this amount."""
    section = rules["social_security"]
    remaining = max(0.0, float(section["wage_base"]) - float(ytd_before or 0))
    return money(min(float(gross), remaining) * float(section["rate"]))


def medicare_employer(rules, gross, money=money) -> float:
    return money(float(gross) * float(rules["medicare"]["rate"]))


def medicare_employee(rules, gross, ytd_before=0, money=money) -> float:
    """Includes Additional Medicare on wages over the yearly withholding threshold."""
    section = rules["medicare"]
    gross, ytd = float(gross), float(ytd_before or 0)
    over = max(0.0, ytd + gross - max(ytd, float(section["additional_threshold"])))
    base = money(gross * float(section["rate"]))
    return money(base + money(over * float(section["additional_rate"]))) if over else base


def futa(rules, gross, ytd_before, money=money) -> float:
    """Net FUTA after the full state credit; not reduced for a credit reduction state."""
    section = rules["futa"]
    rate = float(section["rate"]) - float(section["maximum_state_credit"])
    return money(capped_wages(gross, ytd_before, section["wage_base"], money) * rate)


def federal_withholding(rules, gross, pay_periods, filing_status, certificate, money=money) -> dict:
    """IRS Publication 15-T, Forms W-4 from 2020 or later.

    ``weekly_percentage`` is Worksheet 4 with the weekly tables;
    ``annual_percentage`` is Worksheet 1A for automated payroll systems.
    """
    section = rules["federal_withholding"]
    schedule = "step2" if certificate.get("step2_checked") else "standard"
    rows = section["tables"][schedule][filing_status]
    step3 = money(certificate.get("step3_annual_credits") or 0)
    step4a = money(certificate.get("step4a_other_income") or 0)
    step4b = money(certificate.get("step4b_deductions") or 0)
    step4c = money(certificate.get("step4c_extra_withholding") or 0)
    detail = {"method": section["method"], "filing_status": filing_status, "schedule": schedule,
              "line_1a_gross": money(gross), "pay_periods": pay_periods}

    if section["method"] == "weekly_percentage":
        if pay_periods != 52:
            raise RulesError("These federal tables cover weekly payroll only.")
        adjusted = money(money(gross) + money(step4a / pay_periods))
        adjusted = max(0.0, money(adjusted - money(step4b / pay_periods)))
        lower, base, rate, over = _row(rows, adjusted)
        tentative = money(float(base) + money(money(adjusted - float(over)) * float(rate)))
        detail["line_1h_adjusted_wage_amount"] = adjusted
    else:
        annual = money(money(gross) * pay_periods)
        standard = 0.0
        if schedule == "standard":
            standard = float(section["step_1g"]["married_filing_jointly" if filing_status == "married_filing_jointly" else "other"])
        adjusted = max(0.0, money(money(annual + step4a) - money(step4b + standard)))
        lower, base, rate, over = _row(rows, adjusted)
        tentative_annual = money(float(base) + money(money(adjusted - float(over)) * float(rate)))
        tentative = money(tentative_annual / pay_periods)
        detail.update(line_1c_annualized=annual, line_1g_standard=standard,
                      line_1i_adjusted_annual_wage=adjusted, line_2g_annual_tax=tentative_annual)

    after_credits = max(0.0, money(tentative - money(step3 / pay_periods)))
    result = max(0.0, money(after_credits + step4c))
    detail.update(row=[lower, base, rate, over], tentative=tentative, after_credits=after_credits,
                  step4c_extra_withholding=step4c, withholding=result)
    return {"withholding": result, "detail": detail}


def colorado_withholding(rules, gross, pay_periods, filing_status, certificate, money=money) -> dict:
    """Colorado DR 1098 for the rules' year.

    ``certificate`` keeps each DR 0004 field with the meaning of the form year it
    was signed for: ``form_year`` 2027 or later uses ``line3_credit`` (annual tax
    credit allowance) and ``line4_additional``; earlier certificates use
    ``line3_additional`` (extra withholding per period).
    """
    section = rules["colorado_withholding"]
    annual = money(money(gross) * pay_periods)
    override = certificate.get("line2_override")
    subtraction = (money(certificate.get("line2") or 0) if override
                   else float(section["default_subtraction"][filing_status]))
    taxable = max(0.0, money(annual - subtraction))
    new_form = int(certificate.get("form_year") or 0) >= 2027
    additional = money((certificate.get("line4_additional") if new_form else certificate.get("line3_additional")) or 0)
    credit = 0.0

    if section["method"] == "flat":
        tax = money(taxable * float(section["rate"]))
    else:
        credit = money(certificate.get("line3_credit") or 0) if new_form else 0.0
        _low, base, rate, subtract = _row(section["brackets"], taxable)
        tax = money(float(base) + money(max(0.0, taxable - float(subtract)) * float(rate)))

    net = max(0.0, money(tax - credit))
    result = max(0.0, money(money(net / pay_periods) + additional))
    detail = {"method": section["method"], "filing_status": filing_status, "certificate_form_year": certificate.get("form_year") or None,
              "line_1c_annualized_wages": annual, "subtraction_amount": subtraction, "subtraction_override_used": int(bool(override)),
              "adjusted_annual_wages": taxable, "annual_tax": tax, "tax_credit_allowance": credit,
              "additional_withholding": additional, "withholding": result}
    return {"withholding": result, "detail": detail}
