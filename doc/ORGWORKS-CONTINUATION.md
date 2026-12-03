# OrgWorks continuation

Issue #178. Worktree `/home/rootedops/RootedOps-OrgWorks`, branch
`feature/178-orgworks`, based on main `d917417`. The clean worktree is
separate from the recovery and integration worktrees.

## Test3 inventory

The host reports localhost, runs commands as rootedops, and has the Test3
private relay units and recovery container inventory. Inventory recorded 6 CPUs,
11 GiB available RAM and 76 GiB available on /. Docker inventory is available
through sudo. Candidate B/C offline containers are retained and stopped. The
Candidate A service replicas, WooCommerce fixture and SignatureGate test stack
include running services. Retained backup/evidence directories include
`test3-backups`, `test3-clean-guests`, and `test3-orchestration-dec03-verified`
under /home/rootedops. No qemu/restic/rclone/rsync process was visible at the
inventory point. Treat all existing services, volumes, snapshots and files as
owned by their respective projects. Configuration inspection uses repository
templates and image metadata, without reading restored secret values.

## Coordination

Reviewed #178, #139, #144, #134, #163, #177, #149, #150, #151, #160 and #175.
MailFlow branch `origin/feature/144-mailflow-custom-images` at `61ec826`
contains the current image preservation candidate. Its release notes separate
multi-Google OAuth from upstream managed mailbox PR #2. The director tool is
present on that branch. Keep it in place and integrate through reviewed
interfaces as changes land. No predecessor branch merge is needed for the
ledger. Grouped backup and orchestration work remains on its own branches.
Review the live release API and recovery contracts again before writing shared
deployment integration.

## State

Inventory, ledger, synthetic workflow and Appsmith foundation increments are
published in draft PR #181. No production mutation performed.

## Verified increments

- Architecture and threat model established. MailFlow candidate is PR #180.
- PostgreSQL schema, organization profiles, least-privilege callable interfaces,
  dry-run planning, submission, explicit approval, mailbox reservation and
  worker lease/receipt foundations are committed. The SQL gateway interface
  assumes an already verified actor. No HTTP auth gateway is deployed.
- Native Test3 PostgreSQL 16 verification passed inside a disposable
  network-disabled container. Covered both profiles, existing-person
  reference, new ledger person, mailbox-only dry-run, unprivileged and
  cross-organization denial, duplicate request and mailbox rejection,
  dependency enforcement, retry, stale-lease denial, user-action state,
  entitlement receipts and a logical dump/restore of audit and step state.
  A new ledger person does not imply Authentik enrollment.
- Native n8n 2.16.1 import and execution passed for both deterministic mailbox
  fixtures in an ephemeral container with `--network none`. The fixture
  exercises an actual parent/sub-workflow call and checks receipt shape.
  It uses no provider credentials and has no database connection.
- Native Appsmith CE v2.4.2 accepted the portable export in a disposable
  network-disabled instance. Using the existing SignatureGate Playwright
  installation, a synthetic local operator imported and published the app,
  confirmed it was private, loaded the provisioning page in Chromium and
  verified both actions were disabled. Authentik integration and operating
  the provisioning lifecycle through this page remain unverified.
- `make validate` passed (9 existing Authentik regression tests).

## Reproduce and roll back

From this worktree on Test3:

```sh
sudo -n docker run --rm --pull never --network none --user postgres \
  --entrypoint sh -v "$PWD:/source:ro" -w /source postgres:16 \
  -c 'tests/orgworks/native-postgres.sh'
sudo -n tests/orgworks/native-n8n.sh
ORGWORKS_NODE_BIN=/home/rootedops/test3-tools/node-v22.16.0-linux-x64/bin/node \
  ORGWORKS_PLAYWRIGHT=/home/rootedops/SignatureGate/e2e/node_modules/playwright \
  tests/orgworks/native-appsmith.sh
make validate
git diff --check origin/main HEAD
```

The checks use cached images and ephemeral PostgreSQL, n8n and Appsmith
instances with no published ports or attached provider networks.
Each container is removed on exit. The PostgreSQL runner also works without
Docker on a host with the PostgreSQL server binaries and an unprivileged
account. Set `ORGWORKS_PG_BIN` if the server binaries are outside the path
reported by pg_config. No OrgWorks daemon, database, volume or gateway
remains provisioned on Test3 by these checks. Do not clean existing Test3
candidate resources.

For the next isolated deployment, provision separate NOLOGIN roles
`orgworks_gateway` and `orgworks_worker` before applying migrations in
numeric order as the isolated ledger owner. Keep the roles detached from
logins until the corresponding service is configured. Allow no public table
access. To suspend execution, remove worker ingress/egress, terminate only
its connections and disable its login. Restore into a fresh database with
no worker login or provider connectivity. Verify ledger and audit history
and compare external state against the backup cutoff before authorizing
any restored work. For a schema rollback retain a fresh logical capture and
bring up the previous deployment against a separate verified database.

## Remaining implementation and acceptance

1. Implement the Authentik session gateway with organization grant lookup
   and bind Appsmith through a verified per-user session. Add explicit
   role intent and authorization policies, first-party checkpoint verification,
   inventory, resume/reconciliation, and revocation UI and APIs. Prove separate
   global operator, organization operator and non-administrative users
   through the actual API and Appsmith browser.
2. Bind the dedicated n8n worker to the ledger after implementing
   reconciliation-before-mutation and proof-carrying checkpoint completion.
   Exercise concurrent claims, ambiguous outcomes, credential rotation and
   organization-specific offboarding. Worker completion currently accepts a
   typed result from the trusted worker role. Live completion must be gated
   by provider reconciliation and independent runtime authority.
3. Verify the managed MailFlow API against the deployed candidate and add
   a supported credential broker. Keep the production OAuth source and
   shared Authentik flows untouched. Validate board roles and the separate
   synthetic employee enrollment end to end. PurelyMail's documented API
   lacks scope inputs and app-password listing. Google documents a manual
   Essentials invitation path.
4. Integrate OrgWorks with the reviewed #160/#175 backup manifests and
   orchestration when the dependency-group contract is settled. Test restored
   pending work, previously revoked access, protected encryption-key
   restoration and independent provider gating. The current dump/restore
   validates ledger data only.

## Pilot procedure to complete after native acceptance

Prepare a dry-run for the separately authorized existing-person pilot
`ray@dankmushrooms.net` using the reviewed Authentik principal UUID and
source subject. The current ledger requires an existing person to have an
explicit org grant before they can be selected. Review mailbox reservation,
initial access, Essentials admin invitation, user activation, source
association and managed MailFlow entitlement in order. Confirm the same
primary Authentik and MailFlow accounts remain accessible and personal
connections are preserved. Verify a second dry-run does not schedule duplicate
work. Exercise the separate new non-administrative synthetic employee before
authorization. Preview uses no credentials. Real provider mutations and
invitations remain gated on separate operator authorization and completion
of the dependencies above.
