# Coordinated production deployment preparation — December 3, 2026

This is an operator-run change plan. No production or Test3 access, database migration, application deployment, workflow activation, PR merge or grouped-backup activation was performed. Repository readiness, private deployed-state discovery and operator-approved activation are separate gates. Read all three repository guides before executing a mutation.

| Component | Reviewed source | Detailed manifest / guide |
|---|---|---|
| RootedOps compatible recovery baseline | e79850870ebe93206a89c22272eaca6cbcdb6527, 1.5.45 | doc/deployment/manifest.json (this repository) |
| RootedOps WordPress reproducibility | merged #167 e751455004c4d1b61c661858b98943ffa4849b24 | doc/wordpress-final-integration-2026-12-03.md |
| Optional native Codex | merged #174 e79850870ebe93206a89c22272eaca6cbcdb6527 | doc/native-codex-operator-acceptance.md; not a production dependency |
| SignatureGate | #52 then #53; exact reconciled heads in their PRs | docs/deployment/manifest.json and README.md on #53 |
| SignatureGate-Appsmith | master a4550b04b955b74a993334a8ccd0456d59a3be1f | existing Git application; accepted source tree 9892be1b1b5615dde94efe011ce570ed73509618 is identical |
| MushroomProcess | main a914b993861b073e5f39e88c9dc6d92ea31af90e | doc/deployment/manifest.json and README.md in MushroomProcess |

Clone/fetch reviewed code in separate development checkouts; do not change the operational checkout during review. Keep PRs unmerged until the operator runs the pinned merge commands recorded at closeout. RootedOps #167 and #174 are merged; the operator verified all four final main CI workflows and 13 installer regressions on Linode under umask 077. Optional native tooling is unnecessary for application activation. The CLI already sets umask 077; a fixture-only portability correction does not block deployment or require repeated native acceptance. No tags or runtime version assertions follow merely from VERSION metadata. Record actual selected operator merge SHAs and any release tag in the private execution record before deployment.

## Gate A — read-only production discovery

These commands are for the operator on the production Linode, **not** permission for an agent to access it. Run from reviewed repository checkouts already present on that host; fill paths from `pwd`/`git remote -v`, not assumptions. Use Bash. All outputs and workflow exports stay private; do not paste raw files into issues or model diagnostics.

```bash
set -euo pipefail
umask 077
DEPLOY_PRIVATE=$(mktemp -d "$HOME/production-deployment-20261203.XXXXXX")
chmod 700 "$DEPLOY_PRIVATE"
date -Is > "$DEPLOY_PRIVATE/started.txt"
docker ps --format 'table {{.ID}}\t{{.Names}}\t{{.Image}}\t{{.Status}}'
docker ps --filter label=com.docker.compose.service=n8n --format '{{.ID}} {{.Names}}'
docker ps --filter label=com.docker.compose.service=erpnext-backend --format '{{.ID}} {{.Names}}'
# These exact names are declared in reviewed RootedOps docker/docker-compose.yml.
# Verify they are the existing production containers, not suffixed test instances.
SG_CONTAINER=signaturegate-postgres
MP_CONTAINER=mushroomprocess-bridge-postgres
for c in "$SG_CONTAINER" "$MP_CONTAINER"; do
  docker inspect "$c" --format '{{.Id}} {{.Name}} {{.Config.Image}} {{.State.Status}} {{index .Config.Labels "com.docker.compose.project"}} {{index .Config.Labels "com.docker.compose.service"}}'
done
```

Stop if either name/Compose project/database does not identify the expected production service, if more than one candidate n8n/ERP container exists, or if a proposed source revision is unreviewed. Set `SG_REPO`, `MP_REPO`, `ROOTEDOPS_REPO` to the verified clean review checkouts and `N8N_CONTAINER` to the independently identified existing production ID. Do not print full `docker inspect`, environment, `.env` or rendered Compose containing credentials. Inspect only non-secret fields. Capture `git status --short`, `git rev-parse HEAD`, image IDs and versions privately. A dirty operational checkout requires a separate reviewed disposition; do not discard it.

