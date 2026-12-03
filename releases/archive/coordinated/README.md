# Historical coordinated release packets

[2026.12/](2026.12/manifest.json) preserves all six original preparation records byte-for-byte. Their preparation-stage language is historical; the release was published and accepted within its recorded scope. Use [release maintenance](../../../docs/DEVELOPMENT.md#release-maintenance) and [backup operations](../../../docs/operations/backup-and-recovery.md) for current procedures. Do not reopen completed gates from this packet.

[index.json](index.json) records every original path, source revision, byte length and SHA256, plus final component identities and the hash obtained from the published compatibility receipt. Historical relative links resolve against each original path at its recorded revision, not against this relocated directory. The original manifest is immutable: its SHA256 is `525a4b834b11d968a64047939d1a00d8d10d79e580f963752049224912e2f0b3`.

The [published receipt](https://github.com/RayzorDuff/RootedOps/releases/download/v1.6.0/2026.12-release-receipt.json) remains unchanged. Default coordinated validation checks history at recorded commits; explicit future-candidate validation checks current files. Never regenerate this receipt or replace published assets.
