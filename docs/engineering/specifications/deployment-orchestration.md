# Coordinated deployment orchestration specification

This specification defines the shared deployment interface and durable execution contract used across `fresh-install`, `in-place-upgrade`, and `full-data-recovery` operations in RootedOps. It extends the existing maintained entrypoints (`scripts/host_recovery.py`, `scripts/full_restore.py`, `scripts/clean_install_apps.py`, `scripts/recovery_orchestrator.py`, and commerce component helpers) without introducing a separate provisioning framework.

## Operator lifecycle contract

Every supported lifecycle mode uses the same three-step operator flow:

1. **Plan and preflight** (`python3 scripts/host_recovery.py deploy-plan ...` or `python3 scripts/deployment_orchestrator.py plan ...`): read-only inspection of target identity, exact repository revisions, required backup/recovery receipts, existing credential fingerprints, and component preflight checks. Produces a sealed, mode-`0600` `deployment-plan.json` bound by `plan_sha256`.
2. **Apply or resume** (`python3 scripts/host_recovery.py deploy-apply <plan.json> ...`): acquires an exclusive target lock (`target.lock`), re-verifies `plan_sha256`, target identity, repository revisions, and evidence before every stage, records durable per-stage receipts, and verifies live state independently after every stage. Never activates external writers automatically.
3. **Explicit reviewed activation** (`python3 scripts/host_recovery.py deploy-activate <plan.json> --component <id> --policy-sha256 <64-hex> --authorize ...`): separately authorized enablement of a single applied component with reviewed policy digest verification and exclusive ownership checks. Installation, upgrade, recovery, and host reboot never activate production writers automatically.

Read-only verification (`deploy-verify`) and reverse-order rollback/fencing (`deploy-fence`) share the same sealed plan and lock contract.

## Version 1 component interface (`scripts/deployment_component.py`)

`COMPONENT_INTERFACE_VERSION = 1` defines the shared boundary between recovery/host orchestration (PR `#306`) and commerce-specific deployment adapters owned by C.6 (`#235`).

### Descriptor fields (`ComponentDescriptor`)

| Field | Requirement |
| --- | --- |
| `interface_version` | Exact integer `1` |
| `component_id` | Unique slug matching `^[a-z0-9][a-z0-9_-]{1,63}$` |
| `component_version` | Non-empty component version or revision string |
| `owner` | `"recovery"` or `"c6-commerce"` |
| `required_repos` | Mapping of required repositories (`RootedOps`, `MushroomProcess`, `SignatureGate`, `SignatureGate-Appsmith`) to pin rules |
| `supported_modes` | Non-empty subset of `("fresh-install", "in-place-upgrade", "full-data-recovery")` |
| `prerequisites` | Ordered prerequisite `component_id`s (validated acyclic DAG) |
| `quiescence_required` | Affected writer groups drained before apply; unrelated services remain running |
| `external_credentials` | Declared external credential key names (never secret values) |
| `authorization_required` | Boolean; `true` for any component that enables external or scheduled writers |
| `exclusive_ownership_group` / `exclusive_owner_id` | Optional mutual-exclusion group (for example `stock-publisher` -> `scoped:rootedops-stock-publisher` vs `legacy:dank-woo-stock`) |
| `manual_interventions` | Structured list of unavoidable operator actions (browser UI, DNS, external credentials) |
| `available` / `is_synthetic_fixture` | Unavailable required components fail closed (`UnavailableRequiredComponent`); synthetic fixtures are refused unless explicitly enabled for non-production testing |

### Operations (`DeploymentComponent` / `CliComponentAdapter`)

Every component implements six methods returning sanitized JSON-serializable `ComponentResult` records (`ok`, `status`, `state_digest`, `changes`, `readback`, `manual_actions`, `evidence`, `next_action`, `error`). `assert_sanitized()` rejects any payload containing plaintext secret fields; only one-way `sha256:<64-hex>` fingerprints or key names are permitted.

