# OrgWorks and MailFlow development environment recovery

Rebuild the integrated, synthetic OrgWorks and downstream MailFlow evaluation
on a newly installed isolated host. This is a development profile for draft
work. It is not part of a default or production RootedOps installation, and it
needs no external provider credentials.

Everything is regenerated: local secrets, certificates, databases, the
Authentik configuration, the Appsmith application and the n8n workflows.
Nothing is restored from the previous host.

## Where each command runs

| Label | Meaning |
| --- | --- |
| **Mac** | Operator workstation |
| **Host** | Test3 as the deployment user `rootedops` |
| **Host (sudo)** | Test3 as `rootedops`; the command asks for the sudo password |

## 1. Confirm the new host baseline

Start after the base installation in the clean Test3 reinstall runbook has
passed its Stage 4 verification (`test3-clean-rebuild.md`). This profile does
not use the base stack's databases, Authentik, n8n or Appsmith; it only needs
the host, Docker and Nginx.

**Host**

```bash
lsb_release -ds; uname -m          # Ubuntu 24.04, x86_64
docker --version; nginx -v
free -g; df -h /                   # at least 9 GiB available RAM, 30 GiB free disk
```

The MailFlow build requires 5000 MiB available. The running evaluation uses up
to about 8 GiB, so stop other large workloads first if the check fails.

## 2. Check out the coordinated revision

The recovery branch contains draft PR 180 (MailFlow images) and draft PR 181
(OrgWorks) merged together, plus this profile. Use the exact commit recorded on
the recovery pull request.

**Host**

```bash
export OWM_SHA=REPLACE_WITH_RECORDED_40_CHAR_RECOVERY_COMMIT
git clone https://github.com/RayzorDuff/RootedOps.git "$HOME/RootedOps-OrgWorks"
git -C "$HOME/RootedOps-OrgWorks" checkout --detach "$OWM_SHA"
cd "$HOME/RootedOps-OrgWorks"
```

MailFlow source is cloned by the build step at
`5556e8246899263cec5be0e02c79a97ec7fbe701` (branch `downstream/rootedops`,
version `4.5.3-rootedops.1`).

## 3. Install host requirements

**Host (sudo)**

```bash
scripts/orgworks_mailflow_dev.sh host-deps
scripts/orgworks_mailflow_dev.sh sudo-grant
```

`sudo-grant` is a deliberate, manual decision. The evaluation runs as
background user services that call Docker, `nsenter` and Nginx through
`sudo -n`, so they cannot prompt for a password. The grant is unrestricted and
equivalent to root. Use it only on the isolated development host and remove it
with `sudo-revoke` when the evaluation is over. The clean-install runbook does
not otherwise configure passwordless sudo.

## 4. Create the toolchain and pull images

**Host**

```bash
scripts/orgworks_mailflow_dev.sh toolchain
scripts/orgworks_mailflow_dev.sh browser-deps      # asks for sudo
scripts/orgworks_mailflow_dev.sh images
```

Versions are locked in `tests/orgworks/toolchain/` and in the script. Images
are pulled by digest. A local tag that already names a different image stops
the step and is left unchanged.

## 5. Build and verify MailFlow

**Host**

```bash
scripts/orgworks_mailflow_dev.sh build
```

This builds both images from the same revision with pinned base images, runs
the synthetic upgrade, backup, restore and rollback test against the official
4.5.1 pair, and then writes
`~/.local/share/orgworks-mailflow-dev/mailflow-qualification.json`. Expect
`SYNTHETIC_UPGRADE_BACKUP_RESTORE_PASSED` and
`SYNTHETIC_BASELINE_MATCHED_ROLLBACK_PASSED`.

