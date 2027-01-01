# AgentWorks development disposition register

Tracks every known piece of AgentWorks development for [#344](https://github.com/RayzorDuff/RootedOps/issues/344), so that nothing is lost when a branch or workspace is retired. Surveyed 2026-12-27 against `origin/main` `14df3a6`; reconciled 2026-12-28 with `16a41e8` (including #350, whose `grant` command is merged with #345's additive authorization) and with the operator's Linode and Mac inventories. **Nothing here authorizes closing an issue or PR, or deleting a branch or workspace.**

Status: **integrated** (in `main`), **recovered** (preserved and published by #344), **superseded** (proof given), **deferred** (preserved ref named), **blocked** (evidence not reachable).

## Coverage and limits

Surveyed: all remote branches and open PRs, and the `ai-rooted` account (worktrees, standalone clones, dirty files, stashes, local-only branches, 2026-12-25 checkpoints and recovery bundles).

The operator inventoried all four Linode accounts and the Mac on 2026-12-28. Counts: `ai-rooted` 43 workspaces (2.0 GiB), `ai-dank` 20 (424.7 MiB), `ai-edanks` 6 (106.9 MiB), operator account 27 (1.6 GiB); no account reports reclaimable bytes. Content in other accounts and on the Mac has not been examined by the integration worker, so these rows are **blocked** until their evidence report is supplied:

| Location | Reported | Status |
| --- | --- | --- |
| `ai-dank` `GitHub/RootedOps-omnigent-migration` | 17 modified files, unpublished commits | **Blocked.** Probably the newer state of #211; do not review #211 as final until compared |
| `ai-dank` `GitHub/mac-ai-integration-a812605a28ed` | 17 modified files, no remote | **Blocked** |
| `ai-dank` `RootedOps-216` | 2 modified, 1 untracked | **Blocked** |
| `ai-edanks` `GitHub/mac-ai-192-20261205T213136Z` | standalone, no remote | **Blocked** |
| Remaining `ai-dank`, `ai-edanks` and operator workspaces | counts only | **Blocked** |
| Mac: `RootedOps-mac-ai-192`, `-groq`, `-review.elLaLu`, `-unified`, `-202`, `-203`, `-202-final`, `-191`, `-202-dell`, `-200` | clean working trees; local archive refs dated 2026-12-16 | **Blocked:** clean is not the same as published. Verify every ref of the base repository |
| Mac: `AI-Assignments/mac-ai-gemini`, `~/.local/bin/mac-ai-handoff`, `~/.local/share/rootedops-mac-ai` | still installed | **Retained** until preserved; see [retirement](../../operations/agentworks-workspace-retirement.md) |

To supply evidence, run the [retirement tool's](../../operations/agentworks-workspace-retirement.md) `evidence` command as each account and on the Mac.

## Closed on 2026-12-28

With operator approval: issues #190, #191, #192 and #196 as not planned, and PRs #200, #202 and #300 unmerged. No branch was deleted: `develop/mac-ai-191-hardening` (`c1fab04`), `develop/mac-ai-192-context-failures` (`a8e44d6`) and `feature/omnigent-repeatable-rollout` (`2da46d7`, already applied to `main`) remain on origin. Closing does not mean implemented.

| Unfinished requirement | Now carried by |
| --- | --- |
| Negative credential-isolation test (#190); AppArmor `bwrap` provisioning (#191, #200) | #332, #210 |
| OpenCode free-tier and private-server qualification (#190) | #299 |
| Gateway decision, context accounting, local model qualification (#192, #202) | #332, #286 |
| Windows inference host: reboot, forwarding limits, pause in use (#196) | #286, #216, #332 |
| Rollout apply, restore and rollback acceptance (#300) | #299 |

Browser automation for workers is carried by #362.

## Backlog after AgentWorks 0.1.0 merges

Proposals only; closing still needs operator approval. Merging is not acceptance.

| Item | Proposal | What remains, and where |
| --- | --- | --- |
| #193, PR #199 | Close after merge: the read-only monitor and its tests are `scripts/ai_ci_monitor.py` | Using it from a work session belongs to #216 |
| PR #282 | Close after merge: sign-in and fresh-host guidance is integrated | OpenRouter free pilot to #299; the branch keeps the Mac Keychain notes |
| #339 | Close after merge: additive and withdraw operations, preview, audit, and tests including concurrent updates | None |
| #299 | Keep open | Free worker activation, OpenCode free-tier qualification, telemetry |
| #332 | Keep open | Retirement evidence from the other accounts and the Mac, succession items, request pacing (#194), `bwrap` provisioning, credential-isolation test |
| #344 | Keep open until production deployment is accepted | Then close with the successors below |

Unfinished #344 work and its owner:

| Requirement | Owner |
| --- | --- |
| Browser automation and browser-lifecycle acceptance | #362 |
| Container workers: harness and sign-in qualification, `bwrap` | #335 |
| Real-host qualification of the deployment command, reboot, login renewal | #337, #338 |
| Web UI reassignment; acceptance, checkpoints and cleanup for every repository of a task | #212 |
| Harness child-session limits; unattended dispatch; recommendation and allowance collection | #216, #281 |
| ChatGPT import | #208, PR #211 |
| Applying Dell results to routing | #286 |

## Recovered on 2026-12-28

| Source | What it holds | Now preserved at |
| --- | --- | --- |
| Mac `RootedOps-mac-ai-recovery`, base `f0ee1bd`, 3 modified and 1 untracked file ([#194](https://github.com/RayzorDuff/RootedOps/issues/194)) | Gemini provider wiring for the Mac-AI hosted adapter | Branch `preserve/mac-ai-194-gemini` at `6e4e1d7`, exactly as supplied |
| `ai-rooted` clones with content not in any remote ref | `MushroomProcess`, `RootedOps-216`, `mac-ai-192-rooted`, `omnigent-acceptance`, `RootedOps-project`, `qualification` | Private verified copies in `~/omnigent-recovery/agentworks-344-inventory-20261228/`; four secret-like files were not copied. `BookWorks*` directories were left to their owner |

### Gemini reconciliation (#194)

- **Not mergeable:** it marks the provider implemented without registering its adapter, so 23 of the existing Mac-AI tests error (they pass on the base). Thought-signature handling and project attestation are empty placeholders.
- **No request pacing:** #194 asked for `rate_limits.py` with shared rolling windows; neither the patch nor AgentWorks has it. AgentWorks has shared quota-pool reservations and a 300-second cooldown after a rate limit.
- **Not ported:** the current Gemini worker is the Omnigent `opencode` route (`gemini-3.8-flash`); porting the Mac-AI adapter (`gemini-3.1-flash-lite`) would revive the predecessor dispatcher.
- **Outstanding:** request pacing needs a component in the request path (a gateway, #202) and stays **deferred**.

## Recovered on 2026-12-27

| Source | What it holds | Now preserved at |
| --- | --- | --- |
| `ai-rooted` `GitHub/mac-ai-192-rooted-20261205T214336Z`, uncommitted | Per-assignment request and token budgets, serialized admission and prompt-bound context accounting for the Mac-AI inference gateway; 3 files; its 19 tests pass | Branch `preserve/mac-ai-192-gateway-budgets` at `447bca6`, based on `develop/mac-ai-contract`. Adoption is not reviewed |
| `ai-rooted` local-only branches and the standalone `mac-ai-192` and `RootedOps-216` clones | See below | Private verified bundles and the patch, with `SHA256SUMS`, in `~/omnigent-recovery/agentworks-344-preservation-20261227/` on `ai-rooted` |

## Remote branches and pull requests

| Source (head) | Unique content | Status and evidence |
| --- | --- | --- |
| [#300](https://github.com/RayzorDuff/RootedOps/pull/300) `feature/omnigent-repeatable-rollout` (`2da46d7`) | Rollout scaffold | **Superseded; PR closed 2026-12-28:** `git cherry` reports its only commit as already applied to `main` (through #309). Branch retained |
| [#282](https://github.com/RayzorDuff/RootedOps/pull/282) `docs/omnigent-worker-authentication-recovery` (`29ceb21`) | Worker native sign-in, SSH host trust, OpenRouter pilot, fresh-host credential boundaries | **Partly integrated (2026-12-28):** the sign-in and fresh-host guidance is in `docs/operations/omnigent.md`. Deploy keys and SSH host trust are superseded by the GitHub App broker; the OpenRouter pilot is left on the branch. Closed unmerged with approval on 2026-12-29; branch kept |
| [#211](https://github.com/RayzorDuff/RootedOps/pull/211) `feature/omnigent-chatgpt-import` (`388c458`) | ChatGPT migration, continuation and shared context retrieval ([#208](https://github.com/RayzorDuff/RootedOps/issues/208)); 49 files, about 12,800 lines, with tests | **Deferred:** not in `main`, conflicts with it, and has had one independent review (2026-12-28), which found it **not mergeable as is**: a recursion crash on long conversations, attachments matched across conversations, partial imports skipped on retry, unscanned `.env` and binary uploads, and a local console that hands its token to any local account. Port `retrieval.py`, `archive.py` and the parser after those fixes. Branch is complete on the remote; the older local head `67725fc` is its ancestor |
| [#199](https://github.com/RayzorDuff/RootedOps/pull/199) `develop/mac-ai-193-hardening` (`c5b8af7`) | Exact-SHA GitHub CI acceptance (`scripts/mac_ai/github_ci.py`) | **Integrated by #344:** the monitor, its 16 tests and guide are now `scripts/ai_ci_monitor.py`, renamed with behaviour unchanged. The PR's changelog and index lines are not carried |
| [#200](https://github.com/RayzorDuff/RootedOps/pull/200) `develop/mac-ai-191-hardening` (`c1fab04`) | AppArmor `bwrap` provisioning; remote sandbox qualification | **Deferred; PR closed 2026-12-28:** an AppArmor change to host bootstrap needs privileged qualification on an isolated host (#332, #210). Branch retained |
| [#202](https://github.com/RayzorDuff/RootedOps/pull/202) `develop/mac-ai-192-context-failures` (`a8e44d6`) | Local inference tool and context failures; inference gateway | **Deferred; PR closed 2026-12-28:** requirements carried to #286 and #332; see also the recovered gateway work above. Branch retained |
| `develop/mac-ai-contract` (`fb05de6`), `-188-objectives` (`1277281`), `-191-antigravity` (`811c9d8`); PRs #189, #201, #203 closed | Predecessor dispatcher | **Superseded** by AgentWorks as recorded in the [specification](../specifications/agentworks.md#succession-from-mac-ai); branches retained |
| `codex/omnigent-evaluation` (`c8dc44c`) | Disposable evaluation stack in `deploy/omnigent-eval/`, account-local runner paths, restore with credential rotation | **Deferred:** the deployment is superseded by the `omnigent` Compose profile. Its restore and isolation steps are unreviewed input for the isolated worker design (#335) |
| `feature/omnigent-publication-handoff` (`3dae0c9`) | Offline verifier for a completed-work delivery | **Integrated by #344:** cherry-picked with provenance, repository hooks disabled, tests and guide added |
| `feature/omnigent-github-access` (`c4606fc`) | Early deploy-key tool | **Superseded:** `scripts/omnigent_github_access.py` in `main` (`634712f`) replaces it |
| `review/ollama-tooling` (`1c5bb56`), `ollama-tooling-dev` (`d3a45de`) | Ollama doctor and handoff scripts from before `mac-ai` | **Deferred:** branches retained; Dell tooling in `main` covers the current route |
| `recovery/195-antigravity-checkpoint` (`caf9b30`), `recovery/216-agy-20261219T195137Z` (`85de450`), `feature/195-free-inference-providers-integration` (`257ae6d`) | Interrupted and follow-up work | **Integrated:** none has a commit absent from `main` |

## Local material on `ai-rooted`

| Source | Status and evidence |
| --- | --- |
| Worktree `issue-195-free-inference-providers`, 13 uncommitted files | **Integrated as a record:** every file is byte-identical to published `caf9b30` |
| `recovery/checkpoint-20261225T152305Z-fda03c0c31c4` (`ebffd69`) | **Integrated:** all six files reached `main` |
| `feature/omnigent-session-workspaces` (`a93ba58`) | **Integrated:** all files reached `main` except its changelog line |
| `GitHub/RootedOps-216` (`d270d7d`, no remote) | **Integrated:** every changed blob appears in published `82c8f83` |
| Clones `issue-216-recovery`, `acceptance-292-987afa6` | **Integrated:** every branch head is in the RootedOps object database |
| `GitHub/omnigent-acceptance` (one `fixture.txt`, no commits) | Synthetic fixture; no development content |
| Dell qualification campaign cells under `~/dell-qualification/` | **Deferred:** evidence for #286, left in place |
| `recovery/178-144-test3-reproduction` (`b0888ca`) | OrgWorks and MailFlow, outside AgentWorks; published and left alone |
| Commerce branches (`backup/c5-pre-squash-ebe3020`, `131`, `26`, `264`, `235`) | Outside AgentWorks; merged by their PRs or published; also in the private bundle |

A reconciliation register from 2026-12-24 is kept private on operator instruction and is not reproduced here.
