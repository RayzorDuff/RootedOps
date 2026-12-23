# Omnigent launch authorization: acceptance record (2026-12-23)

Scope: remediation of the preliminary review of commit `6eca62c` (pull request #309): a forgeable workspace marker, billing checks that browser sessions never passed through, and caller-supplied billing evidence. [Operating guide](../../operations/omnigent.md#launch-authorization-browser-and-programmatic-sessions).

## Exercised against the real pinned package

`ROOTEDOPS_ACCEPTANCE=1 python3 -m unittest tests.test_omnigent_enforcement_acceptance` starts an isolated Omnigent 0.24.0 server and host daemon on the development host (own HOME, database and port, local single-user authentication) with the gates in `enforce`, and a stand-in `claude` executable that records every launch and keystroke. 12 of 12 cases passed. Sessions were created through the HTTP API the web interface uses, not through a browser.

| Case | Observed |
| --- | --- |
| Authorized session | harness started in exactly the authorized directory with no metered credential name |
| Directory with only a worker-written `workspace.json` | refused; harness never started |
| Unauthorized model; override after authorization | refused; nothing typed into the harness |
| Allowance marked exhausted after preparation | next prompt refused; no other launch |
| Second session on the same record | refused |
| Stop, then continue, with unpublished files | relaunched; files intact |
| Move to another directory | refused until a superseding record; the old session then refused |
| Settings file selecting another login added after issue | server authorized, worker host gate refused; harness never started |
| Record revoked after launch | terminal attach and new terminal refused |
| Probes outside sessions | only the local `/model` command |

Unit coverage that runs without Omnigent is in `tests/test_rootedops_authz.py`.

## Not established

- No browser interaction, OIDC sign-in, production host or test3 run. Test3 was not modified: an operator shell was open and a `C5-CATALOG-ACCEPTANCE-IN-USE` hold marker was present, and the `ai-rooted`, `ai-dank` and `ai-edanks` accounts did not exist there.
- No cross-account run with real accounts; the issuer ran in its single-account test mode, so the root-versus-worker separation it relies on has not been exercised.
- Only the `claude-native` harness was driven end to end. Codex, Antigravity and OpenCode pass the same server boundaries but have not been run; their providers and login stores are not all inspected by the issuer.
- No provider was contacted and no inference performed.

## Operator acceptance still required

1. On a test host with real worker accounts, install per the guide in `audit`, issue one record per account as root, and confirm `audit (would refuse)` appears for an unauthorized directory and not for the authorized one.
2. Switch to `enforce`. In the browser: create a session on the authorized directory, agent and model and confirm it starts; choose the shared checkout and confirm the `RootedOps [workspace_not_provisioned]` message; change the model and confirm refusal; `quota --state exhausted` and confirm the next prompt is refused with no substitution.
3. As a worker account, confirm it cannot write to `/etc/rootedops-authz`.
4. Run the cross-account recovery acceptance, then `issue --supersedes`.
5. Each live provider canary needs its own authorization to spend inference.

## Concurrent work

- `origin/main` `d60281a` is merged. Only the changelog conflicted.
- Pull request #306 (clean test3 reinstall, recovery artifact lifecycle) is open and unmerged; a trial merge at this checkpoint is reported in the pull request discussion. It owns recovery-artifact ownership and cleanup (`recovery_artifact_cleanup.py`). The rollout's `storage` operation reports only this tool's component backups and deletes nothing; after #306 merges, cleanup of those backups should be registered with its lifecycle rather than given a second implementation.
- The scaffold of pull request #300 (`2da46d7`) was carried into this branch as `3b68a33` with identical content and is superseded by the rollout tool here. #300 was not closed or merged.

## Local inference and Dell qualification (2026-12-23)

Verified on one host with the pinned Omnigent 0.24.0 server, host daemon and runner, OpenCode 2.0.32 and a scripted fake Ollama server (`tests/test_ai_dell_campaign.py`, `ROOTEDOPS_ACCEPTANCE=1`). No model inference was performed.

- Without a record, a prepared cell does not run and the inference endpoint receives no completion request.
- With a record, the session ran a tool call, was graded from files and was recorded.
- From inside the session: the reference answers and user credential directories did not exist, the deny proxy refused a public URL (including through OpenCode's web tool), a direct connection had no route, and `DELETE /api/delete` was refused.

Not verified: an Omnigent session against the real Dell (its tunnel was down), issuance by root for another account, the Windows telemetry script, and any real model's ability on these exercises. Separately observed on the real server: Ollama 0.40.25 reported cloud disabled from the environment, and the ten installed digests matched the operator's list.

