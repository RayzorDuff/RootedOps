# Release process

VERSION identifies the prepared or accepted milestone. Development commits and CI builds use Git SHAs; routine PRs add an Unreleased changelog entry. Do not bump VERSION or create a release directory per PR. This policy supersedes the phase-patch convention beginning with 1.6.0; historical versions/tags stay immutable.

| Event | Identity |
| --- | --- |
| Development commit / CI build | Git SHA or build ID |
| Routine merged PR | Unreleased changelog entry |
| Release candidate | Prerelease, for example 1.6.0-rc.1, when separately distributed |
| Accepted feature milestone | Minor version |
| Accepted corrective release | Patch version |
| Incompatible contract change | Major version when warranted |

Prepare a release on a clean dedicated branch with `make prepare-release VERSION=x.y.z RELEASE_DATE=YYYY-MM-DD`. Complete dated changelog and release notes, run `make release-check`, inspect the complete diff, open a PR, and wait for operator review/merge. These commands never deploy or publish. A dated heading on a preparation branch is the preparation date, not evidence of publication.

Release validation checks consistency at the current version; it does not compare against the parent or require a version bump on routine PRs. CI has no every-PR version-increment rule. Keep Unreleased entries in the changelog while VERSION remains unchanged between milestones. Formal preparation must reconcile meaningful scope, migrations, deterministic artifacts, compatible component versions, CI and operator acceptance. No placeholder notes or unreviewed runtime changes may be published.

For 2026.12 use `releases/2026.12/manifest.json` and REVIEW.md. The signed/annotated component tags identify final merged commits. Generate the external release receipt after merge so a commit never embeds its own SHA. No final tags or GitHub releases before approval. Do not release current HEAD without comparing it to the accepted production baseline.

Historical 1.5.x phase records live in `releases/archive/1.5.x/`; the index preserves original paths, content commits and file hashes. 1.5.45 remains available as immediate rollback metadata. Published tags/assets and Git history are immutable. Neither version updates nor archive moves require application recreation.
