# Payroll tax rules and the new tax year

Payroll taxes follow the **date wages are paid**. A week worked in December and paid in January is taxed with the January year's rules, as one payment. Work dates still decide hours and weeks; the period end stays the accrual posting date.

RootedOps refuses to calculate when anything needed for the payment date is missing: statutory rules, the employer's settings for that year, or the payment date itself.

## What is stored where

| What | Where |
|---|---|
| Statutory rates, limits and withholding tables, with sources | `rootedops_payroll/tax/data/us-co-YYYY.rN.json`, reviewed in Git |
| Employer UI rate, FAMLI participation and size | **RootedOps Employer Tax Setting**, one record per employer and year or rate change |
| W-4 and DR 0004 elections | Employee |
| What a calculation used | **Tax Calculation Record** on each Salary Slip |

2026 wages may still be calculated from the original Company fields. Leave those fields as they are: they describe 2026. Later years use only setting records.

## Before the first 2027 payroll

Do this after [deploying the app](erpnext-deployment.md) and before preparing any payroll paid in 2027. Repeat steps 2 to 6 for **each** employer, Dank Mushrooms, LLC and the household employer.

1. Confirm that a **Fiscal Year** covers 2027.
2. **Record when December 2026 slips were paid.** Use the bank or payment record, not the period end. Without this, later payroll for that employee is refused. The first command only previews; nothing else on the slip or its vouchers changes.

   ```bash
   c=(sudo docker compose --env-file ./.env -f docker/docker-compose.yml)
   run() { "${c[@]}" exec -T erpnext-backend bench --site "$SITE" execute "$@"; }
   run frappe.get_all --kwargs "{'doctype': 'Salary Slip', 'filters': {'docstatus': 1, 'end_date': ['between', ['2026-12-01', '2026-12-31']]}, 'fields': ['name', 'company', 'start_date', 'end_date', 'rootedops_payment_date'], 'limit_page_length': 0}"
   run rootedops_payroll.services.tax_context.record_historical_payment_date \
     --kwargs "{'salary_slip': 'NAME', 'payment_date': 'YYYY-MM-DD', 'evidence': 'bank record reference'}"
   # repeat with 'apply': 1 after checking the preview
   ```

3. **Add the 2027 employer setting** (search for *RootedOps Employer Tax Setting*). Effective 2027-01-01 to 2027-12-31.
   - FAMLI: participating or not; size; employee rate 0.43 %; employer rate 0.43 %, or 0 with fewer than 10 employees.
   - UI: liable or not; account; the total rate and its components from that employer's **2027 rate notice**. Do not carry the 2026 rate forward.
   - Confirm the 2027 UI wage base against a CDLE publication and tick the box. The shipped value, $32,100, has not been checked against CDLE.
   - Name who verified it, when, and which notices.
   The 2027 notices for both employers give the same computed rate (non-construction, CHRT), effective January 1, 2027. Enter it separately for each:

   | Component | Field | % |
   |---|---|--:|
   | Base rate | `ui_base_rate` | 2.8500 |
   | Employment Support Fund | `ui_employment_support_rate` | 0.0352 |
   | Benefit Recovery Fund | `ui_benefit_recovery_rate` | 0.0480 |
   | UI Program Support Fund | `ui_program_support_rate` | 0.1728 |
   | Workforce Development Fund | `ui_workforce_development_rate` | 0.0640 |
   | Solvency surcharge | `ui_solvency_surcharge_rate` | not listed (0) |
   | **Total** | `ui_rate` | **3.1700** |

   Components that do not add up to the total are refused. Instead of the form, the record can be previewed and then applied from the host; repeating it changes nothing. Type the account number only on the host, never into Git or an issue:

   ```bash
   read -rsp 'UI account: ' ACCOUNT; echo
   VALUES="{'company': 'COMPANY NAME', 'effective_from': '2027-01-01', 'effective_to': '2027-12-31',
     'famli_participation': 'PARTICIPATION', 'ui_status': 'Liable', 'ui_employer_account': '$ACCOUNT',
     'ui_rate_classification': 'CHRT', 'ui_rate': 3.17, 'ui_base_rate': 2.85,
     'ui_employment_support_rate': 0.0352, 'ui_benefit_recovery_rate': 0.048,
     'ui_program_support_rate': 0.1728, 'ui_workforce_development_rate': 0.064,
     'ui_wage_base_confirmed': 0, 'verified_by': 'NAME', 'verified_on': 'YYYY-MM-DD',
     'evidence': '2027 CDLE rate notice'}"
   run rootedops_payroll.services.tax_context.configure_employer_tax_setting --kwargs "{'values': $VALUES}"
   # check the preview, then repeat with 'apply': 1
   ```

   Replace `PARTICIPATION` with `Participating` or `Not participating`, and add the FAMLI size and rates when participating. `ui_wage_base_confirmed` stays 0, and the record is refused, until the wage base is confirmed.

   After each quarter, compare the premiums before filing; this reads only:

   ```bash
   run rootedops_payroll.services.tax_context.ui_premium_reconciliation --kwargs "{'company': 'COMPANY NAME', 'year': 2027, 'quarter': 1}"
   ```

