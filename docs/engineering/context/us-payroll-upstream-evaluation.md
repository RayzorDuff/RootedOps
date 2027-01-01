# US payroll upstream evaluation

Evidence for the [shared implementation proposal](../decisions/us-payroll-shared-implementation.md) (RootedOps #386). Read on 2027-01-01. Nothing was posted to, or requested from, another project.

| Project | Revision read | License | How it was examined |
|---|---|---|---|
| RootedOps `rootedops_payroll` | `51e4a178` | GPL-3.0 | Source; tests run |
| [Bizmap US Payroll](https://github.com/Bizmap-Technologies-Pvt-Ltd/US-Payroll) | `d5f2595`, tag v1.1.0, branch `version-16` | MIT | Source; its calculation functions run with synthetic inputs and a stand-in for Frappe. **Not installed on a site** |
| [frappe_us_payroll](https://github.com/animan1/frappe_us_payroll) | `d17fe5f` | GPL-3.0 | Source only. Its tests were **not run** |

The Frappe Marketplace listing refused automated reading and Bizmap's documentation site returned no text, so statements about Bizmap come from its source, README and public GitHub pages.

## Results of running Bizmap's functions

Expected amounts are [worked by hand](../../../erpnext/apps/rootedops_payroll/rootedops_payroll/tests/data/us_payroll_vectors.json) from IRS Publication 15-T for 2026 and 2027, both read for this evaluation. RootedOps returns every expected amount, or refuses where its rules do not cover the case. For 2026 it uses the IRS weekly tables, which differ from the annual worksheet by a few cents; both are allowed. Repeat with:

```bash
git clone https://github.com/Bizmap-Technologies-Pvt-Ltd/US-Payroll.git CHECKOUT   # read it before running it
git -C CHECKOUT checkout d5f2595
python3 -I scripts/payroll_upstream_evaluation.py CHECKOUT
```

| Case | Expected | Bizmap | Cause in Bizmap's source |
|---|--:|--:|---|
| Joint, weekly $2,000, 2026 | 156.15 | 156.15 | |
| Head of household, Step 3 credits exceed tax | 0.00 | 0.00 | |
| Single, weekly $1,000, 2026 | 78.08 | 78.42 | The Single 10% band ends at $19,000; the IRS table says $19,900 (`setup_wizard.py:78`) |
| Single, Step 2 box checked | 135.10 | 98.71 | Subtracts $8,600, which Worksheet 1A line 1g sets to 0 when the box is checked (`override/salary_slip.py:268`) |
| W-4 Step 4(c), $25 extra | 103.08 | 78.42 | No field for Steps 4(a), 4(b) or 4(c) |
| Single, weekly $20,000 | 6,438.47 | 5,503.82 | The top band stops at $900,000 |
| Single, weekly $1,000, paid in 2027 | 76.77 | 78.42 | 2026 tables with no year check |
| Paid in 2025 or 2028 | refuse | calculates | Same |
| Social Security on $1,000, shipped component | 62.00 | 65.72 | The formula adds 6% of gross, for a Texas municipal retirement plan (`salary_components.json`) |
| Social Security crossing the wage base | 31.00 | 65.72 | The app works out the capped wages correctly, but the shipped formula does not use them |
| Form 941 line 5a on $10,000 of wages: wages, tax | 10,000 and 1,240 | 80,645 and 10,000 | Wages are divided by 12.4%, and the wages are then printed as the tax (`form_941_details.py:156`) |
| ACH receivers `Ana O'Brien`, `Mary-Ann Lee Jr.` | kept | `ANA O`, `MARY` | Text is cut at the first punctuation mark (`ach_lib/data_types.py:66`) |
| ACH receiver `José Núñez` | `JOSE NUNEZ` | `JOSÉ NÚÑEZ` | Non-ASCII characters are written to the file |
| ACH, one of four employees has no account | refuse | file for three | Skipped without a message (`ach_report.py:122`) |

An administrator can correct slabs, formulas and the wage base by hand on a site. The table shows what the app supplies. The Social Security formula is right for an employer whose 6% plan is set up as a pre-tax deduction.

## Comparison

"Calculates" is not "files" or "pays": none of the three submits a return, remits tax or sends a bank file.

| Area | RootedOps | Bizmap | frappe_us_payroll |
|---|---|---|---|
| Federal withholding | 2026 weekly only; 2027 any pay frequency; W-4 from 2020, all steps, and exemption | One periods-per-year value for the whole site; Steps 1 to 3 | Five frequencies, all steps, through `python-taxes` |
| W-4s before 2020 | No | No | No |
| Social Security, Medicare limits | Yes, with Additional Medicare | Wage limits calculated, not used by shipped components; no Additional Medicare component | Yes, with Additional Medicare |
| FUTA | Quarterly report only, not accrued | No | Accrued as an employer contribution, 2026 |
| State taxes | Colorado withholding with both DR 0004 meanings, UI, FAMLI | No state withholding; unemployment report with a fixed $9,000 base and 1.3% rate | Washington Paid Leave, WA Cares, unemployment, L&I |
| Pre-tax deductions, taxable wage types | No; gross is taxable | Yes, by component flags | Earnings only, by component flag for each tax |
| Statutory data | Dated files with source, edition and hash; approval status | Created once by the setup wizard; no source | Constants by year, 2026 only; sources cited |
| Tax year selected by | Payment date; missing year refused | Posting date for wage limits; withholding has no year | Posting date; missing year refused for FUTA and Washington |
| Year-to-date | By payment date; undated December slips block | By posting date | By posting date; other drafts block; opening balances |
| Record of each calculation | Rules, hash, inputs and worksheet lines on the slip | Intermediate wages on the slip | Taxable wages on the slip |
| Employer settings | Dated, for each company | Site-wide, undated | Dated, on the salary structure assignment |
| Several companies | Yes | Bank, wage-base and ACH settings are site-wide; Form 941 and W-2 queries do not filter by company | Year-to-date is not separated by company |
| Salary Slip integration | Own preparation that bypasses native calculation on its slips | Class extension; recalculates and saves again after insert | Native regional hook and employer contributions |
| Accounting | Own previewed journal entries | Native accrual | Native |
| Forms | None. Quarterly report; UI and FAMLI wage files | W-2, W-3 and 941 preparation and printing; the W-2 has no state boxes (15 to 17) or SSA upload file | None |
| ACH | PPD, balanced or unbalanced; profile for each company; chosen effective date; totals reconciled to net pay; export record with hash | PPD credits only; effective date is always tomorrow; file attached to the payroll without an export record; includes draft and cancelled slips; a split between two accounts can differ from net pay by a cent | Out of scope |
| Paper checks, leave accrual | No | Yes | No |
| Automated tests | Calculation, NACHA and a native lifecycle on two version sets | 15 files containing no tests | Calculation and adapter tests |
| Versions | 16 | 15 and 16 | Declares 17 development only |

Neither RootedOps nor Bizmap changes the file ID modifier for a second ACH file on the same day.

RootedOps gaps that the others fill: pre-tax deductions and taxable wage types, W-2, W-3 and 941 preparation, FUTA accrual, and use of native employer contributions.

## Installing Bizmap beside RootedOps

From source; not tested on a site.

- Both extend the Payroll Entry class, and Bizmap also extends Salary Slip. RootedOps bypasses the native calculation methods on its slips, but Bizmap's `validate` and insert hooks still run: they require an Income Tax Slab for every employee and rewrite withholding.
- Bizmap ships its own definition of the HRMS `Salary Detail` DocType. It differs by one added field today; after an HRMS change, whichever app migrates last would win.
- Submission is refused when an employee has no hours or base amount in Bizmap's fields.

The two apps should not run payroll on one site.

## Project health

| | Bizmap | frappe_us_payroll |
|---|---|---|
| History | 149 commits since May 2026; last 2026-11-27 | 31 commits on `main` since August 2026; last 2026-10-10, with branch work until late October |
| Authors | Company staff | One person |
| Outside reports | Four issues from one user: three closed in 5 to 41 days, one open; no written replies | None |
| Outside code | No outside pull request found | None found |
| CI | Every listed run since 2026-11-22 failed. `frappe-semgrep-rules` is committed as a submodule with no `.gitmodules`, which would explain the reported git error; the logs need a login | Last `main` run passed |
| Contribution guide | Yes: linting, commit format, tests | Yes: small changes, cited sources, decision records |
| Yearly updates | No stated process | Uses an unreleased `python-taxes` change for 2026; nothing for 2027 |

Also relevant: [`python-taxes`](https://pypi.org/project/python-taxes/) (MIT) covers federal tax through 2025 in its latest release, 0.7.0. No maintained package covering state withholding was found. HRMS itself has regional folders only for India and the UAE.

## Licenses

- Frappe is MIT. ERPNext and HRMS are GPL-3.0. A Marketplace app must be open source under MIT or a [GPL-compatible license](https://docs.frappe.io/cloud/marketplace/publishing-an-app-to-marketplace), with passing CI.
- MIT code can be used by all three projects. GPL code cannot be given to Bizmap while Bizmap stays MIT.
- `tax/` and the NACHA formatter import neither Frappe nor HRMS, and Git records only the operator's accounts and the RootedOps worker as their authors. The copyright holder (the app names Dank Mushrooms, LLC) should therefore be able to offer these files under MIT as well. That needs the holder's written confirmation.
- Two people improved this code through comments: @vbvikibabu on #6 (rules and a list of character replacements) and @draconitic-labs on #359 (figures and a CC0 dataset). Credit both, and ask @vbvikibabu to agree to MIT for the replacement list.
- Bizmap's `ach_lib` appears to be derived from [python-ach](https://github.com/travishathaway/python-ach) (MIT): two of its three files are about 90% similar. It carries no notice of that origin, which MIT requires. Resolve this before building on it.

This is an engineering reading of the licenses, not legal advice.

## Also checked

All 48 federal weekly rows in `us-co-2026.r1.json` match Worksheet 4 in the 2026 Publication 15-T (SHA-256 `31b3e242…06d3fb`). The file's own note still says they were not re-checked; it is unchanged because slips record its hash. The other 2026 values remain unchecked.