The build does not audit dependencies. Run `scripts/mailflow-dev-audit.sh` with
`MAILFLOW_REPO="$HOME/.local/share/orgworks-mailflow-dev/mailflow-src"` and
review the [open findings](../engineering/acceptance/orgworks-mailflow-rehearsal.md#open-findings)
before any use beyond isolated evaluation.

A rebuild produces new image IDs, and the frontend build installs an unpinned
Alpine `openssl` package, so it is not bit-for-bit reproducible. The harness
accepts only the pair named in the receipt or the historical pair
(`sha256:a2fae229…` backend, `sha256:b1fb1966…` frontend).

To reuse the historical binaries instead, copy
`mailflow-accepted-5556e8246899.tar.gz` from private storage, check its SHA-256
against `SHA256SUMS`, and run `gunzip -c <archive> | sudo docker load`.

## 6. Run the isolated regression suites

**Host**

```bash
scripts/orgworks_mailflow_dev.sh regressions
```

## 7. Start the integrated evaluation

The start step creates the synthetic PostgreSQL database and migrations,
Authentik applications, providers and identities, the Appsmith workspace,
datasource bindings and published viewer, the n8n credential and workflows,
the gateway, the credential broker, synthetic mailboxes and synthetic Google
OAuth applications. No manual initialization is required.

**Host**

```bash
scripts/orgworks_mailflow_dev.sh start
scripts/orgworks_mailflow_dev.sh status    # expect: Evaluation state: ready
```

The environment expires after about four hours and removes its own containers,
network and private directories.

## 8. Retrieve access details and connect from the Mac

**Host**

```bash
scripts/orgworks_mailflow_dev.sh access
```

The output lists the current socket paths, URLs and the commands that print
the generated synthetic credentials over SSH. Credentials are never committed
and change on every start.

**Mac**

```bash
ssh rootedops@appsmith-test3.dankmushrooms.net \
  'cd ~/RootedOps-OrgWorks && scripts/orgworks_mailflow_dev.sh launcher' > /tmp/owm-launch.sh
sh /tmp/owm-launch.sh
```

The launcher opens the SSH forwards and a throwaway browser profile with the
evaluation certificates pinned. Set `ORGWORKS_OPERATOR_HOST` on the host if the
SSH destination differs.

## 9. First integrated browser acceptance pass

In the opened browser:

1. Sign in as the synthetic global administrator and load the Dank Mushrooms
   organization. All ten OrgWorks sections render.
2. Run a dry run, submit and approve a synthetic mailbox request. Its status
   advances without contacting a provider.
3. Sign in as the organization-scoped administrator. The other organization is
   denied.
4. Record the collaboration checkpoint, then revoke one organization's access
   and confirm only that organization's entitlement changes.
5. In MailFlow, confirm the managed mailbox, the machine API grant and the
   synthetic Google OAuth applications. Do not start a live Google
   authorization.

Record the revision, the MailFlow image IDs and the result of each step. This
is synthetic acceptance only; PurelyMail, Google and SMTP acceptance remain
open.

## 10. Stop or reset

**Host**

```bash
scripts/orgworks_mailflow_dev.sh stop
scripts/orgworks_mailflow_dev.sh sudo-revoke       # when finished; asks for sudo
```

To reset, run `stop` then `start`. Each start uses a new database and new
secrets.

## 11. Diagnose and resume

Every install step can be run again after a failure.

| Symptom | Action |
| --- | --- |
| `Passwordless sudo is required` | Run `sudo-grant` (step 3) |
| `Local tag ... names a different image` | Inspect the tag; remove it only if nothing uses it |
| `Need at least 5000 MiB available` | Stop unrelated workloads, run `build` again |
| `Prerequisite mismatch` for MailFlow | Run `build` again to produce a matching receipt |
| `Evaluation state: failed` | Read the printed log lines, then `stop` and `start` |
| `systemd --user bus is unavailable` | Run `host-deps`, log out and back in |

Unit logs: `journalctl --user -u orgworks-native-evaluation` and
`journalctl --user -u mailflow-native-evaluation`. Logs can contain synthetic
secrets; keep them private.