The following function uses container-local credentials without echoing passwords. Container `POSTGRES_DB` is not assumed from its name: inspect the query result and stop until database/user are approved. Set connection details privately if the existing deployment uses another authentication mechanism; never copy test credentials.

```bash
db_psql() {
  local c=$1; shift
  docker exec -i "$c" sh -ceu '
    : "${POSTGRES_USER:?}" "${POSTGRES_DB:?}"
    export PGPASSWORD="${POSTGRES_PASSWORD:-}"
    exec psql -X -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" "$@"
  ' sh "$@"
}
db_psql "$SG_CONTAINER" < "$SG_REPO/docs/deployment/readonly.sql" > "$DEPLOY_PRIVATE/signaturegate-before.txt"
db_psql "$MP_CONTAINER" < "$MP_REPO/doc/deployment/readonly.sql" > "$DEPLOY_PRIVATE/mushroomprocess-before.txt"
# Review these private files locally; do not publish contents.
```

Each query file opens a READ ONLY transaction and reports database/user/version, schemas, tracker candidates/columns, public objects, constraints, function-definition fingerprints, owners and ACLs. They do not invoke application functions or read private people/orders. If a migration tracker exists, after reviewing its actual columns, use this read-only query with its discovered schema/table to inspect history privately:

```bash
# Replace these two values only with names found by the preceding discovery.
LEDGER_SCHEMA=reviewed_schema
LEDGER_TABLE=reviewed_tracker
# Choose the matching verified SG_CONTAINER or MP_CONTAINER explicitly.
db_psql "$SG_CONTAINER" -v ledger_schema="$LEDGER_SCHEMA" -v ledger_table="$LEDGER_TABLE" > "$DEPLOY_PRIVATE/selected-migration-history.txt" <<'SQL'
BEGIN READ ONLY;
SELECT format('SELECT * FROM %I.%I', :'ledger_schema', :'ledger_table') \gexec
ROLLBACK;
SQL
```

Absence of a tracker is not absence of migration execution. Build a private disposition for **each** candidate filename: current / genuinely missing / superseded / divergent / unknown, installed evidence, checksum, prerequisite, exact role and expected postcondition. Stop on unknown/divergent/partial state. Compare function bodies on a protected restored clone if fingerprints differ; raw source SHA and pg_get_functiondef MD5 are different representations and are not directly comparable. Do not run synthetic fixtures, full schema rebuilds or CSV loaders against production.

### Existing ERP source/runtime discovery (read-only)

After selecting the unique production backend ID from the earlier Compose-label inventory:

```bash
ERP_CONTAINER=reviewed_existing_backend_id
docker inspect "$ERP_CONTAINER" --format '{{.Id}} {{.Config.Image}} {{json .Mounts}}' > "$DEPLOY_PRIVATE/erp-mounts.txt"
docker exec "$ERP_CONTAINER" sh -ceu '
  cd /home/frappe/frappe-bench
  bench version
  find sites -mindepth 1 -maxdepth 1 -type d ! -name assets -printf "%f\n"
  sha256sum apps/rootedops_payroll/rootedops_payroll/services/signaturegate_deposits.py apps/rootedops_payroll/rootedops_payroll/api/integration.py
' > "$DEPLOY_PRIVATE/erp-source-runtime.txt"
# Choose the existing site from that private inventory; no guessed site/default.
ERP_SITE=reviewed_existing_site
docker exec "$ERP_CONTAINER" sh -ceu 'cd /home/frappe/frappe-bench; exec bench --site "$1" list-apps' sh "$ERP_SITE" > "$DEPLOY_PRIVATE/erp-installed-apps.txt"
```

Missing paths, different bench layout, absent app, or hash mismatch stops promotion for a service-specific review; do not copy files into guessed paths. These inspections do not call the ERP deposit API.

## Gate B — private backups and validation, before any mutation

Approve the maintenance window and quiesce only affected writers/queues through their established controls; record identities and prior published/active state. Do not stop all services blindly or replay uncertain work. Back up both databases after quiescing cross-application writers, plus workflow drafts **and published versions**, Appsmith published/editor state, deployed source revisions and the existing protected configuration/encryption-key backup. Workflow exports alone do not back up n8n credentials or its encryption key. Do not export decrypted credentials.

