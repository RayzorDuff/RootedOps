# Payroll tax rules and the new tax year

Payroll taxes follow the **date wages are paid**. A week worked in December and paid in January is taxed with the January year's rules, as one payment. Work dates still decide hours and weeks; the period end stays the accrual posting date.

RootedOps refuses to calculate when anything needed for the payment date is missing: statutory rules, the employer's settings for that year, or the payment date itself.

## What is stored where

| What | Where |
|---|---|
| Statutory rates, limits and withholding tables, with sources | `rootedops_payroll/tax/data/us-co-YYYY.rN.json`, reviewed in Git |
| UI employer account (registration) | **Company** → *Colorado Unemployment Insurance Registration* |
| Employer UI rate and components, FAMLI participation, size and elections | **RootedOps Employer Tax Setting**, one record per employer and year or rate change |
| W-4 and DR 0004 elections | Employee |
| What a calculation used | **Tax Calculation Record** on each Salary Slip |

On the Company, **RootedOps Payroll → Payroll Tax Settings** lists every year's record and **Prepare a Tax Year** opens or starts one.

The Company fields marked *Historical 2026* are read only. Payroll calculated from them has no calculation record, so changing them would restate its reports; they cannot be changed once a 2026 slip is submitted. Later years use only setting records.

### The UI employer account

Enter it once, on the Company, including leading zeros. A setting saved by an earlier version keeps a hidden copy that is never used. Upgrading fills a blank Company value when all its copies agree, and never replaces a value. Check the copies; no account number is shown:

```bash
run rootedops_payroll.services.employer_registration.ui_registration_preflight
```

`differs` means a hidden copy is not the Company value, which is the one used. Verify the Company value against the registration, correct it there if needed, then stop the warning with `confirm_ui_registration` (`--kwargs "{'company': 'COMPANY NAME', 'apply': 1}"`; without `apply` it previews).

## Commands

Run on the ERPNext host from the deployed checkout. `SITE` is the ERPNext site name.

```bash
c=(sudo docker compose --env-file ./.env -f docker/docker-compose.yml)
run() { "${c[@]}" exec -T erpnext-backend bench --site "$SITE" execute "$@"; }
```

## Payment dates of earlier salary slips

A submitted slip from before payment dates were recorded needs one if it had wages in a December that could belong to either year; until then, later payroll for that employee is refused. A slip with no wages at all (nothing earned, deducted or paid, and no payment voucher) needs none. A slip with gross pay and zero net pay still needs one.

Preview. This changes nothing:

```bash
run rootedops_payroll.services.payment_recovery.recover_historical_payment_dates --kwargs "{'company': 'COMPANY NAME'}"
```

| Status | Meaning | What to do |
|---|---|---|
| `ready` | One submitted payment voucher is linked to the slip, names the employee, clears payroll payable by exactly the net pay and was not reversed | Check the proposed date, then apply |
| `needs_confirmation` | The voucher matches but its posting date may not be the day paid (another calendar year, a different reference date, or a report would move to another quarter) | Check the bank record, then record individually |
| `candidate` | A voucher without a slip link matches the company, amount, period and employee | Confirm it is this payment, then record individually |
| `conflict` | More than one voucher, or the linked voucher does not match | Resolve in accounting first |
| `unmatched` | Only a draft or cancelled voucher, or none | Find the payment evidence, then record individually |
| `zero_wage` | No wages were due | Nothing |

Apply records the `ready` rows only, with a comment naming the voucher. It uses the voucher's posting date, so apply it only where vouchers are submitted for the day the money was sent. Repeating it changes nothing. No amount, voucher or ledger entry changes and nothing is paid.

```bash
run rootedops_payroll.services.payment_recovery.recover_historical_payment_dates --kwargs "{'company': 'COMPANY NAME', 'apply': 1}"
```

Record any other slip with its own evidence (the first command previews; add `'apply': 1` to record):

```bash
run rootedops_payroll.services.tax_context.record_historical_payment_date \
  --kwargs "{'salary_slip': 'NAME', 'payment_date': 'YYYY-MM-DD', 'evidence': 'bank record reference'}"
```

A recorded date decides which quarter's reports include the slip. Compare with returns already filed.

## Fiscal Years

ERPNext refuses to record a document whose date no Fiscal Year covers. Its daily scheduler creates next year's only on the day exactly three days before the current one ends (28 December for a calendar year), in the site's time zone. If the scheduler is stopped that day, nothing creates it later. Commerce dates orders and cash receipts in UTC, so from the evening of 31 December in Colorado they already need the new year.

Check in early December, and again before New Year. This reads only:

