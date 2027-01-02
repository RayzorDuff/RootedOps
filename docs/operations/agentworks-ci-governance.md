# Check branch rules and required checks

`scripts/agentworks_ci_governance.py` compares a repository with its reviewed contract in `config/agentworks/ci-governance.json` and reports:

- whether GitHub enforces the reviewed rules and checks on the default branch, from the expected app;
- whether each required check can be relied on: it runs on every pull request, and a failed, cancelled or missing job makes it fail.

It only reads. The operator makes every rule change. To judge the checks of one pull request at an exact commit, use the [check monitor](agentworks-ci-monitor.md).

## Run it

From a checkout of the repository, with `gh` access that can read it:

```bash
python3 scripts/agentworks_ci_governance.py RayzorDuff/RootedOps --checkout .
```

`--offline` examines only the workflows and contacts nothing. It needs PyYAML, as does `--checkout`.

| Verdict (exit) | Meaning |
| --- | --- |
| `MET` (0) | Everything was read and matches |
| `NOT_MET` (1) | A `block` finding on what the contract requires |
| `UNKNOWN` (3) | No such finding, but something could not be read |

GitHub shows bypass actors only to administrators, so a worker's run ends `UNKNOWN` with `bypass_not_visible`. An administrator confirms them under **Settings → Rules → Rulesets**, or runs the same command.

## What makes a check safe to require

- One job, with a name no other job uses.
- No `paths` filter on its workflow. A filtered workflow never reports, and the pull request waits for ever.
- `if: always()` and nothing else. GitHub accepts a skipped job as passing.
- It reads `needs.<job>.result` for every other job in the workflow, and no job uses `continue-on-error`.
- It compares each result with what the change selection asked for, so "skipped" passes only where it was justified.

The `… Acceptance` jobs in this repository follow this pattern.

## Change what is enforced

1. Put the check under `proposed` in the contract, in a reviewed pull request. The report then shows whether it is ready.
2. When it has no `block` finding, the operator adds it to the ruleset with **GitHub Actions** as its source, not "any source".
3. Move it to `required` in the contract. Until then the report shows `proposed_check_enforced`.

To undo, the operator removes the check from the ruleset and the contract entry moves back.

A repository whose plan has no rulesets gets `"enforcement": "operator-review"`. The report then says GitHub enforces nothing, and a person checks CI on the exact head before merging. Do not put private repository names in the contract, which is public: keep a private copy and pass it with `--contract`.