1. `preflight(ctx)`: read-only inspection and planned-change calculation; never mutates the target.
2. `apply(ctx)`: idempotent installation, forward migration, or recovery wiring; never activates external writers or rotates existing upgrade credentials.
3. `verify(ctx)`: independent live state readback returning a deterministic `state_digest`.
4. `reconcile(ctx, prior_receipt)`: compares durable receipt against live `verify(ctx)` readback and classifies as `complete-verified` (safe to skip), `partial-resumable`, `drifted` (fail closed), or `unknown` (fail closed).
5. `activate(ctx, authorization)`: explicit activation requiring matching `plan_sha256`, reviewed `policy_sha256`, completed live-verified apply receipt, isolation policy check, and exclusive ownership check.
6. `rollback_or_fence(ctx, reason)`: stops/unpublishes writers and clears volatile authorization markers so backup, restore, or reboot cannot auto-activate writers.

Existing maintained CLI tools can plug directly into `CliComponentAdapter` using fixed argument vectors (no shell interpolation) exchanging JSON over stdin/stdout.

## Common deployment plan and durable safety invariants

`deployment-plan.json` (mode `0600`) records and seals (`plan_sha256`):

- Target identity: `hostname`, `machine_id`, `environment_id`, `hostname_suffix`, `deployment_dir`, `compose_projects`, `approved_overrides` + SHA-256 digests, `persistent_volumes`, and `db_identities`.
- Pinned 40-character Git revisions for `RootedOps`, `MushroomProcess`, `SignatureGate`, plus `SignatureGate-Appsmith` export provenance SHA-256.
- Compatible schema, application, and pinned image versions (including `ERPNEXT_BASE_IMAGE_PIN`, `ERPNEXT_HRMS_PIN`, `ERPNEXT_ESS_PIN`).
- Required evidence: pre-upgrade backup receipt SHA-256 (`in-place-upgrade`) or verified `SHA256SUMS` + `meta/recovery-inventory.json` digest (`full-data-recovery`).
- Existing credential fingerprints (`sha256:<hex>`): during `in-place-upgrade`, the orchestrator verifies before and after `apply` that no existing integration credential was rotated or removed unexpectedly.
- Unrelated active services baseline: post-apply checks fail closed if any unrelated active service was disrupted.
- Database state classification (`scripts/clean_install_apps.py inspect-mp-db` / `inspect-sg-db`): distinguishes `empty`, `initialized`, `needs_forward_migration`, and `partial_or_unknown` from the repository's actual DDL/manifest rather than testing a single table.
- Provenance-checked Compose resume (`scripts/host_recovery.py`): `owned_published_ports()` matches both `com.docker.compose.project` and the exact resolved `com.docker.compose.project.config_files` path; `start --resume` uses `start.lock` and skips a completed stage only after an independent live readback confirms its expected state.

### Component selection and SignatureGate forward upgrades

A blocked preflight never yields a partial plan. It writes an unsealed `discovery-report.json` (`ready`, `blocked`, `blocked_by_dependency`); dependents of a blocked component are not preflighted. `plan --only-component ID` (repeatable) restricts a plan to those components and their prerequisite closure, and seals `selection` (requested, included, excluded). Without it every component of the mode is planned. Apply, verify, activate and fence act on the sealed stages only.

`signaturegate-db` reads the pinned SignatureGate runner's `signaturegate-upgrade-report/1` report and never selects SQL itself. Existing data is current only when the live schema satisfies the target contract; table presence is not proof. Pending migrations require a sealed maintenance-window reference; apply re-plans, refuses drift, fences writers (published workflows unpublished and drained; network access rejected in `pg_hba.conf` and probed), dumps, delegates, verifies, and resumes exactly the recorded publication state. Any failure leaves writers fenced; `verify` fails while they are. A completed receipt from an earlier plan does not count as drift. See [SignatureGate deployment](../../operations/signaturegate-deployment.md).

## Coordination boundary and integrated C.6 commerce component

