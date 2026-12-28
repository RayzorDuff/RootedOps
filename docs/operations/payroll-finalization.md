# Payroll finalization and salary slip notifications

Payroll accounting and salary slip email are separate. Finalization never renders a PDF or contacts a mail server, and a failed email never changes payroll.

## What Finalize Payroll does

**Finalize Payroll (Safe)** on a saved Payroll Entry runs four requests: submit the draft salary slips, prepare the consolidated accrual, prepare one payment voucher per employee with net pay, and prepare the tax reserve transfer. Vouchers are drafts for your review.

- Each salary slip is submitted and finalized in one transaction. An interruption leaves it either a draft or complete.
- Running the button again keeps completed slips and vouchers and finishes the rest. A submitted accrual that still matches the payroll is kept unchanged.
- A submitted slip whose totals disagree with its rows stops the run. It is not rewritten; review it first.
- Payroll changes for one company run one at a time. A second operator is asked to wait and reload.
- Every employee on the Payroll Entry needs a salary slip for the period. Use **Create / Refresh Draft Salary Slips** first.

The Payroll Entry document stays **Draft** until you submit it in ERPNext, which adopts the existing slips without creating more. The status table on the form shows how far the payroll stages have progressed. A submitted payment voucher records accounting; it does not show that money moved.

Year-to-date totals and payroll tax wage bases restart with each calendar year of the period end date.

## Salary slip email

When *Payroll Settings → Email Salary Slip to Employee* is on, each submitted slip gets one **RootedOps Salary Slip Notification**, processed by the `short` background worker after the slip is committed. HRMS still provides the template, sender, print format and PDF password.

| Status | Meaning |
|---|---|
| Requested | Waiting for a worker. Lost jobs are queued again every ten minutes. |
| Processing | A worker is rendering the PDF. |
| Queued for Delivery | The message is in ERPNext's Email Queue. Its own status shows whether the mail server accepted it. |
| Failed | No message was queued. The reason is recorded. |
| Skipped | The slip was cancelled, or automatic email was turned off before processing. |
| Unknown | The job ended without recording a result. Check the Email Queue before retrying. |

ERPNext cannot confirm that a message reached the employee.

Retry one slip (System Manager or HR Manager). A queued message that failed is resent as it is; a message that may already have gone is refused:

```bash
sudo docker compose --env-file ./.env -f docker/docker-compose.yml exec -T erpnext-backend \
  bench --site YOUR_SITE execute rootedops_payroll.api.notifications.retry_notification \
  --kwargs "{'salary_slip': 'SALARY_SLIP_NAME'}"
```

## Deploy

After the change is merged, on the ERPNext host, from `main` at the reviewed commit and with a verified backup. **Build and promote the image first, then deploy.** The overlay build adds the RootedOps apps to the current image without changing the Frappe, HRMS or self-service versions. It needs the reviewed ID of that image and the reviewed `flit_core` 3.12.0 wheel:

```bash
APPROVED_BASE_ID=REVIEWED_IMAGE_ID FLIT_WHEEL=/path/to/flit_core-3.12.0-py3-none-any.whl \
  scripts/erpnext_image_candidate.sh --build --from-existing-image rootedops-erpnext:version-16 \
  --tag rootedops-erpnext:review-payroll
bash scripts/erpnext_promote_persistent_image.sh --candidate rootedops-erpnext:review-payroll
./erpnext/deploy.sh --site YOUR_SITE --app payroll
```

Use your `ERPNEXT_IMAGE_TAG` if it is not `version-16`. Deployment updates the apps volume, runs `bench migrate` (which adds the notification document type, the scheduled sweep and any missing Payroll Entry fields) and restarts the ERPNext processes.

Then, in ERPNext, open **Client Script**, find the script for Payroll Entry that adds **Finalize Payroll (Safe)**, and clear **Enabled**. The app now provides these buttons. Keep the script's text for rollback.

Verify:

```bash
git log -1 --format='%H %s'
c=(sudo docker compose --env-file ./.env -f docker/docker-compose.yml)
"${c[@]}" ps erpnext-backend erpnext-queue-short erpnext-queue-long erpnext-scheduler
"${c[@]}" exec -T erpnext-backend bench --site YOUR_SITE doctor
```

