# Omnigent repeatable rollout: Test3 acceptance

Scope: the version-controlled `scripts/omnigent_rollout.sh` / `scripts/omnigent_rollout.py`, run against a real Docker/Compose engine on the Test3 host. It does not establish production readiness, live identity-provider login, live provider inference, or anything about billing. Raw receipts, backups, `.env` and logs stay on Test3 and are not in Git.

## Recorded source

| Item | Value |
| --- | --- |
| Tested revision | `8c9d4badba08c0dda94e6a9a852aaadb5dd718e4` (branch `feature/omnigent-p0-integration`, based on `origin/main` `28b8f81`), delivered to Test3 as a git bundle into a private clone |
| `scripts/omnigent_rollout.py` SHA-256 | `a7a129d6ac7158c239a8017d2ecd2afe1f7b5d24459e1cd70328316d3f94e05c` |
| `scripts/omnigent_rollout.sh` SHA-256 | `8ca740ab2d596c4ad524eff3c6be89cfdfa6dcfc27dc54f5ef5d0a1272856e3c` |
| Pinned images | server `v0.24.0@sha256:c5d7fad3…5b076`, PostgreSQL `16.14-alpine3.22@sha256:786dab39…dffdbc` |
| Host | Test3 (Docker 29.1.3, Compose 2.40.3); existing unrelated stack left untouched |
| Disk | used 290,675,142,656 B before, 292,184,813,568 B after (+1.5 GB: images, volumes, backups); 28.2 GB free after |

Test identity provider: a discovery-only stub with a private CA (no login can succeed, so no session, provider or inference could start). All secrets were generated synthetic values on Test3.

## Results (real engine)

| Scenario | Result |
| --- | --- |
| Plan on empty host | read-only; no state directory created |
| Cookie secret of 48 hex characters | refused by validator (exit 5); found because the first real apply failed at server start. The validator now enforces 64 hex characters |
| First apply with that failure | health failure, automatic rollback stopped the new containers, volumes preserved, receipt written with a scrubbed log tail |
| Apply over half-installed services | resumed: database started, quiesced backup, application recreated, health and unauthenticated-401 checks passed |
| Repeat apply | `no_change`; container IDs and start times identical (no recreation). Found and fixed: Compose labels an `up --no-deps` container differently from `config --hash`, which made every plan show "recreate" |
| Add managed agents (`ro-claude-code`) | applied with backup; agent directory activated, only `omnigent` recreated, 3 synthetic conversations preserved (identity fingerprint equal), repeat apply `no_change`, `verify` passed |
| `rollback --receipt` | configuration only: agent key and directory reverted, unrelated settings kept, conversations identical, health restored |
| `restore-check` on a real backup | isolated no-network PostgreSQL restore matched the 3 conversations; throwaway container removed; in-place restore not performed |
| `restore-check` on a corrupted copy | refused (`backup_corrupt`), nothing restored |
| Invalid configuration | refused before any change |
| Stale, missing, or unauthenticated worker evidence | refused (`evidence_stale`, unreadable file, `not_authenticated`); containers untouched |
| Insufficient backup storage | refused (`insufficient_backup_storage`) |
| Failed startup (issuer the certificate does not cover) | automatic configuration rollback to the previous settings, health restored |
| Process killed after recreation | next apply refused (exit 4) until `recover`; `recover` restored the recorded configuration and health |
| Concurrent run | second run exit 3, nothing changed |

All 38 rollout tests and 40 workspace tests run against a fake Docker CLI in CI; the workspace tests also pass on Test3. Real Compose behaviour is covered only by the Test3 runs above.

## Not established

- Test3 has no `ai-rooted`, `ai-edanks` or `ai-dank` accounts, so cross-account recovery between real worker accounts was not run; the workspace manager has only been exercised by its unit suite, locally and on Test3 as the deploy user.
- The workspace manager is wired into the orchestration launch path and verified only against synthetic local remotes; no Omnigent session was created through it, and session dispatch remains disabled.
- Database restoration in place was deliberately not run. The billing guard and free-provider acceptance plans are unit-tested with mocks only; no free worker was activated, no live provider or usage collection ran.
- No production deployment, live login, provider canary or credential transfer occurred.
