# Publication sequence — after explicit operator approval

The PRs are prepared, not automatically approved. Review current-head CI and the runtime adoption gates in REVIEW.md first. No production command below should be run merely to update metadata.

1. Review/merge Appsmith PR24 and SignatureGate PR54 together, then MushroomProcess PR133 and the RootedOps release PR. Preserve source ancestry and final merge identities. Do not merge concurrent feature branches. Use normal GitHub owner review; do not bypass required checks.
2. Fetch reviewed default branches/tags in each local checkout. Determine each PR's actual merge SHA from GitHub; tag that exact merge commit, never an arbitrary local HEAD. Recheck final merged CI and manifest content against the candidate scope.
3. Create annotated tags in order: Appsmith v1.3.0, SignatureGate v1.3.0, MushroomProcess v1.3.0, RootedOps v1.6.0. Publish release notes from the corresponding version directory. Published historical tags/assets are immutable.

Use the following for each component only after approval/merge, replacing REPOSITORY_PATH, MERGED_SHA and VERSION with reviewed values from the table/PR merge result. The placeholders deliberately require review rather than guessing a future merge SHA:

```bash
cd REPOSITORY_PATH
git fetch origin --tags
RELEASE_COMMIT=MERGED_SHA
RELEASE_VERSION=VERSION
test "$(git show "$RELEASE_COMMIT:VERSION")" = "$RELEASE_VERSION"
git tag -a "v$RELEASE_VERSION" "$RELEASE_COMMIT" -m "Coordinated 2026.12: v$RELEASE_VERSION"
git push origin "refs/tags/v$RELEASE_VERSION"
gh release create "v$RELEASE_VERSION" --verify-tag --title "v$RELEASE_VERSION — coordinated 2026.12" --notes-file "releases/v$RELEASE_VERSION/RELEASE_NOTES.md"
```

The notes-file must come from the reviewed merge commit (use a clean checkout at that commit); do not use unreviewed local edits. Existing tag/release presence is a stop-and-inspect condition, not permission to overwrite. Release versions: Appsmith/SignatureGate/MushroomProcess 1.3.0, RootedOps 1.6.0.

After all tags are fetched, resolve final immutable identities:

```bash
cd "$HOME/RootedOps"
python3 scripts/write_coordinated_release_receipt.py --workspace .. --output /tmp/2026.12-release-receipt.json
gh release upload v1.6.0 /tmp/2026.12-release-receipt.json --repo RayzorDuff/RootedOps
```

This receipt records exact final tagged merge commits and the manifest hash without a circular self-SHA. The output file must not exist before generation; the script never creates tags or deploys. Attach the generated receipt to RootedOps release assets without replacing historical assets.

Metadata-only SG/Appsmith changes need no production action. MushroomProcess Products navigation adoption requires the targeted isolated check and normal reviewed application promotion if selected. RootedOps backup activation uses GROUPED_BACKUP_ADOPTION.md after unit/scheduler review. Do not replay accepted migrations, replace credentials, republish unchanged workflows or recreate healthy containers for version labels.