| Area | Owner | Current state |
| --- | --- | --- |
| Host bootstrap, provenance-checked Compose resume, ERPNext v16 assets/Socket.IO, durable plan/lock/stage receipts, MP/SG clean-init & 4-state DB classification, verified offline WooCommerce mount, Appsmith provenance check, Mac/Linux preservation verification | PR `#306` (`feature/test3-clean-reinstall`) | Implemented and verified in unit and isolated native tests |
| Forward MP migrations (`103`–`105`), restricted grants/stock-read enrollment, ERPNext `rootedops_commerce` verification, stale WordPress MU-plugin digest refresh, Git-managed catalog n8n workflow installation, exclusive scoped stock publication cutover and ordinary unattended commerce defaults | C.6 (`#235`, merged via RootedOps PR `#310` at `517ac0b9` and MushroomProcess PR `#197` at `7de8ce3a`) | Integrated into `DeploymentOrchestrator` via `build_commerce_release_adapter()` calling `scripts/commerce_release.py --component-interface` across `plan`, `apply`, `verify`, `activate`, and `fence` |

`build_default_components()` always requires the real `commerce-release` adapter (consolidating n8n catalog workflow installation under C.6 to eliminate duplicate stages) and binds `commerce-profile.json` (`commerce_profile_sha256`), repository paths, `.env`, `.commerce-venv`, `runtime_user`, `systemd_dir`, `run_dir`, and WooCommerce ZIP SHA-256 into the sealed `deployment-plan.json` `runtime_binding`. If `scripts/commerce_release.py` is absent from the checkout, `build_commerce_release_adapter()` registers an `UnavailableRequiredComponent` and fails closed rather than skipping commerce stages or manufacturing acceptance.

Inside `scripts/commerce_release.py --component-interface`:

- **Ordered schema → stock-identity → mandatory final role verification**: `Release.steps` runs `mushroomprocess_migrations` (retaining a verified `pg_dump -Fc` + `pg_restore --list` backup and applying/verifying schema migrations with `--skip-verify` while setting `migration_roles_unchecked=True`), then `stock_publisher_identity` (`provision_stock_publisher.py provision` narrowing old C.5.2 grants without rotating working credentials), then mandatory `mushroomprocess_role_verification` (`066_shipping_verify_roles.sql`, `074_catalog_verify_roles.sql`, and `104_stock_publisher_verify.sql`). Interruptions between any of those steps retain the original backup, stored plan, and `migration_roles_unchecked=True` so resuming the exact same plan never skips final role verification. `pending_first` is reported accurately as the first pending prerequisite indicator rather than a total migration count.
- **Outer-plan binding**: `Component.apply()` validates `profile_sha256`, `sources`, and the outer orchestrator's `reviewed_preflight`, allowing `unconfigured -> pending` transitions only for the explicit `FRESH_BOOTSTRAP_PREREQ_STEPS` set during `fresh-install` and refusing any unreviewed pending step during `in-place-upgrade` or `full-data-recovery`.
- **Non-Docker-group n8n privilege & rollback ownership**: `Release.n8n_command()` invokes `install_n8n_workflows.py` via `sudo` with `--backup-owner <runtime_user>` so replaced-workflow rollback exports are written privately (`0600`) and owned by the non-root deployment operator while `n8n_republish` state survives interruptions between import and republication.
- **Fail-closed live writer readback, browser acceptance & quiescent drain fencing**: `Component._live_writer_readback()` fails closed (`writer_state_undetermined`) if `commerce_operating_defaults.py status`, `run_dir` markers, or n8n publication state cannot be read. On isolated `fresh-install` / `full-data-recovery` targets, `Component.report()` rejects active stock writers, active timers/markers, and unauthorized published workflows while distinguishing explicitly authorized local synthetic catalog workflows (`authorized_local_workflows`) from production writers (`production_writers_enabled: false`). `full_acceptance_complete` becomes `true` only after an operator records Stage 5 browser acceptance bound to current revisions, profile, and Appsmith export hash via `scripts/commerce_release.py record-browser-acceptance`. `Component.rollback_or_fence()` stops commerce timers and catalog sockets, unpublishes catalog n8n workflows, proves both systemd writer services AND in-flight n8n SQLite executions (`install_n8n_workflows.py executions`) drained, and fails closed (`drain_timeout` / `quiescence_uncertain`) on timeout or any `systemctl`/n8n read error.

## Component reference for clean Test3 installations

