# Recovery contracts

The format-2 bundle inventory, not a manually assembled file list, defines required installed service groups, payloads and image/platform identities. SHA256SUMS verifies bytes but does not alone prove completeness. `scripts/recovery_bundle.py` enforces both inventory and source drift checks. Source-defined group membership must be reviewed with actual mounts/writers when topology changes.

SQL dumps use the service's actual identities. Live raw PostgreSQL volumes are not a substitute for logical dumps; cold embedded database/storage groups require coordinated capture. ERP sites/apps/logs and any independently mounted assets child volume retain their recorded consumer topology. Only explicitly accepted asset symlinks and non-data placeholders are exceptions to normal safe-archive validation. Missing, unsafe or unexpectedly empty payloads fail rather than silently recover an empty application.

Public image recovery uses verified immutable digests and matching platforms. Custom images without a verified published source are archived once per used image ID. Floating rebuilds, arbitrary extra images and edited inventory/checksum files are not recovery substitutes.

`host_recovery.py` creates marked isolated configuration. `full_restore.py` requires a clean target and exact image-preparation receipt; restore markers fence partial attempts. Production binds are quarantined, production signing material remains archived and required original decryption keys survive. Data acceptance checks compare counts, keys, images and scoped archive trees without printing source secrets. Application acceptance remains a separate assertion set.

Persistent orchestration seals reviewed plans and tracks durable phase receipts, actual machine identity, controller liveness and host-wide guest reservation. Local/QGA transport, boundary stop/resume, explicit startup hooks and candidate-specific reports must not manufacture completion from a vanished process or old receipt. The controller does not replace bootstrap/restorer logic or authorize external operations.

Authority: `backup/backup-stack.sh`, `backup/commerce-timer-fence.sh`, `scripts/host_recovery.py`, `scripts/full_restore.py`, `scripts/recovery_acceptance.py`, `scripts/recovery_orchestrator.py` and the producer/adapter helpers. Complete earlier transport, fixture, archive and acceptance detail is retained in the [source record index](../archive/README.md).
