# Deploying RootedOps 1.8.0 with MushroomProcess 1.5.0

For the installation that runs the merged commerce changes: RootedOps `90f8bf638b8e617b8fb2489f52115a16655870db`, or `2d656b3ed0245b74780fdbe5d5a9c572d6f7f19b` once the [payroll deployment](payroll-finalization.md) has finished, and MushroomProcess `cf5fdc5f2936e1ff4be63768316355b10bf99167` (recorded on [#361](https://github.com/RayzorDuff/RootedOps/issues/361)). Do not start while another deployment is in progress. Every step that changes production needs the operator's approval. Stop at the first unexpected result.

Evidence for this procedure comes from isolated CI with synthetic data. It is not production acceptance.

## What changes on this installation

| Part | Change |
| --- | --- |
| MushroomProcess database | Migration 117 (product mapping). Earlier migrations are already applied. |
| RootedOps catalog services | Restart, so their workers run the new code. |
| ERPNext image | Rebuilt from the release commit on the current platform. **All six application containers are recreated.** Includes the payroll changes. |
| ERPNext apps volume | Mirrored from that image. |
| WordPress, n8n, host services, Appsmith | As `commerce_release.py plan` reports. Appsmith import stays manual. |
| SignatureGate, SignatureGate-Appsmith | None; both stay at 1.4.0. |

## 1. Read-only preflight

This can run before the release is merged, from a separate checkout of the release branch (`git worktree add`), with the production `.env` copied or linked as private.

```bash
python3 scripts/erpnext_image_parity.py report --image rootedops-erpnext:version-16 \
  --revision 2d656b3ed0245b74780fdbe5d5a9c572d6f7f19b --evidence erpnext-parity-before.json
```

After the payroll deployment the services and image should match `2d656b3` with no differences. If payroll has not been deployed, use `90f8bf638b8e617b8fb2489f52115a16655870db`; 13 `DIFF: persistent-image` lines under `rootedops_commerce` are then the known drift from `313b825`. A `PLATFORM` mismatch or a service difference must be explained before continuing.

In the MushroomProcess release checkout:

```bash
bash scripts/deploy_latest_migrations.sh --from 1.4.0 --dry-run
```

If it reports `SOURCE RELEASE NOT PROVEN`, stop: do not continue, and keep every `MISSING:` line for review ([Upgrading](https://github.com/RayzorDuff/MushroomProcess/blob/main/docs/UPGRADING.md#plan-apply-and-verify)). The listing only reads.

Expected: `SOURCE_RELEASE_OK`, one `PENDING (dry-run)` line for `117_mapping_stabilization.sql` and `pending_first=1`. Explain any other pending migration before continuing.

Before the upgrade, run the read-only [verification query for mapping #93](https://github.com/RayzorDuff/MushroomProcess/pull/216) from the MushroomProcess change and keep its output; leave out `fields_recorded`, whose column does not exist yet.

Liquid culture and product family prerequisites, needed before anything is sold that way (none of them is enabled by this release):

- WooCommerce **High-Performance Order Storage** is on.
- Dynamic Colorado tax is configured; without it, each family parent is set to **Taxable**.
- **Hide out of stock items from the catalog** is off and the theme shows variation selectors.
- A reviewed administrator holds `settings.write`. The administrator table was empty on 2026-12-28; see [administrator permission](commerce.md#administrator-permission).
- Old culture listings are retired only after their [preflight](lc-listing-retirement.md) passes.

## 2. Record the starting point

Record both checkout revisions and `docker image inspect --format '{{.Id}}' rootedops-erpnext:version-16`, and confirm the recovery prerequisites in [backup and recovery](backup-and-recovery.md). The ERPNext upgrade takes its own backup and holds its own writers.

## 3. Check out the reviewed release

Only after the pull requests are merged and tagged. No `git pull`: fetch and move to the exact tags.

```bash
git fetch origin --tags && git merge --ff-only v1.8.0
git -C ../mushroomprocess fetch origin --tags && git -C ../mushroomprocess merge --ff-only v1.5.0
```

## 4. Upgrade ERPNext

```bash
sudo -v
./erpnext/deploy.sh prepare --revision "$(git rev-parse HEAD)"
./erpnext/deploy.sh plan
./erpnext/deploy.sh apply --confirm-plan-sha256 "PLAN_SHA256_FROM_THE_PLAN"
```

Production's `host_name` was corrected by hand to `https://erp.danks.store:443`; confirm `.env` has `ERPNEXT_PUBLIC_URL=https://erp.danks.store` so the deployment keeps that value. Review the plan's revisions, image IDs, public URL and unexpected files before applying. [ERPNext application upgrades](erpnext-deployment.md) describes each step, resuming and drift. Keep salary slip email as the payroll deployment left it.

## 5. Plan and apply the rest of the release

Stop the stock publisher timer first. `apply` installs migration 117 with its own database backup as the evidence.

```bash
sudo systemctl stop rootedops-stock-publisher.timer
python3 scripts/commerce_release.py plan
python3 scripts/commerce_release.py apply --confirm-plan-sha256 "$PLAN"
```

Hold the writers for this part as in [the commerce deployment steps](commerce.md#deploy). `erpnext_app` should report current.

Then restart the catalog services and start the timer again:

```bash
sudo systemctl try-restart 'rootedops-catalog-*.service'
sudo systemctl start rootedops-stock-publisher.timer
```

Migration 117 must be installed before the new Appsmith export is imported in step 6: an older database ignores the chosen product family and would create a standalone product.

Read `settings_to_renew` in the plan. These are credential settings the apply writes into the runtime files of authorized components; see [changed settings during an upgrade](commerce-release-b.md#changed-settings-during-an-upgrade). Any other difference stops the upgrade before it changes anything. The plan's WordPress step includes the updated fulfillment plugin, which must be deployed together with the stock publisher.

## 6. Verify and resume

```bash
./erpnext/deploy.sh status
python3 scripts/erpnext_image_parity.py report --image rootedops-erpnext:version-16 \
  --evidence erpnext-parity-after.json
python3 scripts/commerce_release.py verify
bash ../mushroomprocess/scripts/deploy_latest_migrations.sh --from 1.4.0 --verify
```

Required: `ERPNEXT_PARITY_OK`, `ok: true` with nothing not current, and `VERIFY_OK`. Import the Appsmith export named by the plan, check datasource bindings, publish, and read the pages without changing anything. Resume only the writers you held. After two stock runs, repeat the mapping #93 query and check product #271's tax status as [MushroomProcess #216](https://github.com/RayzorDuff/MushroomProcess/pull/216) describes; correcting the tax status needs separate approval. Keep both parity evidence files and the deployment receipt.

## Rollback

| Boundary | How |
| --- | --- |
| Before `apply` | Nothing running has changed. |
| ERPNext code | `./erpnext/deploy.sh rollback --confirm-plan-sha256` with the applied plan's digest. |
| Previous image | Kept as `rootedops-erpnext:rollback-before-promote-*`. It may hold older code than was running: do not mirror it into the volume unless that code is wanted. |
| ERPNext data | Database changes from `bench migrate` are not undone by an image. Restore the backup only as a reviewed recovery, after holding every writer. |
| Appsmith | Restore the previous export and RootedOps revision; migration 117 stays. |
| MushroomProcess | Migrations stay. Before returning to an older RootedOps, set published product family parents to **Private**. |
