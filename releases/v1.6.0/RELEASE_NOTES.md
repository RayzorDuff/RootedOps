# RootedOps 1.6.0

Prepared December 3, 2026; unpublished pending operator review. System release: 2026.12.

Reproducible infrastructure and WordPress deployment, four managed plugin identities, recovery image/inventory capture and persistent resumable recovery orchestration consolidate the 1.5.x development cycle. Independent Test3 A/B/C acceptance includes images/platforms, archive trees, database counts, private routing and restart/reboot checks. December 3 production repository Compose and runtime verification passed.

Global and grouped backups retain drift detection, remote verification and retention. Production backup 20261203-185614 verified 74 files with zero differences. Consistency is per dependency group. This candidate adds opt-in commerce timer fencing, natural in-flight writer drain and INT/TERM cleanup; production activation and the first scheduled grouped backup remain pending. Global remains default and rollback. This is the only runtime difference from accepted production.

Accepted ERPNext services, identity recovery and board onboarding retain their proven scope. Broader revocation and commerce acceptance remain separate. Native installer fixture umask portability was already corrected in the baseline. The operator confirmed production NACHA file import into High Plains and closed payroll issue #6 during the release audit.

Routine PRs now use SHAs and Unreleased entries. Historical 1.5.x notes are archived with checksum/path/commit indexing; 1.5.45 remains the immediate rollback baseline. Metadata requires no migrations, credential changes or container recreation.

Full commerce/payment/settlement/refund, delivery/carrier, paper-upload functional, QR continuity and portable-image prerequisites remain where unaccepted. OrgWorks, MailFlow custom builds, USPS, Clover Flex and Moov work are excluded.
