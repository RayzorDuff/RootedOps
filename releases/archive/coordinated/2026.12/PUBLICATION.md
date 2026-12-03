# Publication sequence — after explicit operator approval

The PRs are prepared, not automatically approved. Review current-head CI and the runtime adoption gates in REVIEW.md first. No production command below should be run merely to update metadata.

1. Review/merge Appsmith PR24 and SignatureGate PR54 together, then MushroomProcess PR133 and the RootedOps release PR. Preserve source ancestry and final merge identities. Do not merge concurrent feature branches. Use normal GitHub owner review; do not bypass required checks.
2. Fetch reviewed default branches/tags in each local checkout. Determine each PR's actual merge SHA from GitHub; tag that exact merge commit, never an arbitrary local HEAD. Recheck final merged CI and manifest content against the candidate scope.
3. Create annotated tags in order: Appsmith v1.3.0, SignatureGate v1.3.0, MushroomProcess v1.3.0, RootedOps v1.6.0. Publish release notes from the corresponding version directory. Published historical tags/assets are immutable.

After approval/merge, run from the parent directory containing the four repository checkouts. This resolves exact merge commits from the named PRs, refuses unmerged PRs/existing tags and reads notes from the tagged commit. Recheck final merged CI and review scope before executing:

```bash
set -euo pipefail
while read -r component version pr; do
  repo="RayzorDuff/$component"
  commit=$(gh pr view "$pr" --repo "$repo" --json state,mergeCommit --jq 'if .state == "MERGED" then .mergeCommit.oid else error("PR is not merged") end')
  git -C "$component" fetch origin --tags
  test "$(git -C "$component" show "$commit:VERSION")" = "$version"
  if git -C "$component" rev-parse --verify "refs/tags/v$version" >/dev/null 2>&1; then
    echo "Existing tag; inspect before retry: $repo v$version" >&2
    exit 1
  fi
  git -C "$component" tag -a "v$version" "$commit" -m "Coordinated 2026.12: v$version"
  git -C "$component" push origin "refs/tags/v$version"
  notes=$(mktemp)
  git -C "$component" show "$commit:releases/v$version/RELEASE_NOTES.md" > "$notes"
  gh release create "v$version" --repo "$repo" --verify-tag --title "v$version — coordinated 2026.12" --notes-file "$notes"
  rm "$notes"
done <<'COMPONENTS'
SignatureGate-Appsmith 1.3.0 24
SignatureGate 1.3.0 54
MushroomProcess 1.3.0 133
RootedOps 1.6.0 182
COMPONENTS
```

Existing tags/releases are a stop-and-inspect condition; never overwrite. The loop is intentionally not an unattended retry mechanism.

After all tags are fetched, resolve final immutable identities:

```bash
cd "$HOME/RootedOps"
python3 scripts/write_coordinated_release_receipt.py --workspace .. --output /tmp/2026.12-release-receipt.json
gh release upload v1.6.0 /tmp/2026.12-release-receipt.json --repo RayzorDuff/RootedOps
```

This receipt records exact final tagged merge commits and the manifest hash without a circular self-SHA. The output file must not exist before generation; the script never creates tags or deploys. Attach the generated receipt to RootedOps release assets without replacing historical assets.

Metadata-only SG/Appsmith changes need no production action. MushroomProcess Products navigation adoption requires the targeted isolated check and normal reviewed application promotion if selected. RootedOps backup activation uses GROUPED_BACKUP_ADOPTION.md after unit/scheduler review. Do not replay accepted migrations, replace credentials, republish unchanged workflows or recreate healthy containers for version labels.
