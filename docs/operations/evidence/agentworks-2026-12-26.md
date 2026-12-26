# AgentWorks production rollout evidence — 2026-12-26

Approved merged release 254d1751734cf54c1c44bf4081344a9f2e6726ad (PR336). Omnigent v0.24.0 unchanged. Isolated release checkout; production checkout untouched by merge.

- Added persistent 4 GiB swap; total 6.7 GiB.
- Broker installed, healthy; ai-rooted and ai-dank migrated preserving host IDs; ai-edanks configured but left inactive, enabled.
- Off overlay receipt 20261226T181637Z-9dc8f8; audit receipt 20261226T181838Z-3a0d18. Both preserved 76 conversations and PostgreSQL container 8e6c2a62e3fe. HTTP health 200 and unauthenticated rejection 401.
- Server and worker audit enabled. 57 existing authorization records preserved. RootedOps project registered read-only for ai-rooted; no active assignments.
- Operator discovery renewed successfully using local device grant/public approval/public discovery; public grant 403 cause unconfirmed.
- Native session 047a3772adf04039bb5c51cdd09bf2da, Claude Code 2.1.358, Sonnet 5.6 Team. wc returned 3 fixture.txt. Manual launch selection did not propagate (API auto); terminal Shift-Tab enabled manual. Operator allowed touch qualification-approved.txt and denied touch qualification-denied.txt. Filesystem confirmed approved present, denied absent, original fixture SHA256 unchanged (4fdbc441ea7b546100e086ac1e4fc5ae6749b7314311c99db05be450eca12996).
- Pre-reboot baseline 19:01:29 UTC: 34d21h uptime, 6.1 GiB available RAM, 137 GiB free disk, no failed system units, Omnigent/PG healthy, broker healthy zero assignments/tokens, commerce fence absent, Dell tunnel running, checkout tax/order operator running, catalog sockets listening, admission/stock/notification timers waiting. ai-rooted and ai-dank active enabled, ai-edanks inactive enabled, all linger enabled.
- Private evidence under ~/.local/state/rootedops/agentworks-qualification and omnigent-rollout. Do not publish raw credentials or private archives.
- Earlier privileged recovery test inadvertently fenced production commerce; restored all nine enrolled components before rollout. Never repeat privileged recovery tests on production. Full standing-authorization recheck and USPS timer comparison still pending.
- Operator directed deferral of comprehensive synthetic acceptance in favor of BookWorks operational use. Mandatory enforcement remains unqualified; audit is not protection. Reboot and post-reboot verification not yet performed at time of this record.

See ../agentworks-deployment.md and #333, #337. 