4. Review each employee's elections. A W-4 exemption from 2026 lapses on February 16, 2027. For a **2027 DR 0004**, enter 2027 as the form year, line 3 as the annual tax credit and line 4 as extra withholding. Leave an older certificate as entered: its line 3 is still extra withholding. A new W-4 without a new DR 0004 revokes an earlier DR 0004.
5. Run the read-only readiness check with the first 2027 payment date. Resolve every blocker and read every warning.

   ```bash
   run rootedops_payroll.services.tax_context.payroll_tax_readiness \
     --kwargs "{'company': 'COMPANY NAME', 'payment_date': '2027-01-04'}"
   ```

6. On each Payroll Entry, enter **Payment Date** and save before **Create / Refresh Draft Salary Slips**. Compare one slip per employer with an independent worksheet calculation before submitting.

Draft slips left from before the upgrade cannot be paid in 2027. Delete them and create them again.

## If the pay date moves

Change the Payment Date and refresh the drafts. A submitted slip keeps the date it was calculated for: an employee payment voucher dated in a different tax year is refused. If wages were actually paid in another year, cancel and amend the slip with an accountant's agreement. A correction of 2026 wages made during 2027 follows the correction rules for those forms; do not treat it as new 2027 wages without that review.

## Yearly update

1. Obtain IRS Publications 15, 15-T and 926, the SSA wage base notice, the IRS inflation procedure, Colorado DR 1098 and DR 0004, the FAMLI premium announcement and the CDLE UI notice. Record each URL, edition and SHA-256.
2. Add `us-co-YYYY.r1.json` with `"status": "draft"`. Copy the previous year and replace every value. Never edit an earlier year.
3. Check the file and read every difference against the sources:

   ```bash
   cd erpnext/apps/rootedops_payroll
   python3 -m rootedops_payroll.tax validate
   python3 -m rootedops_payroll.tax compare 2027 2028
   ```

4. Add expected amounts worked by hand from the new worksheets to `tests/test_tax_rules.py`. Do not copy results from the program.
5. Set `"status": "approved"`, then open a pull request for accountant review. Payroll acceptance must pass.
6. Deploy, add the employers' settings and run the readiness check, before the first payment of the year.

A new rate, limit or table needs only this. A new kind of calculation, such as Colorado's 2027 change from a flat rate to brackets, also needs a code change and tests.

A corrected publication gets a new revision file, `us-co-YYYY.r2.json`. Keep the earlier one. Draft slips calculated under the earlier revision must be refreshed; submitted slips are not recalculated.

## Not calculated

Review these each year; the payroll does not do them.

- **Overtime premiums.** All hours are paid at the hourly rate. Preparation warns above 40 hours in a week or 12 hours in a day.
- **FUTA** is shown in the quarterly report but not accrued or posted.
- **Household FICA threshold** ($3,100 in 2027). Social Security and Medicare are withheld from the first dollar.
- **Credit-reduction** increases to FUTA.
- The payment date of a NACHA export is not compared with the slip's tax year. Check it before upload.
- Native submission of a Salary Slip, outside the Payroll Entry buttons, skips the freshness checks.
- The event cost report estimates employer tax as one payment on its Payment Date filter.
- `erpnext/scripts/50_hourly_payroll_automation.py` is retired for periods that can be paid after 2026 and refuses them.

## Rolling back

An application rollback restores code that applies 2026 rules to any date. After rolling back, **do not prepare or submit payroll paid in 2027**. The added fields and settings can stay in the database.
