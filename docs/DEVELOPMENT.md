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

## Documentation maintenance

Update an existing authoritative guide rather than creating a new issue/date-named instruction file by default. Human-facing pages must work without prior conversations. Keep task procedures, configuration reference, specifications, decisions and acceptance distinct. Use descriptive topic names and link to deeper context only where useful.

When source behavior changes, update the relevant guide and contract together. Preserve exact historical content in indexed records when retiring an old procedure. Mark it non-authoritative, preserve references/consumers and add a short compatibility pointer where existing paths still matter. A deeper directory is not a privacy boundary.

Do not rewrite generated metadata or move fixtures merely because they sit under a documentation directory. Current examples, hashes, keys and hostnames must be distinguished from historical acceptance. Keep private evidence and credentials out of source and logs.

## Release maintenance

VERSION identifies a prepared/accepted milestone. Routine commits and CI use Git SHAs; routine PRs add meaningful Unreleased entries to root `CHANGELOG.md`. Do not bump VERSION or create a release directory per development phase.

| Event | Identity |
| --- | --- |
| Development/CI | Commit SHA or build ID |
| Release candidate | Prerelease identifier if distributed |
| Accepted feature milestone | Minor version |
| Accepted correction | Patch version |
| Incompatible public contract | Major version when warranted |

Prepare from a clean reviewed branch with `make prepare-release VERSION=x.y.z RELEASE_DATE=YYYY-MM-DD`. Complete the dated changelog entry and `releases/vX.Y.Z/RELEASE_NOTES.md`, run `make release-check` and applicable focused checks, then open a PR for owner review. These commands do not deploy or publish.

Release notes are the human-readable GitHub Release body: overview, meaningful highlights, upgrade/compatibility guidance and material limitations. Put detailed engineering closeout/evidence elsewhere. Never publish placeholder notes, preparation-stage narration or commit-by-commit history as the user announcement.

After approval, tag the exact reviewed release commit and publish its versioned notes. Preserve existing tags/assets and coordinated compatibility receipts; final merged identity can be recorded in an external immutable receipt to avoid a circular self-SHA. Source/version metadata alone does not authorize migrations or container recreation. Follow [UPGRADING](UPGRADING.md) for operational adoption and [the release-directory index](../releases/README.md) for historical records.