```bash
for c in "$SG_CONTAINER" "$MP_CONTAINER"; do
  docker exec "$c" sh -ceu '
    : "${POSTGRES_USER:?}" "${POSTGRES_DB:?}"
    export PGPASSWORD="${POSTGRES_PASSWORD:-}"
    exec pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" --format=custom
  ' > "$DEPLOY_PRIVATE/$c.dump"
  test -s "$DEPLOY_PRIVATE/$c.dump"
  docker exec "$c" sh -ceu '
    export PGPASSWORD="${POSTGRES_PASSWORD:-}"
    exec pg_dumpall -U "$POSTGRES_USER" --globals-only
  ' > "$DEPLOY_PRIVATE/$c-globals.sql"
  docker exec -i "$c" pg_restore --list < "$DEPLOY_PRIVATE/$c.dump" > "$DEPLOY_PRIVATE/$c-toc.txt"
  test -s "$DEPLOY_PRIVATE/$c-toc.txt"
  sha256sum "$DEPLOY_PRIVATE/$c.dump" "$DEPLOY_PRIVATE/$c-globals.sql" > "$DEPLOY_PRIVATE/$c-sha256.txt"
done
chmod 600 "$DEPLOY_PRIVATE"/*
```

Any error stops the change window. TOC/hash checks establish file readability/integrity, not restore success. Require a successful restore of these dumps on an independently approved isolated PostgreSQL instance with provider connectivity blocked before schema mutation; reuse the existing protected clone procedure, never production or active Test3. Record restore verification privately. Globals may contain password hashes and remain protected. Do not restore globals or canonical schema over production. Preserve all original inputs and backups.

## n8n read-only inventory and exact workflow export

Check installed CLI flags rather than assuming today's documentation matches the deployed version (historically n8n 2.16.1). Use the existing authorized administration account/controls; no new credentials. The official [Server CLI guide](https://docs.n8n.io/hosting/cli-commands/) documents exports and warns imports can overwrite identities/deactivate workflows, with version-dependent scheduler behavior. Prefer the existing authenticated editor for narrow reviewed updates.

```bash
docker exec -u node "$N8N_CONTAINER" n8n --version > "$DEPLOY_PRIVATE/n8n-version.txt"
docker exec -u node "$N8N_CONTAINER" n8n export:workflow --help > "$DEPLOY_PRIVATE/n8n-export-help.txt"
docker exec -u node "$N8N_CONTAINER" n8n export:workflow --all --output=/dev/stdout > "$DEPLOY_PRIVATE/n8n-drafts.json"
python3 -m json.tool "$DEPLOY_PRIVATE/n8n-drafts.json" > /dev/null
```

If this installed version's export help supports `--published`, also export `--all --published --output=/dev/stdout` into a separate private file. Otherwise use the existing editor's published-version/history controls to export **the actual served version**, not just its draft. Failure to capture published state is a stop condition. Locate unknown identities privately by exact name **and routes**, verify project/owner and credential destinations. Keep exports 0600; they can contain headers, expressions, binary/pinned data or operational information. Do not upload them. No workflow execution is needed to export.

For one verified existing ID (examples/source IDs are in the app manifests):

```bash
WORKFLOW_ID=reviewed_existing_id
docker exec -u node "$N8N_CONTAINER" n8n export:workflow --id="$WORKFLOW_ID" --output=/dev/stdout > "$DEPLOY_PRIVATE/$WORKFLOW_ID-draft.json"
# Add --published only if the installed help confirms support and it is published.
```

Compare each deployed draft/published JSON privately with the pinned repository file (`diff -u` redirected to a private file; exit 1 means differences, >1 is an error). Review nodes/connections/Code/SQL and settings separately from identity/version/layout differences. Carry existing IDs, webhook paths/IDs, Header Auth, database/WordPress/storage credentials, schedules, activation and ERP modes into a **private** candidate. No test credential import/rebinding, shared-credential repointing, new webhook owner or automatic bulk activation.

## Gate C — ordered production mutations, operator approval required

