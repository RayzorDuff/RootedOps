"""Runner-side confinement of an OpenCode session to its authorized provider (Omnigent v0.24.0).

Omnigent synthesizes a per-session ``opencode.json`` and copies the account's providers into it, but no provider
policy, so OpenCode's hosted providers (including ones that need no key) stay selectable. When the host gate set
``ROOTEDOPS_SESSION_LOCKDOWN``, the file is rewritten before it reaches disk: one provider, one model, every other
provider denied, and for a local model the endpoint comes from the authorization rather than any account file. OpenCode's web
tools are not switched off here (permission deny rules did not stop them in testing); the qualification stack blocks
them with its network sandbox.
"""

import importlib.abc
import importlib.util
import json
import os
import sys

TARGET = "omnigent.harnesses.opencode_native.provider"
LOCKDOWN_ENV = "ROOTEDOPS_SESSION_LOCKDOWN"
OUTPUT_LIMIT = 4096


def lockdown_config(config, lock, bridge_dir):
    provider, model = lock["provider"], lock["model"]
    local = bool(lock.get("base_url"))
    # A local session gets no Omnigent tool relay: a model under qualification holds no orchestration authority, and
    # dozens of tool schemas would not fit its context.
    keys = ("$schema", "permissions", "instructions") if local else ("$schema", "permissions", "mcp", "instructions")
    out = {k: config[k] for k in keys if k in config}
    plugins = [p for p in config.get("plugins") or []
               if isinstance(p, str) and os.path.realpath(p).startswith(os.path.realpath(bridge_dir) + os.sep)]
    if plugins:
        out["plugins"] = plugins
    if lock.get("base_url"):
        name = model.split("/", 1)[1]
        entry = {"name": name}
        if lock.get("context"):     # so the harness compacts before the server silently drops the start of a prompt
            entry["limit"] = {"context": int(lock["context"]), "output": OUTPUT_LIMIT}
        out["providers"] = {provider: {"name": "Local inference", "package": "@opencode/ai/providers/openai-compatible",
                                       "settings": {"baseURL": lock["base_url"] + "/v1", "apiKey": "local-only"},
                                       "models": {name: entry}}}
    else:
        out["providers"] = {k: v for k, v in (config.get("providers") or {}).items() if k == provider}
    out["model"] = model
    out["policies"] = [{"action": "provider.use", "resource": "*", "effect": "deny"},
                       {"action": "provider.use", "resource": provider, "effect": "allow"}]
    return out


def lock_from(env=None):
    """The current session's lockdown, or None. Read at write time: runners are forked from a pre-warmed process, so
    nothing decided at interpreter start-up reflects the session."""
    raw = (os.environ if env is None else env).get(LOCKDOWN_ENV)
    if not raw:
        return None
    lock = json.loads(raw)
    if not lock.get("provider") or not str(lock.get("model", "")).startswith(lock["provider"] + "/"):
        raise ValueError(f"{LOCKDOWN_ENV} is incomplete")
    return lock


def _apply(module):
    write = getattr(module, "write_opencode_provider_config", None)
    if write is None:
        raise RuntimeError("unsupported Omnigent: the OpenCode config writer changed; confinement cannot be applied")

    def locked_write(xdg_config_home, config, *args, **kwargs):
        lock = lock_from()
        if lock:
            config = lockdown_config(config, lock, os.path.dirname(str(xdg_config_home)))
        return write(xdg_config_home, config, *args, **kwargs)

    module.write_opencode_provider_config = locked_write
    return module


class _Finder(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path, target=None):
        if name != TARGET:
            return None
        sys.meta_path.remove(self)
        spec = importlib.util.find_spec(name)
        if spec is None or spec.loader is None:
            raise RuntimeError(f"cannot locate {TARGET}; confinement cannot be applied")
        loader, run = spec.loader, spec.loader.exec_module

        def exec_module(module):
            run(module)
            _apply(module)

        loader.exec_module = exec_module
        return spec


def install():
    if TARGET in sys.modules:
        _apply(sys.modules[TARGET])
    elif not any(isinstance(f, _Finder) for f in sys.meta_path):
        sys.meta_path.insert(0, _Finder())
