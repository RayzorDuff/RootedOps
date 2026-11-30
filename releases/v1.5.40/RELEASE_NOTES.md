# RootedOps v1.5.40

Release date: 2026-11-29

Development phase patch; no tag or production rollout.

The existing backup producer can capture marked generated Test3 projects using
exact Compose project/service identity and verified private networks. It preserves
stopped containers, resolves SQL targets from the manifest, uses generated
scheduling configuration and records capture provenance plus interruption timing.
Test output is restricted to a dedicated local non-pruning destination. A guarded
failure point exercises the existing restart trap. See doc/test3-grouped-backup.md.

Validation: existing recovery-bundle suite (45 tests), five generated-source guard/
producer tests, shell syntax and release checks. Native capture, downtime comparison
and independent restoration are separate acceptance gates. Production keeps its
existing global default; grouped mode remains opt-in pending acceptance.