### Appsmith datasource bindings (`appsmith-verify`)

`scripts/clean_install_apps.py appsmith-verify` verifies canonical export digests, checks `SignatureGate/appsmith/EXPORT_PROVENANCE.json` (`ee26d58474d845ea295d71379fd4923da45fb8ae80160fc53825d86ef7e41370`), scans exports for embedded secrets, and emits the sanitized datasource binding plan:

- **MushroomProcess** (host `mushroomprocess-bridge-postgres:5432`, DB `mushroomprocess_test`): `mushroomprocess-postgres` (`MP_BRIDGE_DB_PASSWORD`), `mushroomprocess-shipping` (`mp_shipping_operator` / `MP_SHIPPING_OPERATOR_PASSWORD`), `mushroomprocess-catalog` (`mp_catalog_operator` / `MP_CATALOG_OPERATOR_PASSWORD`), `mushroomprocess-commerce-n8n` (`http://n8n:5678`), and optional `mushroomprocess-commerce-admission`.
- **SignatureGate** (host `signaturegate-postgres:5432`, DB `signaturegate`): `signaturegate-postgres` (`SIG_DB_USER` / `SIG_DB_PASSWORD`).

### Cross-repository n8n workflow inventory (`install_n8n_workflows.py`)

| Repository | Workflow export | Fixed ID | Source `active` | Clean Test3 handling |
| --- | --- | --- | --- | --- |
| RootedOps | `n8n/RootedOps - Catalog Run Outcomes.json` | `RoCatOutcomes001` | `false` | Imported inactive via `install_n8n_workflows.py install` |
| RootedOps | `n8n/RootedOps - Catalog Requests.json` | `RoCatRequests001` | `false` | Imported inactive via `install_n8n_workflows.py install` |
| RootedOps | `n8n/RootedOps - Catalog Item Groups.json` | `RoCatMetadata001` | `false` | Imported inactive via `install_n8n_workflows.py install` |
| RootedOps | `n8n/Bank CSV Upload to ERPNext API (Webhook).json` | `BczEfbmzoNNfek8k` | `false` | Optional inactive import via `--workflow`; select a Header Auth credential before publishing |

| RootedOps | `n8n/RootedOps - Catalog Lookup.json` | `RoCatLookup00001` | `false` | Optional; imported with `--workflow` after the catalog workflows, because an administrator selects its webhook credential in n8n |
| RootedOps | `n8n/Bank CSV Upload to ERPNext API (Webhook).json` | `BczEfbmzoNNfek8k` | `false` | Optional inactive import via `--workflow` |
| RootedOps | `n8n/SignatureGate - Cash Deposit to ERPNext.json`, `SignatureGate - ERP Bank Accounts.json` | `0ZuleFnfUSSklwkp`, `RmQPZZokNYbzsyUb` | `true` | Import selectively only after local ERP/PG credentials exist; keep inactive |
| MushroomProcess | `n8n/workflows/* - PGSQL.json` (Fulfillment API, QR Resolver, Shipping Print, Woo Pack and Dispatch) | Per file | Mixed | Import selectively with local credentials; skip Airtable/Ecwid/Clover/SMTP exports |
| SignatureGate | `n8n/workflows/SignatureGate - PGSQL - *.json`, Documenso, Listmonk, NocoDB Upload | Per file | Mostly `true` | Import selectively after local service tokens exist; keep inactive; skip Airtable/Givebutter/Google Drive exports |

`install_n8n_workflows.py install` never publishes workflows; `publish` runs only during explicit reviewed `deploy-activate` in dependency order (`RoCatOutcomes001` before `RoCatMetadata001` and `RoCatRequests001`).

## Separate full-data disaster recovery acceptance plan

Full-data disaster recovery acceptance is executed as a **separate, explicitly authorized exercise** after the clean Test3 rebuild and C.6 integration are accepted, using the same maintained entrypoints (`scripts/full_restore.py`, `scripts/recovery_bundle.py`, `scripts/recovery_acceptance.py`, and `scripts/deployment_orchestrator.py --mode full-data-recovery`):

