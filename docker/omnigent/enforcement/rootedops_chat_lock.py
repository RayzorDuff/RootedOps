"""Keep chat agents on their own harness (Omnigent 0.24.0 shim; the installed package is not modified).

Omnigent lets a new session override an agent's harness. A ``chat-`` agent moved onto a native harness would
gain that program's own shell and file tools, which its spec and policy do not govern. With
``ROOTEDOPS_CHAT_LOCK=1`` the server refuses any harness override for those agents. If the function being
wrapped cannot be found, start-up fails rather than running unlocked.
"""

import importlib.abc
import importlib.util
import os
import sys

TARGET = "omnigent.server.routes._sessions.helpers"
FUNCTIONS = ("_validated_harness_override", "_validated_harness_override_executor_type")
PREFIX = "chat-"


def _apply(module):
    from omnigent.errors import ErrorCode, OmnigentError

    def refuse(agent):
        if str(getattr(agent, "name", "")).startswith(PREFIX):
            raise OmnigentError(f"RootedOps [chat_harness_locked]: agent {agent.name!r} is conversation only; "
                                "its harness cannot be overridden", code=ErrorCode.INVALID_INPUT)

    override, executor_type = (getattr(module, name, None) for name in FUNCTIONS)
    if override is None or executor_type is None:
        raise RuntimeError(f"{TARGET} has changed; the chat harness lock cannot be applied")

    def locked_override(value, agent):
        if value is not None:
            refuse(agent)
        return override(value, agent)

    def locked_executor_type(agent):  # only reached for harness_override "auto"
        refuse(agent)
        return executor_type(agent)

    setattr(module, FUNCTIONS[0], locked_override)
    setattr(module, FUNCTIONS[1], locked_executor_type)


class _Finder(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path, target=None):
        if name != TARGET:
            return None
        sys.meta_path.remove(self)
        spec = importlib.util.find_spec(name)
        if spec is None or spec.loader is None:
            raise RuntimeError(f"cannot locate {TARGET}; the chat harness lock cannot be applied")
        loader, run = spec.loader, spec.loader.exec_module

        def exec_module(module):
            run(module)
            _apply(module)

        loader.exec_module = exec_module
        return spec


def install(env=None):
    if (os.environ if env is None else env).get("ROOTEDOPS_CHAT_LOCK") != "1":
        return False
    if TARGET in sys.modules:
        raise RuntimeError("the chat harness lock must be installed before the server routes are imported")
    sys.meta_path.insert(0, _Finder())
    return True
