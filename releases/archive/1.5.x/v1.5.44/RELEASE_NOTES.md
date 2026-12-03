# RootedOps 1.5.44 — native orchestration acceptance package

Development phase for #175 / draft #176. No tag, merge, native run or production
change. Preserve prior phase/version entries when integrating predecessors.

Add six application producer wrappers/translations and exact native requirements.
Existing browser harnesses remain authoritative; missing SignatureGate reviewer
negative proof and the absent MP harness are blockers, not mock acceptance.

Add a small real SQLite round-trip workload using actual controller/QGA/worker
locking, receipts and lifecycle. Helpers prepare a new integration clone, two
clean offline guests, sealed private plan, persistent systemd trial and scoped
report. The trial automates duplicate rejection, controller interruption while
its worker survives, boundary stop, resume and sequential execution.

The small trial is recommended for #176; full-stack restore and application
certification retain separate fixtures and evidence. Native Codex must release
active B/C work before any native procedure. See doc/recovery-native-package.md.

December 3 final merge integration retains the accepted native fixture/worker
and QGA lifecycle, merges main plus reconciled #171 explicitly, and preserves
all predecessor release entries. A fresh-dispatch metadata race exposed by push
CI is corrected with bounded read-only observation, without retry or redispatch.
All 92 original focused regressions plus two targeted cases are required. See
doc/test3-final-merge-integration-2026-12-03.md for source/evidence comparison,
CI diagnosis, native acceptance disposition and the separate #167 preview.