1. **Preflight and bundle seal**: validate format-2 bundle `SHA256SUMS` and `meta/recovery-inventory.json` via `scripts/recovery_bundle.py validate`, and generate a sealed `full-data-recovery` plan binding exact target `machine_id`, bundle digests, and repository SHAs.
2. **Offline image preparation and restore**: execute `scripts/full_restore.py --prepare-images` and `scripts/full_restore.py --source-site <prod-site>` on an empty isolated target; verify `RESTORE_STARTED` refuses empty-install `host_recovery.py start`.
3. **Fencing and link-origin reconciliation**: confirm carrier/payment/mail/stock timers remain fenced (`backup/commerce-timer-fence.sh`), verify `scripts/commerce_link_origins.py` reconciles catalog link origins to the isolated target, and confirm `deploy-activate` refuses activation on the isolated recovery target unless explicitly authorized with a reviewed isolated policy.
4. **Independent data and application acceptance**: run `scripts/recovery_acceptance.py` (data counts, encryption keys, image identities, scoped archives) followed by separate application-level authenticated probes and reboot persistence verification.
5. **Cleanup governance**: register all temporary recovery images/bundles in `scripts/recovery_artifact_cleanup.py` with explicit run ownership and remove disposable resources only after compact acceptance evidence is published and operator cleanup approval is recorded.

## GitHub App credential broker (`#317`) and issue lifecycle (`#318`) recovery contract

This contract reconciles RootedOps host backup/restore and coordinated orchestration with the GitHub App credential broker (RootedOps `#317`, PR `#328`, `bb4bb0fa`) and issue-driven worker lifecycle (`#318`, PR `#327`, `facf83fd`), implemented in `scripts/github_broker_recovery.py` and exposed as the optional `GitHubBrokerComponent` (`--include-github-broker`) in `scripts/deployment_component.py`.

### Upstream dependency boundary

PR `#327` and PR `#328` are independently reviewed and **not** merged into the recovery branch (`#306`). `scripts/github_broker_recovery.py` checks `broker_source_status()` at runtime:

- Clean-host installations without external GitHub App credentials report `status="unconfigured"` (`requires_external_credentials: true`) and never block unrelated baseline services.
- Live broker installation/activation fails closed with `dependency_pending_pr328` until PR `#328` is merged into the target checkout; synthetic clean-host and backup/restore tests work immediately using `github_broker_recovery.py prepare-synthetic`.

### Broker recovery inventory (15 items, 5 classifications)

