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

December 3 integration: merge current main 8cef6136b42ec39c09fdd971709f66c2c62b4401
without changing the accepted grouped producer/image implementation. Retain all
ERP recovery, test-site retention, cron/routing fixes and release entries from
#168/#172/#169. The CLI supports both offline image preparation and guarded ERP
site retention; regression coverage verifies both dispatch paths. Default global
mode and separate production activation approval remain unchanged.
