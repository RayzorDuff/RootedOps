# Dank WordPress reproducibility integration

PR #167 incorporates main `ab8faff516b95bde8c3dc67daf35d0a96e0d1777`
(version 1.5.44), including #168/#172/#169/#171/#176. No production or Test3
access, deployment, restore, native trial, carrier/identity extension or #178
work occurred. No PR is merged by this work.

The only textual merge conflict was Fresh host workflow coverage. Retain both
the WordPress production-parity tests and all recovery, routing, grouped capture,
independent audit and orchestration checks. Add feature-branch push coverage
alongside pull-request runs. Runtime verifier, MU permission/inode management,
WordPress/CLI Compose parity, synthetic runtime probe, four managed MU sources
and rollback implementation remain byte-identical to accepted #167
`ae6ce388e3d58e948991090f2e63dadd0da9c79e`.

Main's restore implementation is retained, with only #167's already reviewed
tracked-MU preparation call added before Dank archive restoration. Main's
start helper retains its safety checks with #167's managed-MU preparation call.
No image is substituted, no archived private configuration is overwritten and
no old runtime override is deleted. Main's source-site retention and offline
cache guards, cron isolation, grouped default/global mode and native controller
implementation are preserved. Version remains 1.5.44 for this integration.

## Validation and readiness boundary

Local verification includes seven WordPress parity/config/image tests, 21 host
recovery tests, ten Test3 restore tests, all 94 orchestration focused tests,
commerce regressions and release/compile/shell/whitespace validation. Current-head
Linux CI additionally verifies restrictive permissions, four MU mounts, stale
inode detection/recreation, shipping-default PHP behavior and recovery image/
volume/ERP fixtures. Exact published head/results are recorded in the PR.

The implementation is ready for operator merge once those checks pass. This is
**not production activation readiness**. Preserve #166 as open for the private
historical effective-configuration comparison, complete repository-only deployment
review and the applicable browser-driven/n8n/ERP/MP commerce and genuine delivery/
carrier scenarios. Existing C/B recovery, exact runtime/four-plugin verification,
WP-CLI, synthetic HTTP fulfillment/replay/stock guards and browser navigation
remain accepted within their published scopes.

No material runtime or recovery behavior was changed by reconciliation, so the
existing scoped native evidence is not invalidated and another full-stack restore
or two-guest orchestration trial is unnecessary. Before a separately approved
production activation, compare effective configuration privately, retain dated
image/config/mount rollback inputs, perform only targeted parity/fixture checks
for actual configuration changes, and do not enable payments, postage, production
mail/webhooks or unfinished commerce through this merge.

## Merge and rollback

Merge the reviewed #167 head with a merge commit after main's completed
post-merge CI. #174 remains independent optional operator tooling; its draft
and manual authentication/permission requirements do not block #167 code review.
A source-only rollback does not roll back an activated site. Any later production
rollout must retain the exact prior image, private environment, effective config,
managed mounts and persistent volume identities, and use its separately reviewed
rollback procedure. Do not delete recovery inputs or accepted/failed evidence.
