# Proposed Omnigent change: a runner environment hook

Status: draft, not filed upstream. Needed to replace the private-function wrapper in `scripts/omnigent_github_host.py` (RootedOps #317).

## Issue text

**Title:** Let a host operator adjust a runner's environment per session workspace

A host owner can allowlist inherited variables (`OMNIGENT_RUNNER_ENV_PASSTHROUGH`) and override harness commands, but cannot set variables according to the session workspace. Short-lived, repository-scoped credentials need that: the same host runs sessions that must use a brokered identity and sessions that keep the owner's own. `harness.<id>.command` wrappers cover only some harnesses and differ for each.

**Proposal:** an optional host setting, read by `_build_runner_env` after it assembles the environment:

```yaml
host:
  runner_env_command: [/usr/local/libexec/example-runner-env]
```

The command receives `{"workspace": "...", "env_names": [...]}` on standard input and returns `{"set": {...}, "unset": [...]}`. Names it sets are added to the passthrough list so filtered harness subprocesses keep them. A non-zero exit or invalid output fails the session launch. It is not called for harness startup probes without a workspace.

## Sketch of the patch (`omnigent/host/connect.py`, against 0.24.0)

```python
def _apply_runner_env_command(env: dict[str, str], command: list[str], workspace: str) -> dict[str, str]:
    proc = subprocess.run(command, input=json.dumps({"workspace": workspace, "env_names": sorted(env)}),
                          capture_output=True, text=True, timeout=30, check=True)
    change = json.loads(proc.stdout)
    env = {k: v for k, v in env.items() if k not in set(change.get("unset", []))}
    env.update(change.get("set", {}))
    names = env.get(RUNNER_ENV_PASSTHROUGH_ENV_VAR, "").split(",") + list(change.get("set", {}))
    env[RUNNER_ENV_PASSTHROUGH_ENV_VAR] = ",".join(dict.fromkeys(n for n in names if n))
    return env
```

Call it from the launch path only, after `_build_runner_env`, when `workspace` is set.
