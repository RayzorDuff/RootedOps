# 2027 payroll readiness audit

Scope: `rootedops_payroll` for separately configured employers, including household-employer treatment. Baseline revision `9fb3ae8a`. Code and published government sources only; **no production data, configuration or notices were available**. Operator steps are in [payroll tax rules](../../operations/payroll-tax-rules.md).

Versions exercised by payroll acceptance: recorded production `frappe/erpnext:v16.13.0` with HRMS `be4178aa04054ceece66d2c9ea157552962bd663`; new installations use the image and HRMS pins in `scripts/host_recovery.py`. The versions actually running must be read on the host with `scripts/erpnext_image_parity.py report`.

## Findings

Severity: P0 blocks correct 2027 payroll; P1 is a compliance or accounting risk to decide in January; P2 is an improvement.

| # | Sev. | Finding | Disposition |
|---|---|---|---|
| 1 | P0 | 2026 tables, limits and flat Colorado rate applied to any date (#359) | Fixed: versioned rules by payment date |
| 2 | P0 | Year-to-date and limits followed the period end, not the payment date | Fixed |
| 3 | P0 | One set of Company rate fields, no history | Fixed: yearly employer settings; 2027 configuration is an operator action |
| 4 | P0 | Reports recalculated past quarters from current settings and grouped by posting date | Fixed: recorded calculation and payment date |
| 5 | P1 | No overtime premium is calculated, including for household employees | **Open.** Preparation warns above 40 hours a week or 12 a day. Needs accountant review of which rules apply, then implementation |
| 6 | P1 | The overnight flat $100 for 8 hours is $12.50 an hour, which appears to be below the Colorado minimum wage unless sleep time is validly excluded | **Open.** Operator and accountant decision |
| 7 | P1 | No minimum-wage check; one hourly rate per employee, no mid-period rate change; employment start and end dates are not enforced | **Open** |
| 8 | P1 | A missing W-4 gave zero federal withholding | Fixed for 2027 (treated as Single); 2026 unchanged |
| 9 | P1 | FUTA not accrued | **Open.** Shown in the quarterly report only |
| 10 | P1 | Household employer: cash-wage threshold not applied; FUTA quarterly test and Schedule H reporting not modeled | **Open.** Withholds from the first dollar |
| 11 | P1 | No W-2, W-3, Form 940 or Schedule H preparation; no separate qualified-overtime amount for reporting | **Open.** Prepare outside ERPNext |
| 12 | P2 | Additional Medicare missing | Fixed |
| 13 | P2 | The event cost report and the 2026 console script had their own tax logic | Report uses the shared rules; script refuses later pay |
| 14 | P2 | Native Salary Slip submission skips freshness checks; NACHA date is not compared with the tax year | **Open**, documented |
| 15 | P2 | Error Log can fail on an oversized title and hide the cause (#360) | Not reproduced; open. Frappe 16 already truncates titles; a case where sanitizing lengthens the truncated value was fixed in 16.35.0 ([frappe#42837](https://github.com/frappe/frappe/pull/42837)), later than the recorded production version. Confirm with the failing traceback before deciding on a platform upgrade |

## Not verified

- Colorado UI wage base for 2027 against a primary CDLE source (CDLE refused retrieval, and the rate notices do not state it). $32,100 is used on operator-supplied secondary sources.
- Employer rate notices were not examined here; actual rates belong only in ERPNext.
- FAMLI employee and employer split and the small-employer exemption against a current CDLE publication.
- 2026 values were moved from the old code unchanged. The federal weekly tables were later [checked against the 2026 Publication 15-T](us-payroll-upstream-evaluation.md#also-checked) and match; the other 2026 values were not re-checked.
- 2027 W-2/W-3 instructions were not obtained.

## Year-end close: questions for the accountant

These need the books and filings, which this audit did not have.

1. For each employer, were all December 2026 payments dated in the year they were paid? Record each slip's payment date.
2. Do 2026 Form 941 (or Schedule H) totals, state withholding returns, UI and FAMLI reports agree with submitted slips and the liability accounts?
3. Is 2026 FUTA due, and at what credit rate?
4. Was any 2026 employee over a wage limit, or any W-4 exemption or missing certificate applied?
5. Is any overtime or minimum-wage correction owed for 2026 work? Make corrections as new, reviewed entries; do not edit submitted documents.

## Historical integrity

The change adds fields and reads history; it rewrites no submitted slip or voucher. Slips without a recorded calculation are recalculated for reports as before, and keep their posting-date quarter until a payment date is recorded. Recording a date can therefore move a slip between quarters: check the preview against returns already filed. Payment dates are recovered only from a single, linked, submitted and matching payment voucher; its posting date is taken as the payment date, which holds only where vouchers are submitted for the day the money was sent. A December voucher posted before the money left the bank would not be detected.

## Salary slip email

Restored in production before this audit, according to #357. This change does not alter notification code. After deployment, confirm one notification's status; sending or backfilling needs operator approval.

## Upstream compatibility

Read from upstream repositories on 2026-12-31 (branch heads, not the deployed versions; third-party apps by README only). Latest releases seen: HRMS 16.62.1, ERPNext 16.64.2, Frappe 16.69.1. Nothing was posted upstream.

| Need | Upstream | RootedOps | Retire ours when |
|---|---|---|---|
| Federal and state withholding | None: [regional folders](https://github.com/frappe/hrms/tree/develop/hrms/regional) cover India and UAE | Rule files and calculations | A maintained US localization passes our expected-value tests, including Colorado |
| Tax by payment date | No: slabs follow the payroll period start ([salary_slip.py](https://github.com/frappe/hrms/blob/develop/hrms/payroll/doctype/salary_slip/salary_slip.py)) | Payment date and year-to-date by it | Upstream selects by payment date |
| Effective-dated slabs | Generic income tax slabs only | Versioned rules | With the item above |
| Social Security and Medicare limits, Additional Medicare | No native rule | Calculated | With withholding |
| Employer contributions and their accounting | Native in 16.x ([hrms#5415](https://github.com/frappe/hrms/pull/5415), [hrms#5271](https://github.com/frappe/hrms/pull/5271)) | Own journal previews | First candidate to evaluate after a platform upgrade |
| Overtime from check-ins | Native with multipliers ([hrms#2886](https://github.com/frappe/hrms/pull/2886)); no weekly 40-hour rule found | Warning only | Evaluate for finding 5 before writing our own |
| Form 941, W-2 | None | Quarterly report only | Not expected |
| Background salary slip email | Native on develop | Own notification records (#357) | Upstream records per-slip outcome and retry |

Third-party apps [frappe_us_payroll](https://github.com/animan1/frappe_us_payroll) (federal and Washington, GPL-3.0) and [US-Payroll](https://github.com/Bizmap-Technologies-Pvt-Ltd/US-Payroll) (MIT) were not code-audited here; neither shows the Colorado, payment-date and household coverage needed. Their source was reviewed later: see the [upstream evaluation](us-payroll-upstream-evaluation.md).

**Contribution proposal (needs operator approval before anything is sent).** Offer one generic change: let HRMS select tax slabs and year-to-date by a payroll payment date, with tests, and no organization-specific rates, names or data. Start with an issue: HRMS restricts pull requests to collaborators and is GPL-3.0; ERPNext and Frappe accept them from vouched users. US withholding tables are better kept in a localization app than proposed for core.

**Retirement strategy.** Replace one component at a time. Run it first as a read-only comparison on the same slips, then switch by effective payment date, so that one engine calculates and posts each payroll. Keep the recorded calculations and old rule files for history.
