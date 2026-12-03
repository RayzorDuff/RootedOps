# RootedOps 1.5.42 — persistent isolated recovery orchestration

Development phase for issue #175; no tag, merge, production rollout or native
Test3 execution is included.

Add a Python controller and target worker around the existing image preparation,
full restore and independent data audit. Explicit isolated plans pin source,
input and target identities. Durable receipts, Linux process birth checks, target
locks, boundary stops and bounded read-only readiness retries preserve failed
state and prevent duplicate or dependent execution.

Local/offline-QGA transports, finite systemd execution and limited HTTP acceptance
are documented in `doc/persistent-recovery-orchestration.md`, including runtime
predecessors, operator commands and a future synthetic guest acceptance procedure.

Repository regression/failure-injection tests are separate from native acceptance.
The existing restorer, producer and active native ERP continuation are unchanged.
Complete predecessor integration and native acceptance before adoption. Preserve
all prior phase/version entries when integrating the open recovery branches.
