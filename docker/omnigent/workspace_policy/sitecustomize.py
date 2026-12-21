"""Interpreter start-up hook: arm the RootedOps session-workspace policy (see rootedops_workspace_policy).

An error in sitecustomize is normally printed and ignored, which would leave a mis-configured server unprotected, so
any failure here ends the process instead.
"""
import sys

try:
    import rootedops_workspace_policy

    rootedops_workspace_policy.install()
except Exception as exc:  # noqa: BLE001 - fail closed on any configuration or patch problem
    sys.stderr.write(f"rootedops workspace policy: {type(exc).__name__}: {exc}\n")
    raise SystemExit(78)
