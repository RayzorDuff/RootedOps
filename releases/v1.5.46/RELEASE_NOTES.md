# RootedOps v1.5.46

Release date: 2026-12-03

Prepare the first custom MailFlow release from fork PR #1. Enforce matched
immutable image references and source/base identity checks through the operator
preflight; preserve official image defaults. Extend the existing private,
resource-limited wrappers for pinned-base builds, publication receipts and
synthetic image upgrade/backup/restoration. Reuse the established grouped image
recovery architecture and expand its credential probe to Google application
configuration.

This is an incremental development version without a Git tag. Native Docker
build/publication/image scans, synthetic image acceptance, independent recovery
and real approved Google account acceptance remain operator gates. No production
configuration, mailbox credentials or Test3 activities changed. See
`doc/MAILFLOW-CUSTOM-RELEASE-1.md` for exact commands and rollback constraints.
