# Historical engineering records

This directory preserves complete pre-reconciliation source documents. They are **not current operating instructions**. Use the [documentation index](../../README.md) for maintained procedures and [SPEC](../../SPEC.md) for current invariants.

[source-index.json](source-index.json) records each original path, source commit, byte hash, preserved sections and maintained guide. Files beneath `source/` retain their original bytes, including obsolete status and historical examples. Their relative links use their original locations; open the original path at its recorded Git revision when following historical references. Do not silently rewrite those bytes to make a later story look consistent.

The records include installation, payroll/banking, commerce, identity, publication and recovery details. Original implementation facts must be checked against current source before reuse. Organization-specific addresses, identity assumptions and private/provider prerequisites are not generic defaults.

Published version records remain under [releases](../../../releases/README.md), including 44 archived incremental release directories and retained rollback metadata. The documentation inventory and completed reconciliation map live under engineering context. A directory name does not make sensitive content private; credentials and private evidence remain outside Git.

Original snapshots can contain historical trailing whitespace. Git whitespace diagnostics are disabled only for this byte-preserved source subtree; the documentation checker verifies every original hash/commit. Maintained guides retain normal whitespace checks.
