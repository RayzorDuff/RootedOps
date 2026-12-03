# Contributing to RootedOps

RootedOps contains Docker services, deployment/bootstrap and restore procedures, ERPNext and payroll functionality, and website integrations. Use extra care with changes to operational services, configuration templates, and recovery scripts.

## Change size, risk, and review policy

Decide whether a change needs a pull request (PR) by **risk and scope**, not by a fixed line-count threshold.

- **Trivial:** spelling, comments, README/CONTRIBUTING clarifications, formatting — a direct commit to `main` is allowed after checking the diff.
- **Small, localized:** a focused syntax correction or narrow bug fix, even across a few scripts — a direct commit to `main` is allowed after relevant validation.
- **Substantial:** features, multiple subsystems, or changes whose side effects are hard to review — use a topic branch and PR, then notify the repository owner and leave the final merge to them.
- **High risk, regardless of lines changed:** significant file deletion/renaming, Docker/infrastructure, deployment, bootstrap/restore or backup workflows, database schema/data migration, authentication/permissions, payroll/financial processing, or production security — use a topic branch and PR. Do not push such changes straight to `main`.

For any substantial/high-risk PR:

1. Branch from current `main`, keep unrelated changes out, and document the scope and risk.
2. Inspect `git diff --stat`, `git diff --check`, and the complete changed/deleted/renamed file list. Specifically verify that all deletions are intended. For broad cleanup, compare against the pre-change tree before committing.
3. Run applicable lint, tests, validation, and build checks; record what passed and what could not be run.
4. Open the PR, make it ready for review (not a draft), include issue references and a concise validation/rollback summary, and notify the owner with its link.
5. **Do not self-merge:** the repository owner reviews and performs the final merge. Respond to PR review comments and revalidate as needed.

## Branch protection and review limitations

The `main` ruleset is intended to block branch deletion and force pushes, with active enforcement and no bypass. The baseline ruleset does **not** itself mandate PRs for substantial changes, CI checks, or conversation resolution. Those requirements above are contributor workflow conventions; do not represent them as GitHub-enforced. If CI status checks are subsequently required, configure actual reliable checks for this repository and verify the effect on direct commits. Do not rewrite protected branch history to repair a mistake.

## RootedOps validation focus

For infrastructure or service changes, enumerate affected Compose services and environment variables, check for accidentally removed files, and describe both clean-install and restore-path implications. Never commit secrets or operational credentials. For payroll/NACHA changes, keep real bank and employee account information out of public commits and test artifacts.

## Release identity

Routine PRs use Git SHAs and `CHANGELOG.md` Unreleased entries. Do not bump VERSION or add a release directory per PR. Follow [the release policy](docs/DEVELOPMENT.md#release-maintenance) for reviewed milestones; concurrent OrgWorks and other feature branches adopt it after normal integration.

## Documentation maintenance

Start from `docs/README.md`. Update the existing authoritative task guide or reference when behavior changes instead of creating a new issue-specific document by default. Use descriptive topic names and write for someone without the previous conversations. Keep instructions, specifications, decisions and scoped acceptance separate.

Preserve detailed rationale/history in indexed engineering records, clearly marked non-authoritative. Inspect full contents and code/CI/backup consumers before relocating a document; use the consolidated historical lookup instead of individual compatibility references. Examples, fixtures and machine contracts stay beside consumers unless a move is justified. Do not copy private configuration or evidence into a public directory.

Run `python3 scripts/check_documentation.py`, release/changelog checks and appropriate focused checks. Review command examples against existing implementation without executing production/restore operations merely for prose changes. Automated correctness is necessary but does not establish readability: perform a fresh-reader walkthrough.

Future formal release notes should be concise human announcements used as the GitHub Release body. Keep engineering closeout elsewhere. Historical release tags, assets, source records and archive hashes remain immutable. Owner review is required before merge or published-release edits.

Maintain `docs/` as the only primary documentation directory. Update authoritative guides instead of competing standalone documents. Do not create permanent CHATGPT_HANDOFF or equivalent development-session files; AI instructions belong in AGENTS.md with maintained specifications and engineering context. Keep the repository root and application directories focused on current software and legitimate code-adjacent references.

Keep temporary release preparation packets separate from published version notes. Archive completed packets with original paths, revisions and hashes. Use the consolidated historical lookup instead of obsolete-document placeholders. Preserve machine-readable contracts at deliberate documented locations, updating all actual consumers atomically; inspect cross-repository references and qualify immutable historical links with their original revisions. `LINODE_SETUP.md` is the sole retired-path exception: backup captures it as `linode-setup-md.tgz`, so preserve that identity and format.