1. **Source/runtime compatibility:** require merged RootedOps e79850870ebe93206a89c22272eaca6cbcdb6527 (1.5.45), containing #167 at e751455004c4d1b61c661858b98943ffa4849b24. Production checkout remains unchanged until this gate. Fetch in a clean review checkout and prove ancestry with `git merge-base --is-ancestor`. Do not run Linode bootstrap or an unscoped Compose up. Keep `BACKUP_QUIESCE_MODE=global` in the existing private environment; verify privately with `awk -F= '$1=="BACKUP_QUIESCE_MODE" {print $1"="$2}' .env` (absence means reviewed script defaults global). Never set grouped here. #160 remains open for supervised adoption.
2. **Database prerequisites:** after approved backups/clone proof and per-file disposition, apply only reviewed missing SignatureGate changes in the order in its manifest, then reviewed missing MP changes in its manifest. There is no dependency requiring all SG SQL before MP SQL, but both must be compatible before consumer activation. Preserve all business history. Explicitly reconcile SG Givebutter address function and MP ledger/064 state; neither is inferred from Git.
3. **ERP/RootedOps services:** verify actual installed rootedops_payroll integration code hashes against the two `erp_components` in this manifest, existing Frappe app/site, HTTP service routing and workflow environment. These two Python files are byte-identical to reviewed c40bce97 baseline; RootedOps's workflow pair now includes Header Auth/binding corrections. This is source compatibility, not installed-state proof. If hashes differ, stop for the established service-specific app-copy/install/migrate procedure in erpnext/README_SCRIPTS.md after private site/database backup and review. Do not run bench migrate or restart from a guessed site/container. Record actual site using the existing bench site inventory, `bench --site VERIFIED_SITE list-apps`, then apply the existing approved deployment mechanism only to the reviewed app. VERSION alone or an unavailable historical release tag is insufficient. Leave other services untouched.
4. **Inventory/provider workflows:** verify MP PostgreSQL/API/role prerequisites, existing production inventory endpoints/location mappings and both repositories' n8n workflow bindings. Update only reviewed necessary differences in each existing workflow editor. Promote SG inventory deny-empty scope Code, then the paper workflow with production PostgreSQL/NocoDB bindings and no execution-payload retention, and the necessary MP Woo workflow nodes. Review RootedOps `n8n/SignatureGate - Cash Deposit to ERPNext.json` and `SignatureGate - ERP Bank Accounts.json` against deployed instances; exact source IDs/routes/hashes are in this manifest. Preserve explicit production ERP synchronization mode and Header Auth. Omitted mode defaults to production, so do not trigger the endpoint as a harmless test. No cash synchronization, provider mail, uploads or inventory mutation.
5. **Workflow publication gate:** record each private candidate diff, exact existing ID, current published version, prior activation, credentials, schedule and rollback version. Operator approves each update individually. Save the candidate in the **existing** editor. For n8n 2.x use its Publish control; older installations use their verified activation/version controls. Do not publish source-inactive workflows or restart shared n8n without reviewed scheduler/queue impact. Verify served version/webhook ownership and no unexpected active trigger; draft save is not proof of activation. On failure restore the captured previous definition/version into the same existing workflow, restore its bindings/state, and verify served state; do not merely import a backup and assume triggers stopped/restarted. Never execute uploads/sends/synchronizations to check publication.
6. **Appsmith publication:** update MP canonical JSON through a verified supported existing-application update and preserve identity; stop if only new-app import is available. Then pull approved SG-Appsmith master through its existing Git application's UI, review query schedules/bindings and preview. Operator clicks Deploy only after upstream schema/workflow gates pass. Detailed identity, editor-error, rollback and datasource steps are in each application's guide. Do not use SG generated JSON as a replacement mechanism.
7. **Resume and observe:** restore only recorded compatible previous schedules/consumers after explicit approval. Monitor existing receipts/queues privately, preserve uncertain outcomes, and stop on unexpected external effects. Do not replay any payment/order/donation/signature/inventory event to manufacture acceptance.

### Exact per-file SQL execution template (mutation; not an apply-all command)

The operator must select `MIGRATION` from the approved private missing-only disposition and independently verify its manifest SHA256 and transaction mode. Select the correct container explicitly. Flags/role variables go after the container. Run one file at a time; a later failure does not undo earlier committed files.

