# Reviewed deployment source inventory

`manifest.json` preserves the original reviewed candidate inventory byte-for-byte, including its source revision and artifact hashes. It is input to the deployment-manifest CI check, not an apply-all list or proof of installed production state. When preparing a new deployment, review and deliberately update its inventory with the source changes; do not infer unapplied migrations from it.

Use [operations](../../docs/OPERATIONS.md) and [upgrading](../../docs/UPGRADING.md) for current change procedures. Historical deployment discovery and closeout explanations are indexed in the [source archive](../../docs/engineering/archive/README.md). The former `doc/deployment/manifest.json` location is retired.
