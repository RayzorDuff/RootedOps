# W-2 preparation

The **W2 Preparation Report** in ERPNext lists the Form W-2 amounts for each employee, taken from submitted salary slips. It changes nothing, files nothing and never shows Social Security numbers.

**2026 forms are due to employees and to the SSA by [February 1, 2027](https://www.irs.gov/instructions/iw2w3).** Colorado's [withholding guide](https://tax.colorado.gov/withholding-tax-guide) gives January 31.

## Before you start

- **Get access early.** The IRS says to allow at least two weeks to register for [SSA Business Services Online](https://www.ssa.gov/employer/). Colorado uploads need Withholding Submitter Access in Revenue Online.
- [Record payment dates](payroll-tax-rules.md#payment-dates-of-earlier-salary-slips) for December salary slips. The payment date decides which year's W-2 the wages belong on.

## Steps

1. Open **W2 Preparation Report**. Choose the company and the year wages were paid. Tick **Household Employer** for an employer that files Schedule H.
2. Settle every entry under **To Review** (below), and run it again.
3. Compare the totals with the year's filed Forms 941 or Schedule H and the Colorado withholding returns. Explain any difference before filing.
4. Have the accountant review the amounts. If the accountant files, agree who files with the SSA and with Colorado, and who gives employees their copies. Send Social Security numbers only through the accountant's secure portal. The remaining steps are then theirs.
5. Enter the amounts in SSA Business Services Online, which takes up to 50 W-2s at a time and prints the employee copies. Take each Social Security number and address from the protected Employee record. Box 15 is `CO` with the employer's Colorado withholding account number.
6. File with Colorado through [Revenue Online](https://tax.colorado.gov/how-to-report-year-end-withholding-statements). Do not assume that filing with the SSA covers Colorado.

With 10 or more information returns in total, including 1099s, the IRS requires electronic filing.

## What to do about each review entry

| Entry | What to do |
|---|---|
| Record when these were paid | Record the payment date of each slip named. Until then, the amounts may be in the wrong year |
| Draft salary slips are not included | Submit the drafts if the wages were paid; otherwise delete them |
| Withheld amount differs from what these wages call for | Do not change the box to fit. Find the cause with the accountant |
| FAMLI was not withheld | Check whether the employer paid the employee's share for those dates. If so, the IRS counts it as the employee's wages ([Revenue Ruling 2025-4](https://www.irs.gov/pub/irs-drop/rr-25-04.pdf)). Ask the accountant about adding it to boxes 1, 3 and 5 and about the tax due on it |
| Household wages are below the threshold | Leave boxes 3 to 6 blank, or the SSA rejects the form. Repay the amount withheld |
| More than 40 hours and no overtime premium | Settle whether overtime is owed. Payroll pays none, so box 12 code TT has no amount |
| Component counted as wages, or not in any box | Someone added it outside RootedOps payroll. Decide how it is taxed |
| Name, address or Social Security number | Correct the Employee record |

## What the amounts mean

- Boxes 1, 5 and 16 are gross pay. Box 3 is the same up to the year's Social Security limit.
- Box 16 treats all wages as Colorado wages. Adjust it for a nonresident who also worked elsewhere.
- **FAMLI Withheld** may be shown in box 14a. It does not reduce wages.
- **Without Payment Date** counts slips placed in the year by their posting date.

## Not covered

Tips, benefits, retirement plans, boxes 7 to 13, several states, Forms W-3, W-2c, 940 and Schedule H, and upload files.
