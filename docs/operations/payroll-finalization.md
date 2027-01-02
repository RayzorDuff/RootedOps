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

Year-to-date totals and payroll tax wage bases restart with each calendar year in which wages are paid. Enter the **Payment Date** on the Payroll Entry before preparing slips; see [payroll tax rules](payroll-tax-rules.md).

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

From 1.8.0, [ERPNext application upgrades](erpnext-deployment.md) carries out the build, backup, holds, deployment and checks below. The manual steps remain the record of the first payroll deployment.

Run on the ERPNext host, as the operator, after the pull requests are merged. Deploying recreates all six ERPNext application services, so choose a quiet window and hold the writers as in [the commerce deployment steps](commerce.md#deploy). Do not run any payroll button during the deployment. Stop at the first unexpected result.

Keep **Email Salary Slip to Employee** off throughout.

### 1. Check out the reviewed commit and compare

```bash
git fetch origin && git checkout main && git pull --ff-only
export REV=REVIEWED_40_CHARACTER_COMMIT
export INSTALLED=COMMIT_PRODUCTION_RUNS_NOW
test "$(git rev-parse HEAD)" = "$REV"
export SITE=erp.danks.store
export TAG=$(awk -F= '/^ERPNEXT_IMAGE_TAG=/{print $2; exit}' .env | tr -d ' "'); TAG=${TAG:-version-16}
c=(sudo docker compose --env-file ./.env -f docker/docker-compose.yml)

# Read only: the services against what is installed, and the image.
python3 scripts/erpnext_image_parity.py report --image rootedops-erpnext:$TAG --revision "$INSTALLED"
```

The services must match `$INSTALLED`. Differences listed for `persistent-image` are expected while the image is older than the code. A `PLATFORM` mismatch or a service difference must be explained before going on.

### 2. Back up, then build the rollback and release images

The overlay adds only the RootedOps apps to the current image, so Frappe, ERPNext, HRMS and self-service do not change.

```bash
"${c[@]}" exec -T erpnext-backend bench --site "$SITE" backup --with-files
python3 -m pip download --no-deps flit_core==3.12.0 -d "$HOME/payroll-wheel"
export FLIT_WHEEL="$HOME/payroll-wheel/flit_core-3.12.0-py3-none-any.whl"
export APPROVED_BASE_ID=$(sudo docker image inspect --format '{{.Id}}' rootedops-erpnext:$TAG)

bash scripts/erpnext_image_candidate.sh --build --source-revision "$INSTALLED" \
  --from-existing-image rootedops-erpnext:$TAG --tag rootedops-erpnext:review-rollback-payroll
bash scripts/erpnext_image_candidate.sh --build \
  --from-existing-image rootedops-erpnext:$TAG --tag rootedops-erpnext:review-payroll
bash scripts/erpnext_promote_persistent_image.sh --candidate rootedops-erpnext:review-payroll --dry-run
```

### 3. Promote and deploy

Review the source, base and candidate IDs from the dry run. Promotion moves the image tag; `deploy.sh` then fills the apps volume from that image, recreates the services, migrates and compares every service.

```bash
export APPROVED_CANDIDATE_ID=sha256:ID_FROM_THE_DRY_RUN
bash scripts/erpnext_promote_persistent_image.sh --candidate rootedops-erpnext:review-payroll
./erpnext/deploy.sh "$SITE" all --revision "$REV"
python3 scripts/erpnext_image_parity.py report --image rootedops-erpnext:$TAG --revision "$REV"
"${c[@]}" exec -T erpnext-backend bench --site "$SITE" doctor
```

Required: `ERPNEXT_PARITY_OK`, and `doctor` showing workers and the scheduler running. Resume the writers you held.

Recreating containers keeps the apps volume and so keeps this code. A lost or new volume is filled from the promoted image.

## Restore salary slip email

Keep **Email Salary Slip to Employee** off until step 6. None of these steps changes salary slips or vouchers. **Do not rerun a completed payroll**: do not use Finalize Payroll, Create / Refresh Draft Salary Slips, or cancel and amend on it.

Set the pay period end dates of the completed cycle you are recovering:

```bash
export FROM=2026-12-21 TO=2026-12-31
run() { "${c[@]}" exec -T erpnext-backend bench --site "$SITE" execute "$@"; }
books() {
  run frappe.get_all --kwargs "{'doctype': 'Salary Slip', 'filters': {'end_date': ['between', ['$FROM', '$TO']]}, 'fields': ['name', 'docstatus', 'net_pay', 'modified'], 'order_by': 'name', 'limit_page_length': 0}"
  run frappe.get_all --kwargs "{'doctype': 'Journal Entry', 'filters': {'posting_date': ['>=', '$FROM']}, 'fields': ['name', 'docstatus', 'total_debit', 'modified'], 'order_by': 'name', 'limit_page_length': 0}"
}
books > "$HOME/payroll-before-email.txt"
```

### 1. Disable the old button script

In ERPNext, open **Client Script**, find the Payroll Entry script that adds **Finalize Payroll (Safe)**, and clear **Enabled**. Keep its text. The app now provides the buttons.

### 2. Check PDF rendering

On one slip you may view. It should finish in seconds:

```bash
"${c[@]}" exec -T erpnext-queue-short bash -c "time bench --site $SITE execute frappe.attach_print --args \"['Salary Slip', 'SALARY_SLIP_NAME']\" >/dev/null"
```

If it stalls or fails, stop. Check that `host_name` in the site configuration is reachable from the worker containers.

### 3. Preview, which sends nothing

```bash
run rootedops_payroll.api.notifications.preview_missed_notifications --kwargs "{'from_date': '$FROM', 'to_date': '$TO'}"
```

The list leaves out slips that have a notification, an Email Queue entry or a sent Communication. It cannot see a slip you delivered outside ERPNext, and ERPNext clears old Email Queue rows. Remove any slip already delivered from your selection, and keep the date range to the cycle you are recovering.

### 4. Send one authorized test

This emails that employee. It works while the setting is off:

```bash
run rootedops_payroll.api.notifications.backfill_notifications --kwargs "{'from_date': '$FROM', 'to_date': '$TO', 'salary_slips': ['SALARY_SLIP_NAME'], 'dry_run': 0}"
run rootedops_payroll.api.notifications.get_notification_statuses --kwargs "{'salary_slips': ['SALARY_SLIP_NAME']}"
```

### 5. Confirm delivery

The status is **Queued for Delivery**, the Email Queue row becomes **Sent**, and the attachment in the received message opens. If not, stop; see the statuses above.

### 6. Enable the setting

Turn it on in Payroll Settings and confirm it stayed saved. Enabling it sends nothing for earlier slips.

### 7. Send the remaining authorized slips

Run the preview again (the test slip is gone from it), then list exactly the slips to send:

```bash
run rootedops_payroll.api.notifications.backfill_notifications --kwargs "{'from_date': '$FROM', 'to_date': '$TO', 'salary_slips': ['SLIP_1', 'SLIP_2'], 'dry_run': 0}"
```

Each slip has one notification record, so repeating the command cannot request it again. Confirm the statuses and Email Queue rows.

Finally confirm that payroll is unchanged:

```bash
books | diff "$HOME/payroll-before-email.txt" - && echo "Salary slips and vouchers unchanged"
```

## Roll back

Turn **Email Salary Slip to Employee** off first. Point the image tag at the rollback image and fill the volume from it:

```bash
sudo docker tag rootedops-erpnext:review-rollback-payroll rootedops-erpnext:$TAG
python3 scripts/erpnext_image_parity.py sync --image rootedops-erpnext:$TAG
"${c[@]}" up -d --force-recreate --no-deps --no-build erpnext-backend erpnext-queue-short erpnext-queue-long erpnext-scheduler erpnext-websocket erpnext-frontend
python3 scripts/erpnext_image_parity.py report --image rootedops-erpnext:$TAG --revision "$INSTALLED"
```

Then enable the saved Client Script. The notification records and added fields can stay; `bench migrate` changes are not undone by an image. Rolling back restores the synchronous email path and the partial-commit behavior, so keep email off. Salary slips and vouchers remain valid. Do not use the `rollback-before-promote-*` image for the volume: it holds the older image code, not what was running.

## Acceptance

The **ERPNext Payroll Lifecycle Acceptance** check runs on every pull request with synthetic data on the versions recorded in production. Daily, release and packaging runs add the pinned versions for new installations and the release image ([CI tiers](../DEVELOPMENT.md#ci-tiers)). It shows that the regression tests fail against the last affected release, then runs the lifecycle, interruption, notification, clean-install, restored-and-upgraded and browser scenarios. In those added runs it also runs the built image in the Compose services with a new apps volume, recreates the containers, checks which code the backend and workers run, and repeats the lifecycle and browser scenarios. Its artifact holds logs and screenshots. To reproduce it on a disposable Docker host, follow the steps in `.github/workflows/erpnext-payroll-acceptance.yml`.
