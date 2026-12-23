"""Worker-host check of the environment a runner is actually about to receive (Omnigent v0.24.0).

``ROOTEDOPS_HOST_ENFORCEMENT``: ``off`` (default), ``audit`` or ``enforce``. Wraps the host daemon's runner
environment builder, so the check sees the exact variables - including forwarded credentials and per-launch
configuration - at the moment of spawning. This is defence in depth against accident and drift: the daemon runs as the
worker account, which could restart it without this shim. The server gate does not depend on it.
"""

import importlib.abc
import importlib.util
import logging
import os
import sys

import rootedops_authz as authz

TARGET = "omnigent.host.connect"
LOG = logging.getLogger("rootedops.enforcement")


def mode_of(env=None):
    mode = ((os.environ if env is None else env).get("ROOTEDOPS_HOST_ENFORCEMENT") or "off").strip().lower()
    if mode not in ("off", "audit", "enforce"):
        raise ValueError(f"ROOTEDOPS_HOST_ENFORCEMENT must be off, audit or enforce, not {mode!r}")
    return mode


def verify_spawn(runner_env, *, workspace, host_id, harness, inference_config, session_env, registry, uids,
                 home=None, owner_uid=None):
    if inference_config is not None or session_env:
        raise authz.Refused("fallback_prohibited", "per-launch provider configuration or forwarded environment")
    if os.path.realpath(workspace) != workspace:
        raise authz.Refused("workspace_path_substituted")
    record = authz.select(authz.load_registry(registry, uids), host_id=host_id, workspace=workspace)
    authz.check_current(record)
    authz.check_clone(record, workspace)
    if harness and not any(r.get("harness") == harness for r in record.get("routes", [])):
        raise authz.Refused("model_not_qualified", harness)
    authz.check_environment(record, list(runner_env))
    authz.check_provider_config(record, home=home or runner_env.get("HOME") or os.path.expanduser("~"),
                                workspace=workspace, owner_uid=os.geteuid() if owner_uid is None else owner_uid)


def _apply(module, env=None):
    mode = mode_of(env)
    if mode == "off":
        return module
    settings = os.environ if env is None else env
    process = next((getattr(module, n) for n in dir(module)
                    if isinstance(getattr(module, n), type) and hasattr(getattr(module, n), "_handle_launch_impl")), None)
    build = getattr(module, "_build_runner_env", None)
    if build is None or process is None or not hasattr(process, "_launch_failed"):
        raise RuntimeError("unsupported Omnigent: the runner launch functions changed; enforcement cannot be applied")
    registry = settings.get("ROOTEDOPS_AUTHZ_REGISTRY") or authz.DEFAULT_REGISTRY
    uids = authz.trusted_uids(settings)

    def checked_build(*args, **kwargs):
        runner_env = build(*args, **kwargs)
        try:
            verify_spawn(runner_env, workspace=kwargs.get("workspace"), host_id=kwargs.get("host_id"),
                         harness=kwargs.get("harness"), inference_config=kwargs.get("inference_config"),
                         session_env=kwargs.get("session_env"), registry=registry, uids=uids)
        except authz.Refused as exc:
            LOG.warning("%s: %s", "refused" if mode == "enforce" else "audit (would refuse)", exc.message)
            if mode == "enforce":
                raise
        return runner_env

    launch = process._handle_launch_impl

    async def checked_launch(self, frame):
        try:
            return await launch(self, frame)
        except authz.Refused as exc:
            return self._launch_failed(frame, exc.message)

    module._build_runner_env = checked_build
    process._handle_launch_impl = checked_launch
    return module


class _Finder(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path, target=None):
        if name != TARGET:
            return None
        sys.meta_path.remove(self)
        spec = importlib.util.find_spec(name)
        if spec is None or spec.loader is None:
            raise RuntimeError(f"cannot locate {TARGET}; enforcement cannot be applied")
        loader, run = spec.loader, spec.loader.exec_module

        def exec_module(module):
            run(module)
            _apply(module)

        loader.exec_module = exec_module
        return spec


def install(env=None):
    mode = mode_of(env)
    if mode != "off" and not any(isinstance(f, _Finder) for f in sys.meta_path):
        if TARGET in sys.modules:
            _apply(sys.modules[TARGET], env)
        else:
            sys.meta_path.insert(0, _Finder())
    return mode
