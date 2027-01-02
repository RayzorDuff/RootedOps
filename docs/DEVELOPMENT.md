# Develop RootedOps

Start from [architecture](ARCHITECTURE.md) and [SPEC](SPEC.md), then inspect the implementation for the affected service. RootedOps owns infrastructure and shared ERP/integration code; other applications retain their schemas, UI source and release histories.

Use a topic branch, keep changes scoped and follow [CONTRIBUTING](../CONTRIBUTING.md). Preserve private operational configuration outside Git. A disposable development environment must not inherit live mail/payment/provider credentials. Generated Appsmith artifacts belong to their owning repository's pinned exporter.

## Focused validation

Existing entry points include:

```bash
make validate
python3 scripts/validate_release.py
python3 scripts/validate_coordinated_release.py
python3 scripts/check_documentation.py
git diff --check
git diff --stat
git diff --summary
```

History-preservation checks require the recorded commits/tags to be fetched; CI uses full history. Choose the actual affected test module under `tests/`; `make commerce-test` exercises the commerce suites. Native Frappe and application/browser tests require their documented isolated fixtures. Do not repeat accepted full recovery or production exercises for prose changes. CI regressions do not establish live provider or production acceptance.

Review documentation examples against CLI parsers, Compose definitions and installed-version behavior. The supplemental `integrations/commerce/validation/` harness uses an isolated pinned PGlite database; it is not a replacement for native database acceptance. Historical detailed setup/API recipes remain accessible through the engineering index, with their original source identity.

## CI suite selection

On a pull request, `scripts/ci_change_impact.py` decides which of the payroll, commerce integration, commerce foundation, ERPNext image, AgentWorks and host recovery suites run. The cheap AgentWorks unit job is selected separately, because it also runs commerce recovery and deployment tests. A path is narrowed only when a rule says one component owns it; shared infrastructure and anything no rule knows runs every suite. Pushes to `release/**`, schedules, manual runs, `release/*` branches and release version changes always run everything.

Each of these workflows starts on every pull request and ends in one gate job: `ERPNext Payroll Lifecycle Acceptance`, `AgentWorks Acceptance`, `Commerce Integration Acceptance`, `Commerce Foundation Acceptance`, `ERPNext Image Acceptance` and `Fresh Host Recovery Acceptance`. A gate passes only if the selection succeeded and each job succeeded when selected, or was skipped when not. Require the gate, never an individual job, and do not add a path filter to these workflows: a filtered workflow reports nothing and a required check would wait for ever.

To give a component its own paths, add a rule to the script and a case to `tests/test_ci_change_impact.py`. Those tests also fail when a suite reads a file whose change would not select it.

### CI tiers

| Tier | Starts | What runs |
| --- | --- | --- |
| Pull request | every pull request | the suites the change affects, in the reduced form below |
| Merge to `main` | push of one merge commit | the suites the merged change affects; nothing for a workflow whose pull request run proves the identical tree |
| Daily | 07:17 to 11:47 UTC, staggered | the six gated suites in full |
| Weekly | external mounts Saturday 12:23, reboot rehearsal Sunday 13:13 UTC | FUSE mount and systemd acceptance; KVM reboot, restore and clone rehearsal |
| Release | `release/*` pull request, `release/**` push, or **Run workflow** on the candidate | the six gated suites in full, and `make validate` for release integrity |

A pull request leaves out three things unless its change needs them:

- **Pinned payroll versions and the release image stage** run for the image build and Compose files, `.env.example`, `scripts/host_recovery.py`, the payroll image acceptance script, and changes to how the payroll application is built, installed or migrated (hooks, public assets, patches, `install.py`, `modules.txt`, dependencies). Other changes runs on the recorded production versions only; the pinned versions see it the next day.
- **Persistent image parity** runs for shared or unknown paths and the same packaging changes, not for other application code.
- **The second Appsmith publish runner** runs only when the publish harness or its workflow changes.

A newer push to a pull request cancels its older runs. Evidence from a pull request is reused on `main` only when the merge commit's tree equals the pull request head's tree, and the newest run of that workflow for that head is from this repository, less than seven days old, successful, and skipped no job. Anything else runs the suites again.

Reports and screenshots are uploaded when a job fails or for a daily, manual or release run, and kept for seven days. For release evidence, download them within that time.

**Release qualification:** before tagging, each gated workflow must have a full successful run of the exact candidate commit (a `release/*` pull request gives this, or start each with **Run workflow** on the candidate ref). Check the run's commit SHA; a daily run of another commit is not approval.

A failed daily or weekly run is a failed run on `main` in the Actions tab; GitHub notifies the account that last edited the schedule. Check it before merging more work into the same component.

Baseline measurements and the decisions behind these tiers: [CI and release audit](engineering/context/ci-performance-2027-01.md).

## Documentation maintenance

Update an existing authoritative guide rather than creating a new issue/date-named instruction file by default. Human-facing pages must work without prior conversations. Keep task procedures, configuration reference, specifications, decisions and acceptance distinct. Use descriptive topic names and link to deeper context only where useful.

When source behavior changes, update the relevant guide and contract together. Preserve exact historical content in indexed records when retiring an old procedure. Mark it non-authoritative and update active consumers atomically; consolidate old-to-new routes in the engineering archive index instead of leaving individual obsolete-document placeholders. A deeper directory is not a privacy boundary.

