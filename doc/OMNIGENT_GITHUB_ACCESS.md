# Interim Omnigent repository access

Operator-only, per explicitly approved worker/repository pair. No automatic grants. Run the helper as the target Unix worker, never root. Use an absolute readable script path. Existing RootedOps default SSH key is retained.

For each approved BookWorks or SignatureGate worker, substitute the repository name:

    sudo -H -u ai-rooted python3 /absolute/path/scripts/omnigent_github_access.py prepare RayzorDuff/BookWorks --apply

Register only the printed public key in that repository's GitHub Settings / Deploy keys. Enable write access only when approved. Repeat for other approved accounts. Never copy private keys into Git, logs, bundles or another account. Verify GitHub host keys independently before use; do not disable host verification.

    sudo -H -u ai-rooted python3 /absolute/path/scripts/omnigent_github_access.py verify RayzorDuff/BookWorks --push-dry-run

The helper checks canonical SSH, HTTPS and ssh:// URLs with .git suffix. Push dry-run does not create a branch and does not establish permission to bypass branch protection. Inventory reports local key presence, not verified remote permission. Existing conflicting aliases or identities require manual review. Existing malformed Markdown URL rewrite entries should be reviewed and removed explicitly, not silently deleted. Legacy RootedOps verification: use verify RayzorDuff/RootedOps --legacy-rootedops; HTTPS may need separate authentication, so a failure does not invalidate prior SSH-only acceptance.

## Observed acceptance

Three workers passed SSH reads for RootedOps and MushroomProcess and MushroomProcess push dry runs. HTTPS and ssh:// variants were not tested. BookWorks and SignatureGate remain unprovisioned. The new helper has not yet been tested; review and run synthetic configuration/idempotence/conflict tests before production use.

## GitHub App transition

Keep repository identity and authorization separate from transport. Registry must distinguish read, branch write, PR creation and issue updates, with freshness, worker/task scope and explicit approvals. Use short-lived repository-scoped installation tokens issued by an authorized broker, not shared app private keys in worker homes. Preserve branch protections and separate publication approval. No token-bearing remote URLs or logs. Revoke/retire deploy keys only after equivalent access is verified; restore by reprovisioning, not copying credentials. Integrate with completed-work delivery when publication is unavailable. Refs #212 #216 #210.