| Item | Paths / Location | Classification | Recovery mechanism |
| --- | --- | --- | --- |
| Broker installation & executables | `/usr/local/libexec/rootedops-github/{omnigent_github_broker.py,omnigent_github_client.py,omnigent_gh_access.py}`, `/usr/local/bin/{rootedops-github,rootedops-workspace}` | Reconstructed from Git | `scripts/install_omnigent_github_broker.sh install` from pinned checkout |
| Systemd service definition | `/etc/systemd/system/rootedops-github-broker.service` | Reconstructed from Git | Installed from `config/omnigent/rootedops-github-broker.service` |
| Broker configuration | `/etc/rootedops/github-broker/config.json` | Restored from non-secret config | Non-secret JSON (`app_id`, `installation_id`, `private_key` path string only, `worker_accounts`, `operator_accounts`) captured in `meta/github-broker-backup.json`; root:root `0600` |
| GitHub App & installation IDs | `config.json` (`app_id`, `installation_id`) | Restored from non-secret config | Restored with `config.json` and revalidated live via `rootedops-github health` |
| Authorized operator & worker accounts | `config.json` (`operator_accounts`, `worker_accounts`) + Linux accounts | Restored from non-secret config | Provisioned with distinct UIDs (strictly disjoint operator vs worker sets) |
| Repository authorization policy | `/var/lib/rootedops-github-broker/broker.db` (`repositories` table) | Restored from non-secret config | Captured in `meta/github-broker-backup.json`; re-imported via `rootedops-github import-policy`, which re-discovers and verifies exact GitHub numeric repository IDs |
| Permission profiles | `scripts/omnigent_github_broker.py` (`BASE`, `CAPABILITIES`, `ALIASES`) | Reconstructed from Git | Code constants (`read`, `contents`, `pulls`, `issues`, `checks`, `actions`, `develop`, `review`) |
| Worker harness configuration | `~/.omnigent/config.yaml` wrapper entries (`/usr/local/libexec/rootedops-github/harness/{claude,codex}`) | Restored from non-secret config | Re-applied per worker account after installing broker |
| Git credential helper configuration | `/usr/local/libexec/rootedops-github/git-credential-rootedops` | Reconstructed from Git | Reconstructed by installer; repo-local `credential.helper`, `credential.useHttpPath=true`, `core.sshCommand=/bin/false` recreated per workspace |
| Native `gh` shim | `/usr/local/libexec/rootedops-github/shims/gh` → `/usr/local/bin/gh` | Reconstructed from Git | Explicitly enabled via `scripts/install_omnigent_github_broker.sh --enable-gh-shim` |
| Workspace authentication configuration | `<workspace>/.git/rootedops-github.json` + local git config | Recreated dynamically | Recreated by `ai_workspace_cleanup.py` / `rootedops-workspace setup` |
| Audit metadata summary | `broker.db` (`audit` count / latest seq & timestamp) | Restored from non-secret config | Sanitized watermark captured in `meta/github-broker-backup.json`; full audit archives retained off-host |
| GitHub App private key | `/etc/rootedops/github-app/private-key.pem` | Restored from approved secret source | Restored ONLY from operator's protected secret store (root:root `0600`, root-owned parents); validated via `openssl pkey -check -noout`; never in Git, logs, or ordinary backup tarballs |
| Assignment & lease state | `broker.db` (`assignments` table), `/run/rootedops-github-broker/tokens.json` | Intentionally excluded | Never restored on rebuilt hosts; prevents stale assignment reactivation or expired token reuse |
| Runtime sockets & temporary files | `/run/rootedops-github-broker/broker.sock`, `~/.cache/rootedops-github/` | Recreated dynamically | Recreated by systemd `RuntimeDirectory` and managed harness launches |

### Issue lifecycle (`#318`) durable vs excluded state

- **Durable (restored non-secret)**: `lifecycle_projects` registry entries (repository, ID, `git_auth` mode, allowed profiles, branch rules) and completed `delivery_accepted` / `rootedops.completion_receipt` references (captured optionally by `github_broker_recovery.py capture-backup --orchestration-db ...`).
- **Excluded (never restored)**: active `lifecycle_assignments`, shared quota reservations, personal `~/.config/gh/hosts.yml` OAuth credentials, and obsolete SSH deploy keys (`~/.ssh/id_*` / `git@github-*` `insteadOf` rules) as a fallback for managed assignments.

### Credential protection, backup integration, and interrupted-assignment recovery

- `backup/backup-stack.sh` optionally invokes `scripts/github_broker_recovery.py capture-backup` + `validate-backup` when `/etc/rootedops/github-broker/config.json` exists, writing `meta/github-broker-backup.json` (`0600`). `scripts/recovery_bundle.py validate` runs `validate_backup_file()` whenever `meta/github-broker-backup.json` is present and fails closed if any PEM key, GitHub token (`ghs_`/`gho_`/`ghp_`/`github_pat_`), JWT, or forbidden `assignments`/`tokens` key appears.
- `scripts/github_broker_recovery.py verify --after-restore` verifies private key ownership/mode (`0600`, root-owned parents) and PEM structure without printing key bytes, and fails closed if stale `tokens.json`, active restored `assignments`, personal `~/.config/gh/hosts.yml`, legacy deploy-key `insteadOf` rules, or managed workspaces without `core.sshCommand=/bin/false` exist.
- **Interrupted worker assignment recovery** (`scripts/github_broker_recovery.py recover-interrupted-plan`) strictly preserves the `#216` boundary between **local recovery** (read-only inspection and local checkpointing via `ai_manual_task_recovery.py`, requiring zero GitHub credentials) and **authorized publication/resume** (fresh `rootedops-github assign` + `bind` + newly minted one-hour installation token under operator approval).