Keep machine contracts at deliberate documented paths: `config/deployment/manifest.json` for the reviewed source inventory, `tests/fixtures/commerce/` for commerce inputs, `docs/engineering/examples/` for recovery examples and `docs/images/` for illustrations. Do not rewrite generated metadata or move legitimate code-adjacent references for appearance. Current examples, hashes, keys and hostnames must be distinguished from historical acceptance. Keep private evidence and credentials out of source and logs.

Maintain `docs/` as the only primary documentation directory. Update authoritative guides instead of competing standalone documents. Do not create permanent CHATGPT_HANDOFF or equivalent development-session files; AI instructions belong in AGENTS.md with maintained specifications and engineering context. Keep the repository root and application directories focused on current software and legitimate code-adjacent references.

Keep temporary release preparation packets separate from published version notes. Archive completed packets with original paths, revisions and hashes. Use the consolidated historical lookup instead of obsolete-document placeholders. Preserve machine-readable contracts at deliberate documented locations, updating all actual consumers atomically; inspect cross-repository references and qualify immutable historical links with their original revisions. `LINODE_SETUP.md` is the sole retired-path exception: backup captures it as `linode-setup-md.tgz`, so preserve that identity and format.

## Release maintenance

VERSION identifies a prepared/accepted milestone. Routine commits and CI use Git SHAs; routine PRs add meaningful Unreleased entries to root `CHANGELOG.md`. Do not bump VERSION or create a release directory per development phase.

| Event | Identity |
| --- | --- |
| Development/CI | Commit SHA or build ID |
| Release candidate | Prerelease identifier if distributed |
| Accepted feature milestone | Minor version |
| Accepted correction | Patch version |
| Incompatible public contract | Major version when warranted |

[AgentWorks releases](engineering/specifications/agentworks.md#release-identity) are identified by name and commit, separately from upstream Omnigent and harness versions.

Prepare from a clean reviewed branch with `make prepare-release VERSION=x.y.z RELEASE_DATE=YYYY-MM-DD`. Complete the dated changelog entry and `releases/vX.Y.Z/RELEASE_NOTES.md`, run `make release-check` and applicable focused checks, then open a PR for owner review. These commands do not deploy or publish.

Release notes are the human-readable GitHub Release body: overview, meaningful highlights, upgrade/compatibility guidance and material limitations. Put detailed engineering closeout/evidence elsewhere. Never publish placeholder notes, preparation-stage narration or commit-by-commit history as the user announcement.

After approval, tag the exact reviewed release commit and publish its versioned notes. Preserve existing tags/assets and coordinated compatibility receipts; final merged identity can be recorded in an external immutable receipt to avoid a circular self-SHA. Source/version metadata alone does not authorize migrations or container recreation. Follow [UPGRADING](UPGRADING.md) for operational adoption and [the release-directory index](../releases/README.md) for historical records.

### Coordinated publication and receipts

Prepare a new coordination manifest outside `releases/archive/` (preferably `releases/vX.Y.Z/coordination.json`). Record reviewed component versions, accepted/candidate revisions, artifact hashes, migration scope, any required rollback metadata and intended annotated tags. Do not copy an earlier compatibility baseline as a requirement on changed artifacts. Validate the explicit candidate with `python3 scripts/validate_coordinated_release.py --manifest /path/to/new/manifest.json --workspace ..`; this mode reads current candidate files and versions. Keep the pinned runtime source separate from the documentation merge base: a version bump does not repin export provenance. Compact runtime inventories can verify unchanged bytes independently of version metadata. Record external component candidate SHAs directly; resolve RootedOps’ own candidate through its reviewed PR and final tagged commit to avoid a self-referential SHA. Commit the reviewed manifest at a deliberate repository-relative path before tagging when a compatibility receipt will refer to it.

For publication, confirm each PR is merged and its final CI passed; resolve the actual merge SHA from GitHub and verify its VERSION and reviewed scope. Create annotated component tags at those exact commits in dependency order (UI source, owning application, dependent applications, infrastructure). Existing tags/releases require inspection, never overwrite. Publish notes read from each tagged commit's versioned RELEASE_NOTES.md, rather than an arbitrary working tree. Owner approval remains required for tags and publication.

Once all reviewed tags are fetched, `scripts/write_coordinated_release_receipt.py --workspace .. --manifest <committed-packet>/manifest.json --output <new-file>` verifies annotated tags, source ancestry, versions and exact manifest bytes at the RootedOps tag. It records final commits and the manifest SHA256 without a circular self-SHA. It requires an unused output filename. Review before attaching a new asset without replacement. The writer refuses archived packets; never regenerate a published receipt.

The default `python3 scripts/validate_coordinated_release.py` validates the immutable [2026.12 archive](../releases/archive/coordinated/README.md), including its original manifest hash and 44 development release archives. Add `--workspace ..` to verify component artifacts and provenance at the recorded published commits. Current application versions/files need not match this historical baseline. CI also runs `python3 scripts/validate_coordinated_release.py --current`: for an already tagged VERSION it verifies that the published manifest remains byte-identical to the tagged record and that the tag is an ancestor of the candidate, without comparing development runtime files to that release. For an unpublished VERSION with a coordination manifest it runs strict candidate validation. Explicit `--manifest` always validates current candidate bytes. A normal feature PR must not bump VERSION merely to pass CI. These commands do not create tags, deploy, reactivate migrations or reopen completed acceptance gates.
