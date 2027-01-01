# Shared US payroll implementation

**Status: proposed (RootedOps #386).** The operator has approved contacting Bizmap, and offering `tax/`, `nacha_file.py` and `nacha_export_core.py` under MIT (2027-01-01). The decisions below are open. No code has been extracted, relicensed or offered to another project.

## Recommendation

**Contribute to Bizmap US Payroll, and offer it our calculation code as one shared, MIT-licensed component. Do not publish a competing Frappe app, and do not switch RootedOps payroll to Bizmap as it is.**

- The two apps share a purpose, and Bizmap has what we lack: W-2, W-3 and 941 preparation, pre-tax deductions, checks and a Marketplace listing.
- Their calculations are not equivalent. Ten of twelve federal withholding cases differ from the IRS worksheets, there is no state withholding, and no year is ever refused. Adopting it now would make payroll wrong.
- What RootedOps does well is small and separate. The dated rules, the calculations and the NACHA formatter import nothing from Frappe, so they can be shared without asking anyone to adopt RootedOps.
- Bizmap closed three of four outside reports, but we found no outside code in it. Small fixes will show whether it accepts contributions before we depend on it.

Evidence and the feature comparison are in the [evaluation](../context/us-payroll-upstream-evaluation.md).

## Options

| Option | Result |
|---|---|
| Adopt Bizmap now | Rejected: wrong amounts, no Colorado, no payment-date rules, conflicts with our Payroll Entry and Salary Slip handling |
| Adopt `frappe_us_payroll` | Rejected for now. Its design is closest to ours and it accrues FUTA, but it has one author, declares version 17 only, covers 2026 only, and excludes ACH and a general multi-state design. Its GPL-3.0 code cannot go to Bizmap |
| **Fix Bizmap, then share one component** | **Recommended** |
| Separate component without Bizmap | Fallback if Bizmap declines or does not answer. Still a library, not another payroll app |
| New Frappe app | Rejected: a third app for the same users |
| Keep everything in RootedOps | No migration, but we carry every yearly update alone |

## Package boundaries

| Part | Contents | Home | License |
|---|---|---|---|
| Shared component | `tax/` (rules, calculations, yearly files), `nacha_file.py`, `nacha_export_core.py`, neutral test amounts. No Frappe, database or secrets | Inside Bizmap's repository if they accept it as a self-contained package; otherwise its own small repository | MIT |
| Bizmap app | Its DocTypes, forms, checks, and an adapter that calls the component | Bizmap | MIT |
| `rootedops_payroll` | Attendance and pay models, payment dates, employer settings, journal previews, NACHA profiles and export records, UI and FAMLI files, Plaid | RootedOps | GPL-3.0 |

Before the component can be shared, it must separate the combined `us-co` file into federal and state files so that other states can be added, take taxable wages for each tax instead of gross, and stop importing `rootedops_payroll`. Old rule files and their hashes must keep working, because submitted slips refer to them.

## Contribution sequence

Each step is a separate approval. Steps 1 and 2 need no change to RootedOps code.

1. **Contact Bizmap.** Ask whether they accept outside pull requests, would take a self-contained calculation package, and who would approve yearly rates.
2. **Small fixes, each with tests**, in this order:
   1. Repair CI (the submodule entry), so that later changes can be checked.
   2. Form 941 lines 5a and 5c.
   3. Step 2 standard deduction, the $19,900 band and the open top band.
   4. Social Security and Medicare components that use the capped wages, with the retirement adjustment optional.
   5. ACH: submitted slips only, refuse a missing account, keep names, choose the effective date, reconcile to net pay.
   6. Attribution for `python-ach`.
3. **Decide.** Continue with Bizmap only if the first fixes are reviewed and merged, CI passes and they accept the package. Otherwise use the separate repository. **Bizmap has until January 8, 2027 to answer.** 2026 W-2 work does not wait for them.
4. **Share the component**, then propose W-4 Steps 4(a) to 4(c), FUTA, dated employer settings and Colorado as Bizmap features.
5. **RootedOps uses the published version**, as described next.

Tell the `frappe_us_payroll` author about the component too; MIT code can be used there.

## Migration of RootedOps

Payroll stays on the current engine until the last step. Production acceptance of the January 2027 payrolls (#359) comes first.

1. Add the component to the persistent image, pinned to an exact version and hash.
2. Run both on the same slips, read only. Require identical amounts, details and rule hashes for 2026 and 2027, and byte-identical NACHA files for a fixed creation time.
3. Replace the contents of `rootedops_payroll/tax/` and the two NACHA modules with imports that keep their names, so callers do not change.
4. Switch between two payrolls, never within one.

No field, setting, submitted slip, voucher or export record changes, so there is no data migration and nothing is reposted. To roll back, redeploy the previous image. Keep the yearly files in the image as long as any slip refers to them.

RootedOps prepares its own 2026 W-2 amounts, because they are due February 1, 2027 and Bizmap's W-2 has no state boxes. Using Bizmap's forms later is a separate decision, and the two apps' Salary Slip handling must not both be active on the payroll site.

## Tests

- **Shared amounts.** `us_payroll_vectors.json` holds hand-worked amounts with their working and sources. RootedOps runs it now; `scripts/payroll_upstream_evaluation.py` runs it against a Bizmap checkout. Every yearly file adds cases, and every state adds its own.
- **Component.** Year boundary, every bracket edge, wage limits, refused years, superseded revisions, NACHA totals, hashes and names. No Frappe needed.
- **Each app.** Install and upgrade on supported versions; prepare, submit, cancel, amend and retry; correct ledger entries; no duplicate payment; two companies.
- **RootedOps.** The existing payroll acceptance and persistent-image suites, plus the side-by-side comparison above.

Use synthetic data only, and never transmit a bank file.

## Maintenance

- **Yearly work:** IRS Publications 15, 15-T and 926, the Social Security wage base and each supported state's rates, between November and the first January payday. RootedOps already does this for federal and Colorado. Sharing adds review of other people's changes.
- **A state is listed as supported only while someone maintains it.** Without reviewed rules for a year, calculation is refused.
- **Two people review** each statutory change: one checks the source, the other works an example independently.
- **RootedOps must be able to leave.** It pins versions and can use its own yearly file if upstream is late for January.
- **Cost of this choice:** a second release process, changes that wait for upstream review, and an interface we cannot change freely.

Publish the limits with the component: no filing or remittance, federal and Colorado only, W-4s from 2020 on, no FUTA credit reduction, no household-employer thresholds, no overtime or minimum-wage checks.

## Decisions needed from the operator

1. Approve this direction, or choose another option.
2. Approve a separate repository as the fallback.

Before the NACHA code is shared, ask @vbvikibabu to agree to MIT for the character replacement list suggested on #6, or replace that list. The files stay GPL-3.0 in this repository until they are published under MIT.

## Not verified

- Bizmap on a real site: installation, upgrade, permissions, cancellation and ledger entries. Do this on a disposable CI site before step 4, with a security review before any use.
- `frappe_us_payroll` was read, not run.
- The HRMS regional deduction hook that `frappe_us_payroll` uses is present in the HRMS version pinned for new installations but not in the one recorded for production. Moving RootedOps to that hook therefore needs a platform upgrade (#369).
