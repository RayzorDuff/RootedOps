# Omnigent manual task recovery

Scope: recovering an interrupted native task that was launched by hand in Omnigent and is not registered in the orchestration store, into an independent workspace under a different worker account. Procedure: [Recovering a manually launched task](../../operations/omnigent.md#recovering-a-manually-launched-task). Utility: `scripts/ai_manual_task_recovery.py`.

This record keeps three kinds of evidence apart:

1. the observed recovery, which the operator performed by hand before the utility existed;
2. checks on that recovery that were made independently from the destination account;
3. synthetic regression coverage of the utility.

The utility itself has not yet been used for a real cross-account recovery.

## Observed recovery, 2026-12-19

| Item | Value | Basis |
| --- | --- | --- |
| Interrupted task | #216 web integration remediation: Antigravity, launched manually in Omnigent, stopped on Google AI Pro allowance exhaustion | operator report |
| Source account | `ai-dank`, a checkout in that account's home on the integration branch | operator report |
| Source quiescence | worker idle; original workspace and conversation preserved | operator report |
| Unpublished work | merge commit `d8a5f9bbbb5ad260b6a9fba57c6e74059825f8c5` (parents `4174f03`, then-current `main` `efebd9e`) and one reviewed untracked file, `tests/fixtures/omnigent_seeding_probe.py` | operator report; commit contents verified |
| Recovery branch | `recovery/216-agy-20261219T195137Z` at `85de450dc76102aa14101295d665431f5fe7c102`, which adds only the probe; author `RootedOps Recovery <ai-dank@localhost>` | `git ls-remote origin` and `git show`, from the destination |
| Integration branch | still `4174f032bb231b06b251cc40a1edb0181c80bce2`; the recovery did not move it | `git ls-remote origin` |
| Session artifacts | review report and PR description copied to a restricted directory in the source account; **not transferred** to the destination | operator report |
| Destination | `ai-rooted`, independent clone, branch `continuation/216-agy-recovery` at `85de450`, clean, origin `github.com/RayzorDuff/RootedOps`, repository-local Git identity | inspected in the destination |

Independent checks of the recovered content, from the destination:

- Outside `CHANGELOG.md`, the tree of `d8a5f9b` is identical to a fresh `git merge-tree` of its parents. The `CHANGELOG.md` resolution keeps every entry from both sides.
- The recovered probe ran unchanged against the installed Omnigent 0.24.0. That Omnigent's seeding source is identical to upstream `0814a5599d516862ab6e1bfd5e5c09a31f76c559`. The probe confirmed that a withdrawn seeded agent stays offered unless `OMNIGENT_SEEDED_AGENTS` is set. The probe is now a regression test.
- Run as `ai-rooted` against the source workspace path, `ai_manual_task_recovery.py inspect` stopped with `source_not_accessible` and read nothing. This is the same account isolation the operator met.

Problems met during the manual recovery, and how the utility handles each:

| Observed | Utility behaviour | Regression test |
| --- | --- | --- |
| No Git author identity in the source | snapshot commits use an explicit recovery identity | `IdentityTests.test_checkpoint_needs_no_configured_git_identity` |
| No identity in the destination | refused before cloning unless an identity is inherited or an authorized repository-local identity is given | `IdentityTests` |
| Literal placeholders in workspace and branch arguments | rejected before anything is written | `PlaceholderAndArgumentTests.test_literal_placeholders_are_rejected_before_mutation` |
| Commands continued after a failed `cd` | relative paths refused; no stage depends on the current directory | `PlaceholderAndArgumentTests.test_cli_does_not_depend_on_the_working_directory` |
| Operator shell could not traverse the private source home | `source_not_accessible` with source-account instructions; no permission change | `SourceIsolationTests` |
| Clone succeeded, fetch failed, partial destination left | rerunning `provision` resumes a matching clean clone; nothing is deleted | `DestinationResumeTests` |

## Synthetic regression coverage

`tests/test_ai_manual_task_recovery.py` uses disposable Git repositories and a local bare origin. Accounts are passed as arguments, so the tests cover account-binding rules but not operating-system isolation between UIDs. The tests cover:

- cross-account end-to-end recovery, with the source worktree, index and branches unchanged;
- authorization scope, including unauthorized destination accounts and identities;
- dirty and untracked work, and the review of every untracked file;
- sensitive untracked and tracked files;
- artifact sanitization and refusal of credential, key, session-database, link and secret-bearing files;
- missing and mismatched artifacts at both ends;
- a diverged recovery branch, a moved or deleted recovery branch, and a diverged task branch;
- duplicate and changed recoveries, receipt tampering, and a second destination for one receipt;
- unfinished merges and stashes;
- quiescence: process use, unknown session state, recent writes, changing inventories and operator attestation;
- destination resume, mismatch, dirtiness, foreign content, unexpected revision and continued work;
- staged CLI dry runs.

`tests/test_ai_task_recovery.py` continues to cover the reused inventory, quiescence, authorization and publication functions.

## Not covered

- A run of the utility across two real UIDs on one host.
- Transfer of the session artifacts for this recovery.
- Adoption of a manual recovery receipt into the orchestration store.
- External effects of the interrupted session. None were reported, and none are recorded as resolved.