```bash
docker compose -f docker/docker-compose.yml exec -T erpnext-backend \
  bash -c 'cd sites && ../env/bin/python - "$@"' _ SITE < scripts/check_fiscal_year_readiness.py
```

It exits non-zero and lists each company and date without an enabled Fiscal Year in the next 60 days. Creating one is an accounting change: in ERPNext, add a **Fiscal Year** for 1 January to 31 December, with the same companies as the current one.

## Before the first 2027 payroll

Do this after [deploying the app](erpnext-deployment.md) and before preparing any payroll paid in 2027. Repeat steps 2 to 6 for **each** employer; settings are never shared between employers.

1. Confirm that a **Fiscal Year** covers 2027: see [Fiscal Years](#fiscal-years).
2. Record [payment dates of earlier salary slips](#payment-dates-of-earlier-salary-slips).
3. **Add the 2027 employer setting** (search for *RootedOps Employer Tax Setting*). Effective 2027-01-01 to 2027-12-31.
   - FAMLI: participating or not, and size. The statewide rates fill from the year's rules; with fewer than 10 employees the employer rate is 0 unless paid voluntarily.
   - UI: liable or not (the account is on the Company); the total rate and its components from that employer's **2027 rate notice**. Do not carry the 2026 rate forward.
   - The 2027 UI wage base is $32,100 ($30,600 for 2026). It comes from [Paychex](https://www.paychex.com/state-resources/colorado) and [HUB](https://hubiq.com/resources/regulatory-watch/colorado/unemployment-chargeable-wage-limit-2027); **confirmation against a CDLE publication is outstanding**. Readiness warns until the box on the setting is ticked.
   - Name who verified it, when, and which notices.

   Take every value from that employer's own notice. Actual rates live only in ERPNext, never in this repository. The fields and a **synthetic** example:

   | Component | Field | Example % |
   |---|---|--:|
   | Base rate | `ui_base_rate` | 2.13 |
   | Employment Support Fund | `ui_employment_support_rate` | 0.10 |
   | Benefit Recovery Fund | `ui_benefit_recovery_rate` | 0.05 |
   | UI Program Support Fund | `ui_program_support_rate` | 0.20 |
   | Workforce Development Fund | `ui_workforce_development_rate` | 0.15 |
   | Solvency surcharge | `ui_solvency_surcharge_rate` | 0 when not listed |
   | **Total** | `ui_rate` | **2.63** |

   Components that do not add up to the total are refused. Instead of the form, the record can be previewed and then applied from the host; repeating it changes nothing:

   ```bash
   VALUES="{'company': 'COMPANY NAME', 'effective_from': '2027-01-01', 'effective_to': '2027-12-31',
     'famli_participation': 'PARTICIPATION', 'ui_status': 'Liable',
     'ui_rate_classification': 'CLASSIFICATION', 'ui_rate': 2.63, 'ui_base_rate': 2.13,
     'ui_employment_support_rate': 0.1, 'ui_benefit_recovery_rate': 0.05,
     'ui_program_support_rate': 0.2, 'ui_workforce_development_rate': 0.15,
     'verified_by': 'NAME', 'verified_on': 'YYYY-MM-DD',
     'evidence': 'Rate notice for the year'}"
   run rootedops_payroll.services.tax_context.configure_employer_tax_setting --kwargs "{'values': $VALUES}"
   # check the preview, then repeat with 'apply': 1
   ```

   Replace `PARTICIPATION` with `Participating` or `Not participating`, and add `famli_employer_size` when participating. The numbers shown are synthetic; use the employer's own notice.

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

### Each employer, when the new rules are installed

On the Company, choose **RootedOps Payroll → Prepare a Tax Year** (or **Prepare Next Year** on a setting). It carries forward FAMLI participation, size and elections and UI liability, fills that year's statewide rates and leaves blank what comes from the new notice: the UI rate and its components, and who verified it. Review the carried elections, enter those values and save. Nothing is saved until you do, and no registration or statewide rate is typed again.

### The rules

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
6. Deploy, add the employers' settings as above and run the readiness check, before the first payment of the year.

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

An application rollback restores the code only; added fields, settings and recorded payment dates stay in the database.

- **To the release with yearly settings but no Company registration** (`0b35b73a`): 2027 payroll works with settings saved before the upgrade. That code reads the UI account from the setting, so a setting **created after** the upgrade by a liable employer is refused until you roll forward again. It also blocks on undated zero-wage December slips.
- **To anything older**: that code applies 2026 rules to any date. **Do not prepare or submit payroll paid in 2027.**
