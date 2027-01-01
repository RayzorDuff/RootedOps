# Ecwid retirement

**Current status:** `NOT READY`. Keep Ecwid active until the preparation audit passes and you decide to cut over.

This procedure reconciles Ecwid history (#131), records the channel and payment decisions (#155, #26), proves the replacement services, and shuts Ecwid writers down (#26). Every command before [Cutover](#7-cutover) leaves Ecwid running.

Run commands on the production host from `~/RootedOps`. Keep all output under a private directory; it contains customer data and never goes into Git or a ticket.

```bash
umask 077
export R="$HOME/private-backups/ecwid-retirement"
mkdir -p "$R" && chmod 700 "$R"
```

## 1. What depends on Ecwid

| Dependency | Where | At cutover |
| --- | --- | --- |
| Inventory and UPC publication to Ecwid | n8n `Commercial Inventory Sync - PGSQL` (Ecwid branch) and `Ecwid Catalog Sync - PGSQL`; `MP_SYNC_ECWID_ENABLED` | disable |
| Order intake | n8n `Ecwid Order Updated` and `Ecwid Order Updated - PGSQL`; the Ecwid app webhook pointing at them | disable |
| Matching unpaid historical orders to Clover payments | n8n `Clover Payment Reconciliation Poller` (both variants; they also update the Ecwid order) | disable; it only reads orders still awaiting payment, so left running it could attach a receipt to an ambiguous historical order |
| Manual stock helper | `mushroomprocess/scripts/ecwid_inventory_publish.py` | stop using it |
| Older command-line sync | `mushroomprocess/integrations/ecwid/` (`sync_loop.ps1` and its scripts) | stop any scheduled copy, including on a Windows workstation |
| Historical readers | MushroomProcess `ecommerce_orders` rows with provider `ecwid`, fulfillment and report workflows, ERPNext migration identities | keep |
| Shared Clover and reporting | Clover payment reconciliation webhook, daily reconciliation report | keep |
| Credentials | `ECWID_STORE_ID`, `ECWID_SECRET_TOKEN`, `ECWID_CLIENT_SECRET`, webhook header values | keep until the final archive is verified, then remove |

The table comes from the repositories. The running n8n instances are authoritative, so step 2 captures them. Also check, outside this repository: DNS records or storefront pages still served by Ecwid (including `danks.store` product links), emails or buttons embedding Ecwid URLs, and any Ecwid app integration configured only in the Ecwid control panel.

WooCommerce, ERPNext, MushroomProcess fulfillment, Clover payment, label printing, USPS tracking and backups use no Ecwid service in the maintained code.

## 2. Capture the Ecwid source

The snapshot can run before this code is merged or deployed. Use a separate checkout so the running services keep their files:

```bash
cd ~/RootedOps
git fetch origin
git worktree add --detach ~/RootedOps-snapshot "$REVIEWED_SHA"
cd ~/RootedOps-snapshot
sudo -v
```

Run sections 2 and 3 there, up to and including `snapshot`, with `--env-file "$HOME/RootedOps/.env"` for the capture. These read only: GET requests to Ecwid, read-only database transactions in ERPNext and MushroomProcess, and WooCommerce queries. Loading WordPress can start its due scheduled tasks, as a page visit does, and the n8n export writes one temporary file in that container. Do not run `missing` or `accounting` from this checkout. Afterwards: `git -C ~/RootedOps worktree remove ~/RootedOps-snapshot`.

Export every workflow from each running n8n instance, then capture. The capture sends only GET requests to Ecwid.

```bash
sudo docker exec n8n n8n export:workflow --all --output=/tmp/workflows.json
sudo docker cp n8n:/tmp/workflows.json "$R/n8n-main.json"
sudo docker exec n8n rm /tmp/workflows.json
sudo chown "$(id -un)" "$R/n8n-main.json" && chmod 600 "$R/n8n-main.json"

python3 scripts/commerce_ecwid_capture.py "$R/capture-$(date +%F)" \
  --env-file "$HOME/RootedOps/.env" --n8n-export main="$R/n8n-main.json" --media
export CAPTURE="$R/capture-$(date +%F)"
(cd "$CAPTURE" && sha256sum --quiet -c SHA256SUMS)
```

Compare the printed order, product and category counts with the Ecwid control panel. `media_missing` must be zero or explained. If the customers endpoint answers 403, the capture continues and records `customers: unavailable` with a limitation; the customers already migrated to WooCommerce are the record of them. Add `--include FILE` for each private file to seal with the archive: migration and reconciliation reports, payment evidence and its sources, and store or channel settings exports. The n8n exports are copied into the archive automatically. Store an encrypted copy off the host and restore it once to check it. Ecwid data that the API does not return (channel feed settings, tax and shipping settings, invoices, storefront design) needs a separate export or screenshots before cancellation.

## 3. Reconcile history (#131)

History was imported once into WooCommerce and as draft ERPNext Sales Orders. Do not rerun `commerce_history_cutover.py apply`: it sends the whole population again. Use the reconciliation tool, which reads first and only ever creates what is absent.

```bash
export W="$R/history"
python3 scripts/commerce_history_reconcile.py snapshot --source "$CAPTURE/source.json" --work "$W"
```

It writes:

| File | Content |
| --- | --- |
| `exceptions.csv` | one row per problem, without names or email addresses |
| `dispositions.template.json` | blank decisions for each affected order |
| `history-reconcile.json` | evidence for the retirement audit |
| `report.json` | full per-order result |

`technical` rows are missing, duplicate or conflicting records. `accounting` rows are decisions for you or your accountant. `operational` rows are orders that are not closed. `deferred` rows are accounting rows the owner postponed; they stay listed and do not block retirement.

| Code | What to do |
| --- | --- |
| `missing_woo_history`, `missing_erp_history` | step 3.1 |
| `duplicate_*`, `*_total_differs`, `erp_identity_target_missing`, `erp_history_without_identity` | inspect both records; do not delete evidence to clear a row |
| `source_status_changed_since_import` | the order changed in Ecwid after import. Correct it with step 3.2 |
| `open_order_needs_disposition` | finish it in Ecwid, or record `abandoned_checkout`, `cancelled_outside_ecwid`, `fulfilled_outside_ecwid` or `moved_to_woo` with a reference under `open` |
| `sale_not_posted`, `payment_not_posted`, `refund_not_credited`, `refund_not_paid_out` | decide under `accounting`: `post`, `already_booked` (give the voucher) or `none` (give the reason's reference) |
| `possible_prior_posting`, `duplicate_posting` | a voucher already carries this transaction reference. Record `already_booked`, or correct the duplicate by reversal |
| `refund_amount_missing`, `partial_refund_review`, `delivered_without_payment`, `unpaid_status_with_payment_reference` | check the processor or cash record; these are never posted automatically |

Save decisions as a new private file and pass it to every later command:

```bash
cp "$W/dispositions.template.json" "$R/dispositions.json" && chmod 600 "$R/dispositions.json"
# edit $R/dispositions.json, then
python3 scripts/commerce_history_reconcile.py snapshot --source "$CAPTURE/source.json" --work "$W" \
  --dispositions "$R/dispositions.json"
```

Each decision is bound to the exact Ecwid record; if the order changes it is reported `disposition_stale`.

### 3.1 Record payment evidence and defer the bookkeeping

Historical invoices, payments and ledger entries are not required for retirement. Keep the private payment worksheet and record what it shows:

```bash
install -m 600 WORKSHEET.json "$R/payment-worksheet.json"
python3 scripts/commerce_history_reconcile.py evidence --source "$CAPTURE/source.json" --work "$W" \
  --worksheet "$R/payment-worksheet.json" --reference "OWNER_DECISION_REFERENCE"
install -m 600 "$W/dispositions.evidence.json" "$R/dispositions.json"
python3 scripts/commerce_history_reconcile.py snapshot --source "$CAPTURE/source.json" --work "$W" \
  --dispositions "$R/dispositions.json"
```

`evidence` is offline; it needs the earlier `snapshot` in `$W` and writes nothing outside it. It stops if the worksheet and the capture disagree on an order, total or status. It never treats an ambiguous match as verified, never gives one receipt to two orders, and records a processor payment ID only where the receipt identifies it.

| It writes | Content |
| --- | --- |
| `payment-evidence.json` | each order's class, receipts, processor identity and flags, with the worksheet's hash |
| `dispositions.evidence.json` | `accounting: deferred`; `fulfilled_outside_ecwid` for delivered orders that are not closed; a `payment` block only for a strong match with an identity |

Existing decisions passed with `--dispositions` are kept. Orders in `needs_open_decision` still need an `open` decision; use `--delivered ORDER` when the owner confirms a delivery Ecwid does not show. A duplicate voucher or any `technical` row still blocks.

### 3.2 Import missing history

The WordPress history guard (`rootedops-ecwid-history.php`) must be installed. Unpaid, unfulfilled checkouts are imported only when their entry has `"history": "import"`.

```bash
H=(--source "$CAPTURE/source.json" --work "$W" --dispositions "$R/dispositions.json")
python3 scripts/commerce_history_reconcile.py missing "${H[@]}"                       # preview, prints review_sha
python3 scripts/commerce_history_reconcile.py missing "${H[@]}" --approved "$SHA" --rehearse
python3 scripts/commerce_history_reconcile.py missing "${H[@]}" --approved "$SHA"
python3 scripts/commerce_history_reconcile.py verify "${H[@]}"
```

Review `$W/missing-review.json` before applying. `--rehearse` creates the ERPNext drafts and rolls them back; it does not exercise WooCommerce. Repeating an apply, or retrying after a failure, reports `nothing_to_do` or creates only what is still absent.

### 3.3 Correct history statuses

Imported orders never pass through MushroomProcess, so do not complete them with the fulfillment or notification tools. Correct their status from the Ecwid record:

```bash
python3 scripts/commerce_history_reconcile.py status "${H[@]}"                       # preview, prints review_sha
python3 scripts/commerce_history_reconcile.py status "${H[@]}" --approved "$SHA"
python3 scripts/commerce_history_reconcile.py verify "${H[@]}"
```

Review `$W/status-review.json`. The target is what Ecwid recorded; a `fulfilled_outside_ecwid` decision on a paid order gives `completed`, and `cancelled_outside_ecwid` or `abandoned_checkout` gives `cancelled`. The correction sends no email or webhook and creates no refund, payment or stock movement. Dates, amounts, lines and references stay; the earlier status is kept on the order. It needs the current WordPress plugins (`bash scripts/deploy_wordpress.sh`).

For an order such as a paid, unfulfilled import that is still `processing`, record its `open` decision first. A record already `completed` is never moved back to `processing` or `on-hold`. If the preview does not list an order, there is nothing to correct.

### 3.4 Create draft accounting (optional, later)

Only when you decide to post a sale: change its `accounting` decision from `deferred` to `post`. For orders decided as `post`, fill `policy.cash_account` and `policy.clover_account` with the reviewed ERPNext accounts, and each order's `payment` (`tender` `cash` or `clover`, `date`, processor or receipt `reference`) and, for full refunds, `refund` (`date`, `reference`). Confirm that the fiscal periods are open.

```bash
python3 scripts/commerce_history_reconcile.py accounting "${H[@]}"                    # preview
python3 scripts/commerce_history_reconcile.py accounting "${H[@]}" --approved "$SHA" --rehearse
python3 scripts/commerce_history_reconcile.py accounting "${H[@]}" --approved "$SHA"
```

Each pass creates one step per order as a **draft**: invoice, then payment, then for refunds a credit note and the refund payment. Submit the drafts in ERPNext, then preview again for the next step. `accounting-waiting.json` says why an order did not advance. Never submit the historical Sales Order for an order that has a historical invoice. Partial refunds are accounting work in ERPNext; record them afterwards as `already_booked`.

When nothing is left, set `accounting_signoff_reference` and take the final snapshot.

## 4. Record the other decisions

Write each file under `$R` with mode 0600.

**Google and Meta channels (#155).** Replacement is deferred by the owner. Export the Merchant Center offers, Meta catalog and pixel identifiers, and channel settings into the protected archive first. The audit records the channels as deferred, never as replaced, and #155 stays open. If the channels are replaced instead, pass `--feed-parity-report` as described in the [channel migration guide](google-meta-commerce-migration.md).

`channel-deferral.json`:

```json
{"disposition": "deferred", "channels": ["google_shopping", "facebook_instagram"],
 "follow_up_issue": "RayzorDuff/RootedOps#155", "feed_interruption_accepted": true,
 "configuration_preserved": true, "identifiers_preserved": true, "exports_preserved": true,
 "preserved_archive_reference": "REFERENCE", "authorized_by": "NAME",
 "authorized_at": "2026-12-23T00:00:00Z", "reference": "REFERENCE"}
```

**Clover continuity (#26).** Cancelling Ecwid must not cancel or replace Clover merchant processing. Record one of two files.

*Provider confirmation*, when you have written merchant-specific confirmation that cancelling Ecwid keeps the WooCommerce Clover gateway, merchant ID and API credentials, POS, refunds, voids, historical transactions, settlement and fees. `clover-confirmation.json` needs `merchant_id`, `confirmed_at`, `written_confirmation_reference` and these set to `true`: `ecwid_only_cancellation_confirmed`, `woo_gateway_retained`, `pos_retained`, `refunds_and_voids_retained`, `settlements_unaffected`.

*Owner risk acceptance*, when you cancel without it. The risk is that the Ecwid subscription turns out to be tied to the Clover merchant account, so that card payments, POS, refunds or settlements stop, and cancellation cannot be undone. The audit reports `owner_risk_accepted` with `provider_verified: false` and lists it under `accepted_risks`. The record must not contain provider confirmation fields.

`clover-risk-acceptance.json`:

```json
{"disposition": "owner_risk_accepted", "unverified_continuity_risk_accepted": true,
 "cancel_ecwid_subscription_only": true, "clover_merchant_processing_retained": true,
 "archive_before_cancellation": true, "verify_woo_payments_after_cancellation": true,
 "authorized_by": "NAME", "authorized_at": "2026-12-24T00:00:00Z", "reference": "REFERENCE"}
```

**Fulfillment (#127).** `fulfillment-acceptance.json` lists `accepted_orders`, each with `order_id` and `physical_assigned`, `postage_or_delivery_completed`, `tracking_or_handover_verified` and `customer_email_verified`.

**ERPNext image recovery (#239).** `deployment-recovery.json` needs `source_revision`, `persistent_erp_image_promoted`, `zero_mount_imports_verified`, `isolated_recreate_migrate_verified` and `native_commerce_tests_passed`. Set each only from evidence for the installed image. The bare-metal rebuild (#306) is separate and not required.

## 5. Check one migrated customer account (#156)

Choose two real migrated customers, A and B, who each have historical orders. Use a private browser window. No bulk mail is sent.

1. Write down A's order numbers from WooCommerce, and one order number of B.
2. On `/my-account/`, choose **Lost your password** for A's address. With A's permission (or using your own migrated account as A), confirm the mail arrives and its link is HTTPS on `dankmushrooms.net`.
3. Set the password, sign out and sign in again.
4. Under **Orders**, every A order is listed with the right dates and totals. No order belonging to anyone else is listed.
5. While signed in as A, open `/my-account/view-order/<B order ID>/`. It must be refused.
6. Historical orders show no **Pay** or **Order again** action that charges money.

Record `customer-acceptance.json` with `tested_at` and `my_account_accessible`, `https_password_reset_verified`, `login_verified`, `historical_orders_visible`, `no_cross_customer_disclosure`. Orders imported as guest orders do not appear in an account; list them in your signoff and resolve them individually on request.

## 6. Routine operation into 2027

Standing policies stay in force across years; see [standing policies](commerce-policy-renewal.md#standing-policies-no-annual-shutdown). Delivered orders older than the completion policies are finished with a [reviewed batch](commerce.md#delivered-orders-older-than-a-policy). Confirm the [ERPNext shipment acknowledgment](commerce.md#erpnext-shipment-acknowledgment) setting.

Backups do not include `/etc/rootedops`, the notification ledger or private Compose overlays. Before cutover, keep a private copy off the host:

```bash
files=$(sudo docker inspect --format '{{index .Config.Labels "com.docker.compose.project.config_files"}}' dank-store-test-dank-wordpress-1 | tr ',' ' ')
sudo tar -czf "$R/host-commerce-$(date +%F).tgz" /etc/rootedops /var/lib/rootedops-commerce-notifications $files
sudo chown "$(id -un)" "$R"/host-commerce-*.tgz && chmod 600 "$R"/host-commerce-*.tgz
```

Accept these with ordinary orders, each to the end:

| Case | Expected result |
| --- | --- |
| Paid card order, carrier delivery | admitted, stock reserved, label, tracking, one mail per milestone, Woo completed |
| Paid order, local delivery and pickup | same, with the delivery or collection receipt |
| Discounted order | ERPNext total and tax equal WooCommerce |
| Zero-balance order | no payment record; completes under its policy |
| Duplicate webhook or repeated run | no second ERP document, reservation, mail or completion |
| Interrupted or ambiguous step | resumes or stops at review; never repeats a payment, label purchase or mail |
| Postage | actual label cost reconciled once |
| Refund or dispute | stays with the operator |

Run `commerce_policy_renewal.py audit --as-of 2027-01-01` against the installed policies and expect no failures.

## 7. Cutover

### Preparation audit

Ecwid writers stay on.

```bash
E=(--env-file "$PWD/.env" --mp-repo "$HOME/mushroomprocess"
   --clover-risk-acceptance "$R/clover-risk-acceptance.json"
   --channel-deferral "$R/channel-deferral.json"
   --history-reconcile-report "$W/history-reconcile.json"
   --customer-acceptance-report "$R/customer-acceptance.json"
   --fulfillment-acceptance-report "$R/fulfillment-acceptance.json"
   --deployment-recovery-report "$R/deployment-recovery.json")
python3 scripts/commerce_ecwid_retirement_audit.py --phase preparation "${E[@]}"
```

With written provider confirmation, pass `--clover-confirmation "$R/clover-confirmation.json"` in place of the risk acceptance.

`history-reconcile.json` passes only when no order is unresolved, no duplicate exists and the signoff reference is set. Deferred bookkeeping is reported as `deferred_accounting_count`, not as reconciled.

### Shut down writers

1. Close the Ecwid storefront to new orders in the Ecwid control panel.
2. Back up `.env` and record which workflows are active.
3. In each n8n instance, unpublish every workflow that the capture lists with role `ecwid_writer`. This includes `Clover Payment Reconciliation Poller`; see the table in section 1. The Clover webhook workflow and WooCommerce payments are unaffected. `Commercial Inventory Sync` is also listed: it can update ERPNext availability when `MP_SYNC_ERP_ENABLED=true`. Unpublish it only when that setting is not `true`; otherwise keep it, rely on `MP_SYNC_ECWID_ENABLED=false`, and accept the audit's writer gate by name. The change takes effect when n8n is recreated in step 4. For an instance with another container name, add `--container NAME`:

```bash
python3 -c 'import json,sys; [print(w["instance"], w["id"], w["active"], w["name"]) for w in json.load(open(sys.argv[1]))["items"] if w["role"]=="ecwid_writer"]' "$CAPTURE/runtime-workflows.json" | tee "$R/writers-before.txt"
python3 scripts/install_n8n_workflows.py --sudo-docker unpublish --workflow-id WORKFLOW_ID
```

4. Set `MP_SYNC_ECWID_ENABLED=false` in `.env` and recreate only n8n with your usual Compose command (`docker compose up -d --no-deps n8n`).
5. Remove the Ecwid app webhook.

### Cutover audit and final verification

Capture again after the writers are off. First repeat the step 2 export into `$R/n8n-main-after.json`, then reconcile the new capture. A changed order shows as stale and needs a new decision.

```bash
export FINAL="$R/final"
python3 scripts/commerce_ecwid_capture.py "$FINAL" --env-file "$PWD/.env" \
  --n8n-export main="$R/n8n-main-after.json" --media \
  --include "$R/payment-worksheet.json" --include "$R/dispositions.json" \
  --include "$W/payment-evidence.json" --include "$W/report.json"
python3 scripts/commerce_history_reconcile.py verify --source "$FINAL/source.json" --work "$W" \
  --dispositions "$R/dispositions.json"
python3 scripts/commerce_ecwid_retirement_audit.py --phase cutover "${E[@]}" \
  --archive-dir "$FINAL" --open-order-dispositions "$R/dispositions.json"
```

`READY` supports your decision; it does not authorize cancellation. Then place one ordinary WooCommerce order and confirm it reaches ERPNext and MushroomProcess.

### Roll back before cancellation

Set `MP_SYNC_ECWID_ENABLED=true`, recreate n8n, publish the workflows recorded as active in `writers-before.txt` (`install_n8n_workflows.py --sudo-docker publish --workflow-id ...`), restore the webhook and reopen the storefront. Before reopening, reconcile Ecwid stock with MushroomProcess: it was not published while writers were off. Imported history and draft accounting stay; they do not depend on Ecwid.

### Cancel

Only after `READY` from the cutover audit, a completed and verified off-host archive, and either the Clover confirmation or your recorded risk acceptance: cancel the Ecwid subscription alone, without changing Clover. Then remove the Ecwid credentials from `.env` and n8n, and keep the archive under your records retention. Cancellation cannot be rolled back.

### Verify payments after cancellation

Do this immediately, whichever Clover record you used:

1. Place one ordinary paid card order on WooCommerce and confirm it is paid, appears in the Clover transaction list and reaches ERPNext and MushroomProcess.
2. Sign in to Clover and confirm that the merchant account, earlier transactions and, if you use it, the POS device are available.
3. Check the next settlement deposit.

If any of these fails, stop taking card orders (disable the Clover gateway in WooCommerce), keep the Ecwid cancellation receipt and the archive, and open a Clover support case. Do not create a replacement merchant account or repeat a charge to test.

## 8. Reference

- Reconciliation: `scripts/commerce_history_reconcile.py`; readbacks `commerce_history_readback_erp.py` and `commerce_history_readback_woo.php`; draft accounting `commerce_history_accounting_erp.py`.
- Payment evidence: `scripts/commerce_history_evidence.py`.
- Capture: `scripts/commerce_ecwid_capture.py`. Audit: `scripts/commerce_ecwid_retirement_audit.py`.
- The earlier one-time import and review tools remain documented in the [commerce guide](commerce.md#historical-orders-and-draft-rehearsal).
