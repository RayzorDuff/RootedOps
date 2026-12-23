# OrgWorks and MailFlow reproduction rehearsal

Scope: a same-host rehearsal on Test3 before its reinstall, on 2026-12-23. It
used a fresh clone, a separate state directory, a new BuildKit builder, newly
built MailFlow images, fresh databases and fresh secrets. It is **not** a
bare-metal acceptance. The procedure is
[development environment recovery](../../operations/orgworks-mailflow-development-recovery.md).

## Passed

| Check | Result |
| --- | --- |
| Source | RootedOps recovery branch; MailFlow `5556e8246899263cec5be0e02c79a97ec7fbe701` |
| Matched build | Backend `sha256:87cd6a65a88e16b29d41382fa6350d8dc83b895ce580051aaf062f738d72b589`, frontend `sha256:0b93cd1b4840a561e11a6da3691ad05410518562e8477ac0ab44cf31a42c3713` |
| Release test | Migration 0082, baseline upgrade, backup and restore, matched rollback |
| Regressions | OrgWorks unit tests, ledger, n8n, gateway worker, broker, native Authentik, Appsmith and recovery package; MailFlow release and recovery bundle tests |
| Integrated start | Reached `ready`; browser lifecycle, organization and machine authorization, managed mailbox, OIDC and four synthetic Google applications |
| Isolation | Docker network internal, no published ports, outbound request blocked |
| Operator path | Six SSH socket forwards connected; launcher script parsed |
| Replay | Stop removed containers, network and private directories; toolchain and images steps repeated; second start reached `ready` |

The build and release test ran at `18c677c`. Later commits changed only how the
ledger and n8n regressions are invoked; regressions and both starts ran at
`1bdba83`.

## Not exercised

- `host-deps`, `browser-deps` and `sudo-grant`: Test3 already had the packages
  and passwordless sudo, and installing packages could have restarted Docker
  under other active work.
- Cached upstream images and the existing Chromium cache were reused, so
  registry download of every pinned digest is unproven.
- The launcher was not run from a Mac, and no human browser pass was made.
- PurelyMail, Google, SMTP and production Authentik acceptance.

## Open findings

- `npm audit --omit=dev` on the reviewed MailFlow revision now reports 3 high
  and 2 moderate backend advisories (`domutils`, `htmlparser2`, `parse5`,
  `sanitize-html`, `semver`); it reported none when the revision was accepted.
  The frontend reports none. The build step does not run the audit.
- Base-image findings recorded in [MailFlow custom images](mailflow-images.md)
  were not rescanned and remain open.
- The shared n8n installer does not recognize resource-locator
  `workflowId` values, so it does not see the OrgWorks parent and child
  relationships (RootedOps 303).
- The evaluation requires unrestricted passwordless sudo.
