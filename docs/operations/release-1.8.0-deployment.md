# Deploying RootedOps 1.8.0 with MushroomProcess 1.5.0

For the installation that already runs RootedOps `90f8bf638b8e617b8fb2489f52115a16655870db` and MushroomProcess `cf5fdc5f2936e1ff4be63768316355b10bf99167` (recorded on [#361](https://github.com/RayzorDuff/RootedOps/issues/361), 2026-12-28). Every step that changes production needs the operator's approval. Stop at the first unexpected result.

Evidence for this procedure comes from isolated CI with synthetic data. It is not production acceptance.

## What changes on this installation

| Part | Change |
| --- | --- |
| MushroomProcess database | None expected: its migrations are already applied. The new tool only confirms that. |
| ERPNext image | Rebuilt from the release commit. **All six application containers are recreated.** |
| ERPNext apps volume | Mirrored from that image. |
| WordPress, n8n, host services, Appsmith | As `commerce_release.py plan` reports. Appsmith import stays manual. |
| SignatureGate, SignatureGate-Appsmith | None; both stay at 1.4.0. |

## 1. Read-only preflight

This can run before the release is merged, from a separate checkout of the release branch (`git worktree add`), with the production `.env` copied or linked as private.

```bash
python3 scripts/erpnext_image_parity.py report --image rootedops-erpnext:version-16 \
  --revision 90f8bf638b8e617b8fb2489f52115a16655870db --app rootedops_commerce \
  --evidence erpnext-parity-before.json
```

Expected: the six services match `90f8bf6`, and exactly 13 `DIFF: persistent-image` lines, all under `rootedops_commerce`. That is the known drift: the image was built from `313b82555c148427733e1d285826377d3cca7537`. A different list, a `PLATFORM` mismatch or a service difference must be explained before continuing.

In the MushroomProcess release checkout:

```bash
bash scripts/deploy_latest_migrations.sh --from 1.4.0 --dry-run
```

Expected: `SOURCE_RELEASE_OK` and `pending_first=0`.

Liquid culture and product family prerequisites, needed before anything is sold that way (none of them is enabled by this release):

- WooCommerce **High-Performance Order Storage** is on.
- Dynamic Colorado tax is configured; without it, each family parent is set to **Taxable**.
- **Hide out of stock items from the catalog** is off and the theme shows variation selectors.
- A reviewed administrator holds `settings.write`. The administrator table was empty on 2026-12-28; see [administrator permission](commerce.md#administrator-permission).
- Old culture listings are retired only after their [preflight](lc-listing-retirement.md) passes.

## 2. Back up and hold writers

1. Record both checkout revisions, `docker image inspect --format '{{.Id}}' rootedops-erpnext:version-16`, and the running image of each ERPNext service.
2. Take an ERPNext site backup with files (`bench --site erp.danks.store backup --with-files`) and confirm the recovery prerequisites in [backup and recovery](backup-and-recovery.md).
3. Hold the writers as in [the commerce deployment steps](commerce.md#deploy). Note which were running.

## 3. Check out the reviewed release

Only after the pull requests are merged and tagged. No `git pull`: fetch and move to the exact tags.

```bash
git fetch origin --tags && git merge --ff-only v1.8.0
git -C ../mushroomprocess fetch origin --tags && git -C ../mushroomprocess merge --ff-only v1.5.0
```

## 4. Build the rollback image, then the release image

Both are built on the current image, so the Frappe and ERPNext platform does not change. `FLIT_WHEEL` is the reviewed `flit_core` 3.12.0 wheel.

```bash
export APPROVED_BASE_ID=$(sudo docker image inspect --format '{{.Id}}' rootedops-erpnext:version-16)

# Rollback image: the application code that is running now, as an image with provenance.
git worktree add /tmp/rootedops-installed 90f8bf638b8e617b8fb2489f52115a16655870db
bash /tmp/rootedops-installed/scripts/erpnext_image_candidate.sh --build \
  --from-existing-image rootedops-erpnext:version-16 --tag rootedops-erpnext:review-rollback-90f8bf6

# Release image.
bash scripts/erpnext_image_candidate.sh --build \
  --from-existing-image rootedops-erpnext:version-16 --tag rootedops-erpnext:review-1.8.0
bash scripts/erpnext_promote_persistent_image.sh --candidate rootedops-erpnext:review-1.8.0 --dry-run
```

Review the printed source, base and candidate IDs. Then approve and promote. Promotion moves a tag only; no container changes yet.

```bash
export APPROVED_CANDIDATE_ID="sha256:REPLACE_WITH_THE_ID_FROM_THE_DRY_RUN"
bash scripts/erpnext_promote_persistent_image.sh --candidate rootedops-erpnext:review-1.8.0
```

## 5. Plan, apply

```bash
python3 scripts/commerce_release.py plan
python3 scripts/commerce_release.py apply --confirm-plan-sha256 "$PLAN"
```

`erpnext_app` is `blocked` until the persistent image holds this revision. When pending, it runs `erpnext/deploy.sh` pinned to the checked-out commit: mirror the volume from the image, recreate the six services, migrate, and compare hashes everywhere. A release that also changes `rootedops_payroll` additionally needs `./erpnext/deploy.sh erp.danks.store all --revision "$(git rev-parse HEAD)"`.

## 6. Verify and resume

```bash
python3 scripts/erpnext_image_parity.py report --image rootedops-erpnext:version-16 \
  --evidence erpnext-parity-after.json
python3 scripts/commerce_release.py verify
bash ../mushroomprocess/scripts/deploy_latest_migrations.sh --from 1.4.0 --verify
```

Required: `ERPNEXT_PARITY_OK`, `ok: true` with nothing not current, and `VERIFY_OK`. Import the Appsmith export named by the plan, check datasource bindings, publish, and read the pages without changing anything. Resume only the writers you held. Keep both parity evidence files with the image IDs.

## Rollback

| Boundary | How |
| --- | --- |
| Before promotion | Nothing running has changed. |
| ERPNext code | `docker tag rootedops-erpnext:review-rollback-90f8bf6 rootedops-erpnext:version-16`, then `python3 scripts/erpnext_image_parity.py sync --image rootedops-erpnext:version-16`, then `docker compose --env-file ./.env -f docker/docker-compose.yml up -d --force-recreate --no-deps` for the six services, then a parity report with `--revision 90f8bf638b8e617b8fb2489f52115a16655870db`. |
| Previous image | The image before promotion is kept as `rootedops-erpnext:rollback-before-promote-*`. It holds the older `313b825` code: do not mirror it into the volume unless that older code is wanted. |
| ERPNext data | Database changes from `bench migrate` are not undone by an image. Restore the site backup only as a reviewed recovery, after holding every writer. |
| MushroomProcess | Migrations stay. Before returning to an older RootedOps, set published product family parents to **Private**. |
