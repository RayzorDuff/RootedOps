# MailFlow custom release 1: candidate and operator acceptance

This is an internal fork candidate, not production approval. The MailFlow source
candidate is `35b021c90c0fc0a2344060b9690cab69487138da` on
`feat/google-oauth-providers` (PR #1). It includes upstream 4.5.2 at
`7e45632765b3cf342bdd6b5fae7ac10475093966`. Dependency remediation is isolated in
`0afd73c4751b58ce22cc5ce4d4b498551c1981ed`; functional and security design/evidence are in the fork's
`docs/development/`. Managed mailbox provisioning PR #2 stays separate.

RootedOps owns images, secrets, deployment and recovery. MailFlow owns generic
mailbox authentication. OrgWorks/OpsWorks #178 owns organization-specific
provisioning and entitlements. There is no domain-wide delegation in this release.

## Repository validation evidence

The published MailFlow candidate has tree
`0495e6f6a95df9f5f576e913cf1676c01f28bdae`, identical to the source tree tested
locally. Under Node 22.23.5 with UTC PostgreSQL 18.7:

- Complete backend: **4,949 passed, 3 skipped**, 286 files passed, one skipped.
- Complete frontend: **4,831 passed, zero failures/skips**. This complete run was
  performed before the final backend-only display-name preservation fix. The
  final candidate's complete frontend subtree remains byte-identical:
  `f610d8e9b877f8e06ce1496404be21835508533c`.
- The final backend-only follow-up preserves custom mailbox display names during
  reauthorization; its complete backend suite and lint checks were rerun.
- Backend lint, plugin boundary lint, frontend lint and production build passed.
- Complete dependency audits, including development dependencies: **zero
  vulnerabilities** for each component. Production-only audits are consequently
  clear as well; native wrappers must repeat them for the accepted source.
- RootedOps: existing image recovery suite **49 passed**; dedicated release
  validation tests (7) and `make release-check` passed. Native wrapper execution,
  final container scans and real Google authorization are still gates.

The three backend skips are existing upstream cases: two Microsoft placeholder
checks conditioned on shipping a built-in app, and the already-skipped Watch
classification concurrency scenario. New Google tests are not skipped when a
test database is configured. An earlier full run exposed a timezone-dependent
fixture under Denver time; rerunning the complete suite with UTC, matching the
existing Alpine development wrappers, passed. An overly broad dependency refresh
was narrowed to retain validated editor/DOM packages; both earlier frontend
failures passed an 81-test focused run before the complete green run above.

## Current readiness

No Docker engine or production Linode connection is available in this development
workspace. No custom images have been built/published here; no immutable image
references exist yet. The scripts below are repository implementation requiring
native acceptance. Do not substitute their syntax checks or unit tests for a
successful host run. Record final suite evidence and outstanding gates in PR #1,
PR #180 and issue #144.

`mailflow_release.py` validates Compose's resolved images, rejects half pairs,
mixed official/custom images, mutable references, source-label/base-image drift,
and mismatched image identities. It pulls but starts nothing and uses the
existing anonymous registry verifier before recording private receipts.
`mailflow-deploy.sh` requires that preflight before application-container updates.
Raw `docker compose` does not enforce cross-variable pairing; use this entry
point for custom releases. Existing official Compose defaults remain unchanged.

## Consolidated native validation checkpoint

Run as the ordinary `dankmushrooms` user. Preserve the existing development
checkout and detached RootedOps release worktree. Do not use production databases,
credentials, mailboxes or Test3. A dirty checkout is a stop condition.

```bash
cd "$HOME/mailflow"
test -z "$(git status --porcelain)"
git fetch origin feat/google-oauth-providers
git switch feat/google-oauth-providers
git pull --ff-only
SOURCE_SHA=35b021c90c0fc0a2344060b9690cab69487138da
test "$(git rev-parse HEAD)" = "$SOURCE_SHA"

# Use the exact reviewed PR #180 revision recorded in its acceptance comment.
# In the already-existing detached worktree, after verifying it is clean:
git -C "$HOME/RootedOps-mailflow-release" fetch origin feature/144-mailflow-custom-images
# git -C "$HOME/RootedOps-mailflow-release" checkout --detach ROOTEDOPS_REVIEWED_SHA
RELEASE_TOOLS="$HOME/RootedOps-mailflow-release/scripts"

bash "$RELEASE_TOOLS/mailflow-dev-test.sh" full
bash "$RELEASE_TOOLS/mailflow-dev-audit.sh"

# Resolve current bases once; retain these digests in the release receipt.
sudo docker pull node:22-alpine
sudo docker pull caddy:2-alpine
sudo docker pull ghcr.io/maathimself/mailflow-backend:4.5.1
export MAILFLOW_NODE_BASE="$(sudo docker image inspect --format '{{index .RepoDigests 0}}' node:22-alpine)"
export MAILFLOW_FRONTEND_BASE="$(sudo docker image inspect --format '{{index .RepoDigests 0}}' caddy:2-alpine)"
export MAILFLOW_BASELINE_BACKEND_IMAGE="$(sudo docker image inspect --format '{{index .RepoDigests 0}}' ghcr.io/maathimself/mailflow-backend:4.5.1)"
MAILFLOW_RELEASE_BUILD=1 bash "$RELEASE_TOOLS/mailflow-dev-build.sh" both
bash "$RELEASE_TOOLS/mailflow-dev-release-test.sh"
```

The existing lock, memory floor, CPU/memory limits, private logs and scoped
cleanup apply to all development wrappers. The synthetic image test creates only
internal networks, disposable containers and a private temporary SQL dump. It
runs the official baseline on an empty synthetic database, seeds disabled fake
OAuth accounts with encrypted credentials/configuration, upgrades to the
candidate, checks frontend/backend health, dumps/restores into a different
synthetic database and checks decryption after candidate startup. It has never
been executed against production data. Native image and database tests remain
outstanding until the operator supplies their successful logs.

Pinned bases plus committed lockfiles provide repeatable source/dependency/base
inputs, not a promise of bit-identical image layers (apk indexes and build
metadata can change). Record image IDs, actual digests, platform, all base digests
and the source revision. Scan the final backend and Caddy images for OS/library
findings before acceptance; an npm audit does not cover those layers.

## Distribution and full-host recovery

After candidate validation, use an approved registry account with package push
access. Do not place registry credentials in `.env`, Git, command logs or reports.
Authenticate through Docker's supported login mechanism and make the two packages
anonymously pullable for recovery before running verification.

```bash
bash "$RELEASE_TOOLS/mailflow-dev-publish.sh" "$SOURCE_SHA"
```

Publication uses full source-SHA tags solely to obtain the pushed registry
digests. Production selection uses the digest references in
`~/mailflow-dev/releases/$SOURCE_SHA/images.env`, paired with `registry.json`.
Source and immutable base labels are checked for both images before any push.
Publication failing anonymous verification is a blocked release, even if the
authenticated push succeeded. Do not deploy private images using an unproven
registry recovery path. Preserve corresponding fork source and GPL notices.

Reuse the existing grouped nightly backup architecture. `recovery_bundle.py`
records every installed MailFlow service image; anonymously verified published
images are pinned by digest, and genuinely local/unpublished custom images are
included in the existing custom-image archive. Registry outages fail closed;
they are not silently converted into an archive fallback. Custom local tags
alone are not recoverable evidence. Store registry receipts with operator release
evidence; the image inventory independently captures the actual running image IDs.

Whole-database RootedOps dumps also contain transient tables. Both restore entry
points now execute `mailflow_restore_transient.sql` **after** original COPY-count
verification and **before** application startup, clearing only `sessions` and
`kv_store`. This aligns with MailFlow's own native backup exclusions and prevents
restored authorization state/session replay while preserving durable mailbox and
configuration data. Do not apply this cleanup to live production.

The existing `db/mailflow-postgres.sql.gz` includes `system_settings` (additional
Google apps), `integration_config` (default app), mailbox rows, settings and cached
messages. Protected `meta/.env` must retain `MAILFLOW_ENCRYPTION_KEY`, the original
default Google client configuration and other required secrets. The full-host
restorer already preserves MailFlow encryption/session keys. Never generate a
replacement encryption key for restored ciphertext. The read-only native
MailFlow recovery probe now verifies additional Google and default integration
client secrets as well as mailbox/OIDC credentials without contacting providers.

On a **separate fresh recovery host**, outside existing Test3 work, follow the
current `fresh-host-recovery.md` preparation/checksum/image preparation/full-restore
procedure. `full_restore.py --prepare-images` verifies registry/archive bytes and
pins isolated Compose before starting services. Record that both MailFlow image
identities/platforms match the release and source. Run the existing isolated
MailFlow read-only credential probe, confirm settings/counts/IDs and then the
application acceptance. This independent recovery gate remains outstanding.

## Real authorization and isolation gates

Use only explicitly approved test accounts and an isolated HTTPS callback host.
Preserve the shared production instance. An approved Google test account must be
admitted by each application's Google consent settings; source code cannot
satisfy Google's app verification or account-access policies.

1. Configure an ordinary non-admin user and another user. Confirm only the admin
   can list/manage applications and that responses never contain client secrets.
2. Connect one approved personal Gmail mailbox and one approved organizational
   Workspace mailbox with their respective apps. Record mailbox IDs and client IDs
   without tokens. Confirm a user cannot repair another user's mailbox.
3. Exercise IMAP and SMTP, wait for renewal or trigger the reviewed isolated test
   refresh, then repeat using cached returned state. Confirm original client use,
   rotated-token retention and successful second renewal. Never expose tokens.
4. Disable an app for new connections. Confirm new consent is unavailable while
   its existing test mailbox renews and repairs with that original app. Removing
   or replacing a dependent default app must fail; adding a second app must work.
5. Exercise two authorization tabs, denial/retry, wrong-mailbox repair, callback
   replay and changed ownership/client configuration. Confirm failures do not
   modify another account or fall back to another application's credentials.
6. Verify pre-existing password IMAP/SMTP and Microsoft OAuth test accounts still
   connect, send, renew and repair. Inspect IDs/settings/cached-message counts.
7. Repeat backed-up test data restoration with the original encryption key and
   matched images in outbound-isolated recovery. No restored worker may contact a
   provider until the separately approved authorization test phase.

Synthetic PostgreSQL regressions cover these data/authorization boundaries but
cannot establish successful Google consent, Gmail IMAP/SMTP behavior or native
image recovery. These live test gates require operator evidence before release.

## Production deployment and rollback, after separate approval

Take a successful grouped backup using the existing operator procedure. Verify
checksums, MailFlow SQL and private key/config payloads, plus both running image
references and a tested recovery copy. Record the approved release and previous
image pair. Keep the image/data backup made before enabling additional clients.
In a private working copy of production `.env`, set both immutable image values
from the accepted receipt; review without printing secrets.

```bash
# Preflight only: starts no services.
bash "$RELEASE_TOOLS/mailflow-deploy.sh" "$HOME/RootedOps/.env" "$SOURCE_SHA"
# Only after explicit production approval and successful backup/acceptance:
# bash "$RELEASE_TOOLS/mailflow-deploy.sh" "$HOME/RootedOps/.env" "$SOURCE_SHA" --apply
```

The update uses `--no-deps` on the two application services, preserving the running
database. Verify health, normal sign-in, mailbox IDs/counts/settings and renewals;
inspect only sanitized logs. Enable additional applications only after the custom
image recovery path has passed acceptance and the operator approves live changes.

**Before additional-client grants exist:** restoring the previous matched image
pair may be sufficient after schema/data compatibility review. Preserve the SQL
backup; avoid restoring old data over subsequent messages or settings.

**After additional-client grants exist:** official MailFlow cannot necessarily
renew those grants. Prefer forward recovery with the last accepted custom images,
original key and original client configurations. A rollback to official images
requires an explicit mailbox-by-mailbox migration/reauthorization plan and operator
approval; restoring a pre-enablement SQL snapshot can lose later messages/settings
and is not a default rollback. Do not silently strand organizational mailboxes.
