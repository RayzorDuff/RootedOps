# Monitor GitHub pull request checks

`scripts/mac_ai/github_ci.py` provides read-only CI acceptance for one open pull request. It never publishes, reruns, approves, merges, or bypasses checks.

## Choose the required check identities

Review the required checks for this project and candidate before running the monitor. GitHub's check-run API includes the check's `app.id` and `check_suite.id`, but does not include a workflow name. The monitor joins `check_suite.id` to the Actions workflow-runs API for the same exact SHA to get the actual `workflow_id`. Discover both sets for the exact candidate:

```sh
gh api --paginate --slurp 'repos/OWNER/REPO/actions/runs?head_sha=HEAD_SHA&per_page=100' \
  --jq '[.[] | .workflow_runs[] | {check_suite_id,workflow_id,path,name,head_sha,event}]'
gh api --paginate --slurp 'repos/OWNER/REPO/commits/HEAD_SHA/check-runs?per_page=100' \
  --jq '[.[] | .check_runs[] | {id,name,app_id:.app.id,check_suite_id:.check_suite.id,head_sha,status,conclusion}]'
```

A check-run identity includes the GitHub App ID, Actions workflow ID, and check name. The monitor joins by exact `check_suite_id` and head SHA; missing or conflicting workflow provenance cannot pass. This distinguishes same-named checks from unrelated apps or workflows using fields GitHub actually returns. Commit statuses use their exact `context` instead. Do not infer required checks from whichever checks happen to appear.

## Monitor one exact pull request revision

Pass one identity JSON object for every approved required check. Example:

```sh
python3 scripts/mac_ai/github_ci.py \
  --repo OWNER/REPO \
  --pr 123 \
  --head HEAD_SHA \
  --required-check '{"kind":"check-run","app_id":15368,"workflow_id":441555778,"name":"regression (macos-26, 3.12)"}' \
  --required-check '{"kind":"commit-status","context":"security/scan"}' \
  --timeout 900 \
  --interval 10 \
  --receipt "$HOME/.rootedops/github-ci/owner-repo-pr123.json"
```

The monitor verifies the base repository, PR number and open state, checks the expected head before polling, and checks it again before acceptance. It selects the latest run by creation time and run ID, including queued reruns that do not yet have `started_at`. Missing, stale, cancelled, skipped, unknown, or ambiguous observations cannot pass. A neutral result is rejected unless that exact identity is explicitly approved with `--allow-neutral`.

Receipts are private, atomic, resumable, and bound to the repository, PR, exact revision, identity list, and neutral policy. Use a separate receipt path for each candidate. Existing symlinks, non-private directories, non-private files, and paths outside the home or private temporary directory are rejected without changing their permissions.

The process polls at most 400 times, for at most one hour, and each GitHub CLI call is bounded by the remaining deadline. Review text is treated as untrusted and stored only after sanitization. A successful monitor result records observations; publication and merging remain separate reviewed actions.
