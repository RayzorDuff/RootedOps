"""RootedOps session-workspace policy for the Omnigent v0.24.0 server (narrow, version-controlled shim).

Omnigent has no pre-launch hook, and its only workspace guard is the bound agent's ``os_env.cwd`` boundary, which does
not apply to the packaged agents a browser user can pick. All three server paths that accept a session workspace
(``POST /v1/sessions``, ``POST /v1/hosts/{id}/runners`` and scheduled-task fires) call
``omnigent.server.routes._workspace_validation.validate_workspace`` through a *lazy* import. This module wraps that one
function, after upstream's own checks, so the workspace must also be a provisioned RootedOps session workspace:

* strictly inside one of the configured roots (default ``~/omnigent-workspaces/sessions``, expanded and
  canonicalized by the *host* exactly as upstream does for ``os_env.cwd``), and
* inside a session directory holding the manager's ``workspace.json`` record.

Everything else (a shared project checkout, ``$HOME``, a bare cache, an arbitrary directory) is refused. Modes, from
``ROOTEDOPS_WORKSPACE_POLICY``: ``off`` (default: nothing is patched), ``audit`` (log a warning, allow) and
``enforce`` (refuse). A configuration or patch failure in a non-``off`` mode raises at import, so the server does not
start unprotected. Nothing in the installed package is modified; the module is mounted read-only and activated by
``PYTHONPATH`` (see ``docker/docker-compose.omnigent-workspace-policy.yml``).
"""

import importlib.abc
import importlib.util
import logging
import os
import sys

TARGET = "omnigent.server.routes._workspace_validation"
MODES = ("off", "audit", "enforce")
DEFAULT_ROOTS = ("~/omnigent-workspaces/sessions",)
MARKER = "workspace.json"
LOG = logging.getLogger("rootedops.workspace_policy")


def configuration(env=None):
    env = os.environ if env is None else env
    mode = (env.get("ROOTEDOPS_WORKSPACE_POLICY") or "off").strip().lower()
    if mode not in MODES:
        raise ValueError(f"ROOTEDOPS_WORKSPACE_POLICY must be one of {MODES}, not {mode!r}")
    raw = env.get("ROOTEDOPS_WORKSPACE_ROOTS")
    roots = tuple(r for r in (raw.split(":") if raw else DEFAULT_ROOTS) if r)
    for root in roots:
        parts = root.split("/")
        if not (root.startswith("/") or root.startswith("~/")) or ".." in parts or root.rstrip("/") in ("", "~", "/"):
            raise ValueError(f"ROOTEDOPS_WORKSPACE_ROOTS entry {root!r} must be an absolute or ~/ path below the "
                             "home directory, without '..'")
    return mode, roots


async def _session_workspace_problem(module, host_registry, host_id, canonical, roots):
    """Return ``None`` when ``canonical`` is inside a provisioned session workspace, else the reason."""
    conn = host_registry.get(host_id)
    if conn is None:
        return None  # upstream already refused an offline host
    stat = lambda path: module._ask_host_stat(host_registry=host_registry, host_conn=conn, path=path)  # noqa: E731
    for root in roots:
        info = await stat(root)
        if not info.get("exists") or info.get("type") != "directory":
            continue
        croot = info.get("canonical_path")
        if not isinstance(croot, str) or canonical == croot or not module._is_subpath_of(canonical, croot):
            continue
        session = canonical[len(croot.rstrip("/")) + 1:].split("/", 1)[0]
        record = await stat(f"{croot.rstrip('/')}/{session}/{MARKER}")
        if record.get("exists"):
            return None
        return f"'{canonical}' is under {root} but not inside a provisioned session workspace"
    return f"'{canonical}' is not under a RootedOps session-workspace root ({', '.join(roots)})"


def wrap(module, mode, roots):
    original = module.validate_workspace
    error = module.WorkspaceValidationError

    async def validate_workspace(*, host_registry, host_id, workspace, spec_cwd, host_name_for_errors=None):
        canonical = await original(host_registry=host_registry, host_id=host_id, workspace=workspace,
                                   spec_cwd=spec_cwd, host_name_for_errors=host_name_for_errors)
        problem = await _session_workspace_problem(module, host_registry, host_id, canonical, roots)
        if problem is not None:
            message = (f"workspace {problem}; provision one with ai_session_workspace.py "
                       "(RootedOps session-workspace policy)")
            if mode == "enforce":
                raise error(message)
            LOG.warning("audit: %s (host %s)", message, host_name_for_errors or host_id)
        return canonical

    validate_workspace.__wrapped__ = original
    validate_workspace.rootedops_policy = {"mode": mode, "roots": roots}
    module.validate_workspace = validate_workspace
    return module


def _apply(module, env=None):
    mode, roots = configuration(env)
    if mode == "off":
        return module
    for name in ("validate_workspace", "_ask_host_stat", "_is_subpath_of", "WorkspaceValidationError"):
        if not hasattr(module, name):
            raise RuntimeError(f"unsupported Omnigent: {TARGET} lacks {name}; the workspace policy cannot be applied")
    return wrap(module, mode, roots)


class _Finder(importlib.abc.MetaPathFinder):
    """Patch the target module when (and only when) it is first imported; nothing is imported early."""

    def find_spec(self, name, path, target=None):
        if name != TARGET:
            return None
        sys.meta_path.remove(self)
        spec = importlib.util.find_spec(name)
        if spec is None or spec.loader is None:
            raise RuntimeError(f"cannot locate {TARGET}; the workspace policy cannot be applied")
        loader, run = spec.loader, spec.loader.exec_module

        def exec_module(module):
            run(module)
            _apply(module)

        loader.exec_module = exec_module
        return spec


def install(env=None):
    """Validate the configuration now (so a bad value stops startup) and arm the import hook unless ``off``."""
    mode, _ = configuration(env)
    if mode == "off" or any(isinstance(f, _Finder) for f in sys.meta_path):
        return mode
    if TARGET in sys.modules:
        _apply(sys.modules[TARGET], env)
    else:
        sys.meta_path.insert(0, _Finder())
    return mode
