# Commerce Policy Renewal — Coordinated Staged Procedure

This runbook defines the repeatable, fail-closed procedure for auditing and renewing effective-dated commerce policies across all participating systems (admission worker, checkout tax verifier, ERPNext, and WordPress) using `scripts/commerce_policy_renewal.py`.

Policy renewals are strictly **coordinated, explicitly authorized per determination, and prospectively activated**. Staging a renewal candidate never mutates live files in-place and never enables disabled automation, capture, publication, or ERP integration flags.

---

## Standing policies: no annual shutdown

A determination that has not changed does not need a new end date each year. Write `"valid_through": null` and it stays in force until you disable or replace it. The field must be present: a missing end date is refused. A dated end is still enforced, so keep one wherever a law, permit or decision really ends. `review_due` is a reminder date; the audit warns and checkout continues.

Do this before the current policies end. It takes effect at once, so there is no cutover at midnight.

1. **Register announced rates first.** Colorado GIS supplies the current rate for each address, but every rate value needs a reviewed WooCommerce tax row. Without it the affected taxable checkouts stop when GIS starts returning the new rate. **Larimer County changes from 1.05% to 1.35% on 1 January 2027** (food for home consumption stays exempt). Create the row with `commerce_co_woo_rates.php` as in [dynamic Colorado merchandise tax](commerce.md#dynamic-colorado-merchandise-tax), then register it with `--add-rate` below. The Front Range Passenger Rail District's 0.333% begins 1 July 2027: add its authority, rate row and, if you restrict `approved_jurisdiction_sets`, the new profiles once GIS publishes its identity. Until then only addresses inside the district are refused after that date.
2. **Decide the Retail Delivery Fee.** The exemption depends on the previous year's Colorado retail sales being $500,000 or less across all channels. When 2026 is confirmed, pass `--rdf-prior-year 2026 --rdf-review-reference REF`. The audit warns every later year until the next confirmation. If the threshold is exceeded, change the `disposition`; do not leave `not_due`.
3. **Stage** all three participants with identical options. Only an end date equal to the channel tax policy's own end date is removed; other dates are listed in `kept_expiry` and stay. Protect more with `--keep-expiry PATH`.

```bash
umask 077
OPTIONS=(--authorization-reference OWNER_REFERENCE --new-tax-policy-id standing-tax-v1
  --new-routine-policy-id standing-routine-v1 --new-guided-policy-id standing-guided-v1
  --review-due 2027-12-01 --add-rate county:LARIMER_ID,Sales,0.0135,WOO_ROW_ID)
for file in /etc/rootedops/commerce-order.json /etc/rootedops/commerce-checkout-tax.json "$ERP_SITE_CONFIG"; do
  sudo python3 scripts/commerce_policy_renewal.py stage-standing --source "$file" --output "$file.standing" "${OPTIONS[@]}"
done
```

The checkout file has no routine or guided section; the extra identifiers are not used there. All three runs must print the same channel tax digest.

4. **Audit the candidates** for today and for later dates. Expect `failures: []`. Read every warning.

```bash
for day in "$(date -u +%F)" 2027-01-01 2027-07-01 2028-01-01; do
  sudo python3 scripts/commerce_policy_renewal.py audit --config /etc/rootedops/commerce-order.json.standing \
    --checkout-config /etc/rootedops/commerce-checkout-tax.json.standing \
    --erp-site-config "$ERP_SITE_CONFIG.standing" --expect-rate Larimer=0.0135 --as-of "$day"
done
```

`static_rate_review` lists rules with fixed rates, which GIS does not update. Check each against the published rate, especially a pickup method without `co_gis: true`. Confirm your Johnstown pickup address's county from GIS; do not assume.

5. **Activate** with [step 4](#step-4-coordinated-prospective-activation), using the `.standing` files instead of `.2027`. Also set `'valid_through' => null` in the installation's WordPress jurisdiction configuration if it states one.
6. **Completion policies** in `commerce-notifications.json`: set `"valid_through": null` in `zero_balance_completion` and `paid_completion`, keep their `policy_id`, and activate notifications again.

Still yearly: an ERPNext Fiscal Year must cover each posting date, and ERP item geographic reviews that carry their own `review_expires` still stop that item. **To revoke**, set `enabled` to `false` (or a past end date on one rule) and activate again. **Roll back** with [section 5](#5-rollback-procedure).

Before activating, check which files the services really use:

```bash
# Expect 0. Any other number means checkout reads a generated catalog runtime; change that file as well.
sudo grep -c '^COMMERCE_CHECKOUT_CATALOG_RUNTIME=' /run/rootedops/commerce-checkout-tax.env
# Expect no output: the running copies match the installed policies.
sudo cmp /etc/rootedops/commerce-order.json /run/rootedops/commerce-order.json
sudo cmp /etc/rootedops/commerce-checkout-tax.json /run/rootedops/commerce-checkout-tax.json
# Expect 0: the operator API carries no policy of its own.
sudo grep -c 'channel_tax_policy' /etc/rootedops/commerce-order-operator.json
```

The sections below cover dated renewals, for a determination that really changes on a date. **Policy days are UTC**: a window ending 31 December closes at 17:00 Mountain Time, and a dated successor cannot be activated earlier.

---

## 1. Participants and Policy Ownership

Every active renewal spans four participants that must agree on policy identity, validity windows, and canonical SHA-256 digests:

| Participant | Persistent / Runtime Config | Active Policy Sections | Retained History Sections |
| :--- | :--- | :--- | :--- |
| **Admission / Worker** | `/etc/rootedops/commerce-order.json` (projected runtime `/run/rootedops/commerce-order.json`) | `channel_tax_policy`, `routine_order_policy`, optional `guided_decisions` | `channel_tax_policy_history` (keyed by canonical `policy_sha256`), `routine_order_policy_history` (keyed by `policy_id`) |
| **Checkout Tax Verifier** | `/etc/rootedops/commerce-checkout-tax.json` (runtime `/run/rootedops/commerce-checkout-tax.json`, or `COMMERCE_CHECKOUT_CATALOG_RUNTIME` when dynamic catalog is active) | `channel_tax_policy` | `channel_tax_policy_history` (keyed by canonical `policy_sha256`) |
| **ERPNext** | `sites/<erp-site>/site_config.json` | `commerce_channel_tax_policy`, `commerce_routine_order` (including nested `guided_decisions`) | `commerce_channel_tax_policy_history` (keyed by canonical `policy_sha256`), `commerce_routine_order_history` (keyed by `policy_id`) |
| **WordPress / WooCommerce** | `rootedops-jurisdiction.php` MU plugin filter configuration (`rootedops_jurisdiction_configuration` / checkout verifier config) | Pinned `policy_sha256` matching `rootedops-checkout-tax.service` `GET /health` | Verified via worker/ERP `*_history` for already-paid orders |

### Mandatory Identity & Retention Invariants

1. **Distinct policy identities**: Channel tax (`--new-tax-policy-id`), routine financial (`--new-routine-policy-id`), and guided decision (`--new-guided-policy-id`) policies must NEVER share one `policy_id`. `routine_order_policy.tax_policy_id` and `commerce_routine_order.tax_policy_id` are synced to `--new-tax-policy-id`.
2. **No ID reuse**: Every active and historical `policy_id` (including all keys and nested `policy_id` values across every `*_history` dictionary) is permanently retired and cannot be reused.
3. **Automatic active-to-history retention**:
   - Before updating `channel_tax_policy` or `commerce_channel_tax_policy`, `stage-renewal` archives an unmodified deep copy of the prior active policy into `channel_tax_policy_history` / `commerce_channel_tax_policy_history` keyed by its exact canonical SHA-256 digest (`policy_sha256`). Leaving the archived policy unmodified preserves `policy_digest(archived) == key`, which is cryptographically required by `checkout_tax.policy_for_paid_order` and `tax_contract.channel_policy_for_quote`.
   - Before updating `routine_order_policy` or `commerce_routine_order`, `stage-renewal` archives a deep copy (including `policy_id`, `valid_from`, `valid_through`, `review_reference`, and recorded `policy_sha256` digest provenance) into `routine_order_policy_history` / `commerce_routine_order_history` keyed by its prior `policy_id` so `rootedops_commerce.routine_order.policy_for` can verify completed shipment receipts.
   - Pre-existing history entries are never overwritten; any conflicting key fails closed.

---

## 2. Explicit Reviewed Authority Per Determination

`stage-renewal` never performs blind recursive `valid_through` replacement. Every active effective-dated determination requires its own reviewed authority reference (and optional narrower `--*-valid-through` ceiling):

| Determination Scope | Required Review Flag | Optional Expiry Flag | Operational Basis |
| :--- | :--- | :--- | :--- |
| Channel tax policy | `--tax-review-reference` (+ `--new-tax-policy-id`, `--tax-valid-from`, `--tax-valid-through`) | — | Annual/periodic tax policy approval |
| Routine financial policy | `--routine-review-reference` (+ `--new-routine-policy-id`, `--routine-valid-from`, `--routine-valid-through`) | — | Accounting ceiling, clearing account, fiscal-year & UTC posting basis approval |
| Colorado Retail Delivery Fee (`retail_delivery_fee`, `not_due` or otherwise) | `--rdf-review-reference` | `--rdf-valid-through` | Prior calendar-year close reconciliation confirming Colorado RDF threshold/exemption or fee handling; prior RDF review references cannot be reused when extending |
| Interstate `no_collection` (`no_collection.*`) | `--no-collection-review-reference` | `--no-collection-valid-through` | Economic nexus threshold & local-obligation review per state; prior references cannot be reused when extending |
| State/local destinations (`destinations.*`, `address_resolution.profiles.*`) | `--destination-review-reference` | `--destination-valid-through` | Jurisdiction rate & liability account review |
| Local pickup (`pickup.*`) | `--pickup-review-reference` | `--pickup-valid-through` | Verified Blocks pickup origin address, method instance, and rate/liability review |
| Colorado GIS rule (`co_gis.rule`) | `--co-gis-review-reference` | `--co-gis-valid-through` | Colorado SUTS GIS authorities, rate IDs, optional freight, and item classifications review |
| Zero-consideration scope (`zero_consideration.*`) | `--zero-consideration-review-reference` | `--zero-consideration-valid-through` | Zero-consideration tax treatment review |
| Guided decisions (`guided_decisions.*`) | `--guided-review-reference` + `--new-guided-policy-id` | `--guided-valid-from`, `--guided-valid-through` | Owner distribution, promotional expense, and shipping discrepancy ceilings & coupon scope |

If any active effective-dated determination would remain expired under the new window and its scope-specific review reference was omitted, `stage-renewal` **fails closed** and lists every unreviewed scope. Disabled (`enabled: false`) sub-policies remain untouched and disabled.

---

## 3. Independent ERP Item Geographic & Tax Reviews

ERPNext manages per-item reviews independently of channel/routine policy windows:

- **Tax classification**: `Commerce Item Tax Review` (`rootedops_commerce.item_tax_review`) records effective-dated item commercial classes and GIS classifications (`culinary_food`, `cultivation_supply`, `ordinary_merchandise`, `dietary_supplement`).
- **Geographic eligibility**: `Commerce Geographic Review` (`rootedops_commerce.geographic_review`) records effective-dated per-item geographic rules with independent `review_expires` dates.

Before activating a policy renewal, export active ERP item geographic and tax review dates to a `0600` JSON list (e.g., `/run/rootedops/erp-item-reviews.json`):

```json
[
  {
    "item": "ITEM-MUSHROOM-001",
    "review_type": "geographic",
    "effective_from": "2026-01-01",
    "review_expires": "2027-12-31",
    "review_reference": "REV-GEO-ITEM-2027"
  },
  {
    "item": "ITEM-MUSHROOM-001",
    "review_type": "tax",
    "effective_from": "2026-01-01",
    "review_expires": null,
    "review_reference": "REV-TAX-ITEM-2026"
  }
]
```

Pass `--erp-item-reviews /run/rootedops/erp-item-reviews.json` to `audit`. Any expired, `review_required`, or `not_yet_effective` active item review fails the audit (`exit 2`, `status: "failed"`).

---

## 4. Step-by-Step Coordinated Staged Renewal Procedure

### Step 1: Baseline Read-Only Audit & Private Backups

1. Run a read-only audit against the currently active configs (never printing ERP secrets):

```bash
umask 077
sudo python3 scripts/commerce_policy_renewal.py audit \
  --config /etc/rootedops/commerce-order.json \
  --checkout-config /etc/rootedops/commerce-checkout-tax.json \
  --erp-site-config /path/to/sites/<erp-site>/site_config.json \
  --wp-policy-digest "$CURRENT_WP_POLICY_SHA256" \
  --erp-item-reviews /run/rootedops/erp-item-reviews.json \
  --warn-days 30 \
  --fail-on-warn
```

   Exit codes:
   - `0`: All active policies, participant digests, and ERP item reviews are valid and outside the warning window.
   - `1`: No failures, but at least one active policy, RDF window, or ERP item review is `expiring_soon` (when `--fail-on-warn` is passed).
   - `2`: Hard failure (`status: "failed"`): expired active policy, future-effective-only (`not_yet_effective`) active policy, missing expected policy section, cross-participant drift, WordPress digest mismatch, or expired ERP item review.

2. Snapshot `0600` rollback backups of all three active configs (and record the current WordPress `policy_sha256` and ERP fiscal-year status for the target year). Keep volatile `/run/rootedops/*-authorized` markers out of backups.

### Step 2: Stage Reviewed `0600` Renewal Candidates

Add `--zero-consideration-review-reference` to all three commands if the policy has a `zero_consideration` section; the tool names every scope still missing a reference. Stage each participant config to a separate `0600` candidate file using the **exact same channel tax flags** across worker, checkout, and ERP so all three compute the identical canonical `channel_tax_policy` SHA-256 digest:

```bash
umask 077

# 1. Stage admission/worker candidate
sudo python3 scripts/commerce_policy_renewal.py stage-renewal \
  --source /etc/rootedops/commerce-order.json \
  --output /etc/rootedops/commerce-order.json.2027 \
  --new-tax-policy-id rel-b-tax-2027-v1 \
  --tax-valid-from 2027-01-01 \
  --tax-valid-through 2027-12-31 \
  --tax-review-reference REV-TAX-2027-01 \
  --new-routine-policy-id rel-b-routine-2027-v1 \
  --routine-valid-from 2027-01-01 \
  --routine-valid-through 2027-12-31 \
  --routine-review-reference REV-ROUTINE-2027-01 \
  --new-guided-policy-id rel-b-guided-2027-v1 \
  --guided-review-reference REV-GUIDED-2027-01 \
  --co-gis-review-reference REV-CO-GIS-2027-01 \
  --destination-review-reference REV-DEST-2027-01 \
  --pickup-review-reference REV-PICKUP-2027-01 \
  --no-collection-review-reference REV-NOCOLLECT-2027-01 \
  --rdf-review-reference REV-CO-RDF-2027-CLOSE

# 2. Stage checkout verifier candidate (channel_tax_policy only)
sudo python3 scripts/commerce_policy_renewal.py stage-renewal \
  --source /etc/rootedops/commerce-checkout-tax.json \
  --output /etc/rootedops/commerce-checkout-tax.json.2027 \
  --new-tax-policy-id rel-b-tax-2027-v1 \
  --tax-valid-from 2027-01-01 \
  --tax-valid-through 2027-12-31 \
  --tax-review-reference REV-TAX-2027-01 \
  --co-gis-review-reference REV-CO-GIS-2027-01 \
  --destination-review-reference REV-DEST-2027-01 \
  --pickup-review-reference REV-PICKUP-2027-01 \
  --no-collection-review-reference REV-NOCOLLECT-2027-01 \
  --rdf-review-reference REV-CO-RDF-2027-CLOSE

# 3. Stage ERPNext site_config candidate
sudo python3 scripts/commerce_policy_renewal.py stage-renewal \
  --source /path/to/sites/<erp-site>/site_config.json \
  --output /path/to/sites/<erp-site>/site_config.json.2027 \
  --new-tax-policy-id rel-b-tax-2027-v1 \
  --tax-valid-from 2027-01-01 \
  --tax-valid-through 2027-12-31 \
  --tax-review-reference REV-TAX-2027-01 \
  --new-routine-policy-id rel-b-routine-2027-v1 \
  --routine-valid-from 2027-01-01 \
  --routine-valid-through 2027-12-31 \
  --routine-review-reference REV-ROUTINE-2027-01 \
  --new-guided-policy-id rel-b-guided-2027-v1 \
  --guided-review-reference REV-GUIDED-2027-01 \
  --co-gis-review-reference REV-CO-GIS-2027-01 \
  --destination-review-reference REV-DEST-2027-01 \
  --pickup-review-reference REV-PICKUP-2027-01 \
  --no-collection-review-reference REV-NOCOLLECT-2027-01 \
  --rdf-review-reference REV-CO-RDF-2027-CLOSE
```

Record the `policy_digests.channel_tax_policy_sha256` output (`NEW_POLICY_SHA256`) and confirm:
- All three candidates report the exact same `channel_tax_policy_sha256` / `commerce_channel_tax_policy_sha256`.
- `archived_policies` records the prior active `channel_tax_policy` / `commerce_channel_tax_policy` under its prior canonical SHA-256 key and the prior `routine_order_policy` / `commerce_routine_order` under its prior `policy_id`.
- Every disabled writer flag remains `false`.
- All candidate files have mode `0600`.

### Step 3: Pre-Cutover Parity Audit (Prospective Date Check)

1. Confirm that auditing the staged `2027-01-01` candidates **before** `2027-01-01` fails closed (`exit 2`, `policy_not_yet_effective`):

```bash
sudo python3 scripts/commerce_policy_renewal.py audit \
  --config /etc/rootedops/commerce-order.json.2027 \
  --checkout-config /etc/rootedops/commerce-checkout-tax.json.2027 \
  --erp-site-config /path/to/sites/<erp-site>/site_config.json.2027 \
  --wp-policy-digest "$NEW_POLICY_SHA256" \
  --erp-item-reviews /run/rootedops/erp-item-reviews.json \
  --as-of 2026-12-15
# Expected: exit 2 (status: "failed", not_yet_effective_count > 0)
```

2. Confirm that auditing the exact same candidates **on the prospective activation date** (`2027-01-01`) succeeds cleanly (`exit 0`, `status: "ok"`):

```bash
sudo python3 scripts/commerce_policy_renewal.py audit \
  --config /etc/rootedops/commerce-order.json.2027 \
  --checkout-config /etc/rootedops/commerce-checkout-tax.json.2027 \
  --erp-site-config /path/to/sites/<erp-site>/site_config.json.2027 \
  --wp-policy-digest "$NEW_POLICY_SHA256" \
  --erp-item-reviews /run/rootedops/erp-item-reviews.json \
  --as-of 2027-01-01
# Expected: exit 0 (status: "ok", failure_count: 0)
```

### Step 4: Coordinated Prospective Activation

Perform activation strictly on or after the new `valid_from` UTC date (never deploy a future-effective-only policy to live services before `valid_from`, because `checkout_tax.py` `/health` returns `503` and `channel_tax.py` / `tax_contract.py` reject out-of-window orders):

1. **Drain and pause admission**: Stop `rootedops-order-admission.timer` and wait for a running `rootedops-order-admission.service` to finish. The receiver keeps queuing orders. On an [enrolled host](commerce.md#enroll-a-host-once), also run `sudo python3 scripts/deploy_commerce_release_b.py hold --component admission`, so that a reboot during the change does not start it.
2. **Verify ERP fiscal year**: ERPNext must have an active Fiscal Year covering the new window.
3. **Install ERPNext `site_config.json`**, keeping its owner and mode. `ERP_SITE_CONFIG` is its full host path:

```bash
sudo chown --reference="$ERP_SITE_CONFIG" "$ERP_SITE_CONFIG.2027"
sudo chmod --reference="$ERP_SITE_CONFIG" "$ERP_SITE_CONFIG.2027"
sudo mv "$ERP_SITE_CONFIG.2027" "$ERP_SITE_CONFIG"
```

4. **Install the worker and checkout policies** in both places:

```bash
for name in commerce-order commerce-checkout-tax; do
  sudo install -m 600 "/etc/rootedops/$name.json.2027" "/etc/rootedops/$name.json"
  sudo install -m 600 "/etc/rootedops/$name.json.2027" "/run/rootedops/$name.json"
done
```

5. **Activate checkout tax again** and restart it, then verify `GET /health` reports `"policy_current": true` and `"policy_sha256": "<NEW_POLICY_SHA256>"`:

```bash
SHA=$(sudo sha256sum /run/rootedops/commerce-checkout-tax.json | cut -d' ' -f1)
sudo python3 scripts/deploy_commerce_release_b.py activate --component checkout-tax \
  --config /run/rootedops/commerce-checkout-tax.json --confirm-policy-sha256 "$SHA"
sudo systemctl restart rootedops-checkout-tax.service rootedops-order-receiver.service
```

6. **Synchronize the WordPress digest**: set `policy_sha256` in the installation's protected checkout configuration (the `rootedops_checkout_tax_configuration` filter, or the file named by `ROOTEDOPS_CHECKOUT_CATALOG_FILE`) to `$NEW_POLICY_SHA256`, and check one checkout with a synthetic address. Do not pay.
7. **Run the live audit**:

```bash
sudo python3 scripts/commerce_policy_renewal.py audit \
  --config /etc/rootedops/commerce-order.json \
  --checkout-config /etc/rootedops/commerce-checkout-tax.json \
  --erp-site-config "$ERP_SITE_CONFIG" \
  --wp-policy-digest "$NEW_POLICY_SHA256"
```

8. **Activate admission again.** The worker refuses every run while its activation names the old file:

```bash
SHA=$(sudo sha256sum /run/rootedops/commerce-order.json | cut -d' ' -f1)
sudo python3 scripts/deploy_commerce_release_b.py activate --component admission \
  --config /run/rootedops/commerce-order.json --confirm-policy-sha256 "$SHA"
sudo systemctl start rootedops-order-admission.timer
sudo systemctl start rootedops-order-admission.service
sudo journalctl -u rootedops-order-admission.service -n 20
```

Use `gift-admission` instead where that is the installed worker. On an enrolled host, replace the two `systemctl start` commands with `sudo python3 scripts/deploy_commerce_release_b.py resume --component admission` (or `gift-admission`); a plain `systemctl start` is lost if power fails. Orders paid before the change verify against `channel_tax_policy_history`.

---

## 5. Rollback Procedure

If verification fails or any participant drifts during cutover:

1. **Fence admission immediately**: Stop `rootedops-order-admission.timer` (leave receiver and operator running so incoming webhooks continue queuing safely).
2. **Stop or revert the checkout verifier**: Stop `rootedops-checkout-tax.service` while restoring configs so no checkout receives a mismatched proof.
3. **Restore previous coordinated configs** (`0600`), then activate `checkout-tax` and admission again as in step 4. Restore from the Step 1 snapshot across ERPNext `site_config.json`, `/etc/rootedops/commerce-order.json`, `/etc/rootedops/commerce-checkout-tax.json` (and `/run/rootedops/*` runtime copies), and restore WordPress `policy_sha256` to `$CURRENT_WP_POLICY_SHA256`.
4. **Preserve historical provenance**: If any paid order was already verified under `$NEW_POLICY_SHA256` before rollback, keep that policy in `channel_tax_policy_history` and `commerce_channel_tax_policy_history` (and its routine policy in `commerce_routine_order_history`) until every affected paid order and shipment receipt is reconciled. Never delete signed checkout proofs or historical policy entries prematurely.
5. **Re-verify**: Restart `rootedops-checkout-tax.service`, confirm `GET /health` matches `$CURRENT_WP_POLICY_SHA256`, re-run `commerce_policy_renewal.py audit`, and only then resume `rootedops-order-admission.timer` (on an enrolled host with `resume --component`, as in step 4).

Use a fresh, private output path for each candidate. Staging refuses existing files and symbolic links. Retain the reviewed source separately. Do not enable native_woo_coupons during renewal.
