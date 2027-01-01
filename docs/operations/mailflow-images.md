# MailFlow custom images

Use a clean MailFlow source checkout and the reviewed RootedOps MailFlow tools
checkout. The image pair must have one source revision and pinned bases.
The standard Compose configuration selects the official images unless both
custom references are configured. Use the reviewed deployment wrapper to
validate pairing and verify registry recovery. Record the previous pair before
changing the service.

## Build and verify locally

The build candidate is `4.5.3-rootedops.2` on the `downstream/rootedops` branch.
Do not promote `4.5.3-rootedops.1`; its backend dependencies have known advisories.

Use a Test3 owner account with Docker sudo access, Buildx, and the selected
development lock. Dependency installation and image builds require registry
access. Test application and PostgreSQL containers use an internal network and
synthetic state. The scripts use `MAILFLOW_REPO`, `MAILFLOW_DEV_DIR`,
`MAILFLOW_DEV_CPUS` and `MAILFLOW_DEV_MEMORY` for local paths and test limits.

```bash
export MAILFLOW_REPO=/home/rootedops/MailFlow-Native
export MAILFLOW_NODE_BASE='node@sha256:1314fb30ec37592d5845e5a160d522c0e680972aa534549940b8d73bde88481a'
export MAILFLOW_FRONTEND_BASE='caddy@sha256:003a97808e781aa9f7e75cc2f43d34d461099031faf5e20faefb9f61126836f0'
export MAILFLOW_BASELINE_BACKEND_IMAGE='ghcr.io/maathimself/mailflow-backend@sha256:1376df954db75ccd127d6937c24c1bf7f4183fc4e141f75b66e22c9bd2dc1998'
test "$(git -C "$MAILFLOW_REPO" rev-parse HEAD)" = 627631f0ad471b57e5f1af0a0cbec82e2f8e3cd9
bash scripts/mailflow-dev-test.sh full
bash scripts/mailflow-dev-audit.sh
MAILFLOW_RELEASE_BUILD=1 bash scripts/mailflow-dev-build.sh both
bash scripts/mailflow-dev-release-test.sh
```

Record both image IDs, source labels, immutable base references and platform.
Scan the final runtime images for OS and language package findings with a
current advisory database. A production dependency audit is a separate check.
Resolve or explicitly disposition findings before promotion. Keep logs and
registry authentication outside the repository.

## Publication and rollback

With approved registry authentication, resolve the authorized published pair
through `mailflow-dev-publish.sh`. The existing wrapper checks that both
published digests recover anonymously. Keep immutable image receipts and
protected encryption configuration with the backup. A local test tag has no
published recovery digest.

Run the deployment preflight before applying a reviewed release.
Production deployment requires separate authorization.

```bash
bash scripts/mailflow-deploy.sh "$PRIVATE_ENV_FILE" "$REVIEWED_MAILFLOW_SOURCE_SHA"
```

Before additional-client grants exist, verify baseline schema and key
compatibility on a copy before selecting the official pair. After additional
client grants exist, older images may be unable to renew them. Prefer the
last accepted custom pair and original encryption and client configuration.
A return to the official pair requires reviewed reauthorization and data
retention planning. Keep the original backups and do not restore over
subsequent mail or settings just to roll back images.

See [Backup and recovery](backup-and-recovery.md) for the shared restoration
procedure and [native application acceptance](../engineering/acceptance/mailflow-images.md)
for evidence and remaining gates.