### Keep the fix when containers are recreated

The ERPNext services run the app from the shared `erpnext_apps` volume, which hides the copy inside the image:

- `deploy.sh` updates the volume. Recreating containers keeps the volume, so it keeps the fix.
- A new volume, as on a new or recovered host, is filled from the image.
- Rebuilding the image does not update an existing volume.

Plain recreation therefore keeps the deployed code, while a fresh or lost volume gets whatever the image holds. A full rebuild from `docker/erpnext-custom.Dockerfile` takes the upstream versions from `.env`; prefer the overlay build above so that a payroll fix does not also change them.

To check that the processes read the same code as your checkout, compare these values:

```bash
python3 erpnext/apps/rootedops_payroll/rootedops_payroll/tests/acceptance/identity.py \
  erpnext/apps/rootedops_payroll/rootedops_payroll
for service in erpnext-backend erpnext-queue-short erpnext-queue-long erpnext-scheduler; do
  "${c[@]}" exec -T "$service" /home/frappe/frappe-bench/env/bin/python \
    -m rootedops_payroll.tests.acceptance.identity
done
```

A difference means the volume holds other files than the commit, including files left from earlier deployments. The values do not show what an already running process loaded; `deploy.sh` restarts the processes.

## Turn automatic email back on

Keep **Email Salary Slip to Employee** off until these steps pass.

1. Verify the deployed commit and workers as above.
2. Time the PDF for a slip you are authorized to view. It should finish in seconds:

   ```bash
   "${c[@]}" exec -T erpnext-backend bash -c "time bench --site YOUR_SITE execute frappe.attach_print --args \"['Salary Slip', 'SALARY_SLIP_NAME']\" >/dev/null"
   ```

   If it stalls, leave email off. Check that the address wkhtmltopdf uses for assets (`host_name` in the site configuration) is reachable from the backend and worker containers. Payroll is unaffected.
3. List slips that were never notified. This reads only:

   ```bash
   "${c[@]}" exec -T erpnext-backend bench --site YOUR_SITE execute \
     rootedops_payroll.api.notifications.preview_missed_notifications \
     --kwargs "{'from_date': '2026-12-01', 'to_date': '2026-12-31'}"
   ```

   The list excludes slips with a notification, an Email Queue entry or a sent Communication. ERPNext clears old Email Queue rows, so compare older periods with your mail records before sending.
4. Send one authorized slip first, then the rest. `dry_run` defaults to on; `0` sends real email to employees:

   ```bash
   "${c[@]}" exec -T erpnext-backend bench --site YOUR_SITE execute \
     rootedops_payroll.api.notifications.backfill_notifications \
     --kwargs "{'from_date': '2026-12-01', 'to_date': '2026-12-31', 'salary_slips': ['SALARY_SLIP_NAME'], 'dry_run': 0}"
   ```

   Confirm the notification reaches **Queued for Delivery**, the Email Queue row is **Sent**, and the attachment opens.
5. Enable the setting in Payroll Settings and confirm it stayed saved. No earlier slip is sent by enabling it.

Backfill and retry create only notification and email records. They do not change salary slips or vouchers.

## Roll back

Revert the merge on `main` and run the deploy command again, turn **Email Salary Slip to Employee** off, and enable the saved Client Script. The notification records and added fields can stay. Rolling back restores the synchronous email path and the partial-commit behavior, so keep email off. Salary slips and vouchers created by the new version remain valid.

## Acceptance

The **ERPNext Payroll Lifecycle Acceptance** check runs on every pull request with synthetic data on the versions recorded in production and on the pinned versions for new installations. It shows that the regression tests fail against the last affected release, then runs the lifecycle, interruption, notification, clean-install, restored-and-upgraded and browser scenarios. It then runs the built image in the Compose services with a new apps volume, recreates the containers, checks which code the backend and workers run, and repeats the lifecycle and browser scenarios. Its artifact holds logs and screenshots. To reproduce it on a disposable Docker host, follow the steps in `.github/workflows/erpnext-payroll-acceptance.yml`.