```bash
# Example selection ONLY after its installed definition is proven missing/old and reviewed.
MIGRATION="$SG_REPO/db/migrations/givebutter_address_identity.sql"
sha256sum "$MIGRATION"  # Compare the matching manifest entry first.
# This particular file has no enclosing transaction.
db_psql "$SG_CONTAINER" --single-transaction < "$MIGRATION" > "$DEPLOY_PRIVATE/givebutter-apply.txt" 2>&1
```

For approved files with their own BEGIN/COMMIT use `db_psql "$MP_CONTAINER" < "$MIGRATION"` instead of nesting `--single-transaction`. For an approved grant file, supply its reviewed variable, e.g. `db_psql "$MP_CONTAINER" -v api_role="$VERIFIED_API_ROLE" < "$MIGRATION"`. Review both other role variables where required; grant files are listed in MP's guide. No grant to PUBLIC. Stop on any error and preserve diagnostics; do not blindly retry non-idempotent migrations. Re-run read-only inspection into distinct `*-after.txt` files and compare expected reviewed objects/ACLs/constraints before publishing consumers.

### WordPress compatibility is a separate activation gate

Merged #167 provides reproducibility tooling, not permission to replace the running storefront configuration. Preserve Compose project `dank-store-test`, database/HTML volumes, customer/order IDs, ledger site key `danks.store`, exact production image and private wp-config/constants. Follow `doc/dank-wordpress-production.md` for the historical override comparison, plugin checksums, exact-image proof and rollback. A read-only production verifier is `python3 scripts/dank-wordpress-production.py` from the verified checkout; mismatch labels stop adoption. The guide's `--prepare` step changes local plugin permissions and its service recreation changes production, so neither belongs in read-only discovery. Do not run them just to deploy the database/n8n/Appsmith changes. No full bootstrap, WordPress database replacement, blanket Compose up or automatic commerce activation. #166 remains open for historical effective configuration and end-to-end commerce requirements.

## Gate D — production acceptance without new real transactions

Record sanitized pass/fail and exact deployed revisions, never private rows/credentials/raw logs. Require:

- Reviewed source/artifact identities and existing application URLs/IDs, correct production datasource database/user, compatible database definitions/ownership/grants and preserved history.
- Existing workflow IDs/routes/published versions, intended activation/schedules, protected production credentials and no conflicting webhook owner. Paper retention disabled for success/error/manual; production storage selected without uploading bytes.
- Cold published Appsmith read-only navigation and correct role-scoped visibility; no mutating auto-run or unexpected provider call. Check MP Woo link origin and SG empty-scope guard/source without invoking assign/ship/upload/review endpoints.
- Existing backlog/receipt observation shows no unexpected replay; no new real payments, orders, donations, inventory movements, signatures, labels, pickups or email were generated for acceptance.

Read-only production acceptance cannot certify a new end-to-end write path. Remaining browser→n8n→PostgreSQL mutations use isolated synthetic fixtures or separately approved genuine operations. Do not repeat accepted Test3 restoration or native browser trials for metadata-only reconciliations.

## Rollback and closeout

Before activation, unresolved state, lack of backups/restore proof, migration drift, editor errors, identity changes, test bindings, unknown schedules or inability to export served versions stops the change window. Retain previous app/workflow versions and private source/runtime receipts. If a failure occurs, quiesce only affected consumers, roll them back to the last schema-compatible revision, preserve new receipts, and prefer a reviewed forward correction. DB down scripts are conditional and never permission to delete committed history. Restoring a pre-cutover backup after writes requires a separately approved outage and cross-system reconciliation; do not reset inventory or replay external events.

#175 and #98 were closed by the operator with evidence-backed comments after merged recovery/routing work; closure does not imply production activation. Keep #160 open through supervised grouped backup adoption and #166 open for historical effective WordPress configuration and full commerce/identity operational requirements. #167 implementation readiness does not close #166. #174 is merged as optional tooling; do not repeat native acceptance for the fixture portability correction. SG release/promotion issues remain open for effective production schema/role/binding/served-configuration proof; MP end-to-end fulfillment and USPS/Clover development remain separate. Do not start OrgWorks #178.
