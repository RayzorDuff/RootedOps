"""What a conversation-only session may be and do (Omnigent 0.24.0; the installed package is not modified).

Omnigent lets a new session override an agent's harness. A ``chat-`` agent moved onto a native harness would
gain that program's own shell and file tools, which its spec and policy do not govern. With
``ROOTEDOPS_CHAT_LOCK=1`` the server refuses any harness override for those agents. If the function being
wrapped cannot be found, start-up fails rather than running unlocked.

With ``ROOTEDOPS_CHAT_MANIFEST`` the server gate also admits these sessions without a worker authorization, in
every enforcement mode under the same rules: the exact rendered bundle, harness, models and working folder, and
only the runner requests a conversation needs. Every agent named ``chat-`` is held to these rules, so a withdrawn or
modified one is refused rather than treated as a worker.
"""

import hashlib
import importlib.abc
import importlib.util
import json
import os
from pathlib import Path
import sys

import rootedops_authz as authz

TARGET = "omnigent.server.routes._sessions.helpers"
FUNCTIONS = ("_validated_harness_override", "_validated_harness_override_executor_type")
PREFIX = "chat-"
MANIFEST_KIND = "rootedops.chat_manifest"
BUNDLE_FILES = {"config.yaml", ".omnigent-bundle-location"}  # the second is Omnigent's own cache marker
CONTROL_EVENTS = ("interrupt", "stop_session")
EVENTS = ("message", "approval", "compact", "model_change", "effort_change", *CONTROL_EVENTS)
# Runner requests a conversation needs beyond reads and cleanup. Shell, terminals, files and pull requests are absent.
POSTS = ("/background-title", "/agent-cache/reset", "/reset-state", "/live-mcp-servers/reconnect")


def load_manifest(env=None):
    """The rendered chat agents, or None when chat is not deployed. A damaged manifest stops start-up."""
    path = (os.environ if env is None else env).get("ROOTEDOPS_CHAT_MANIFEST")
    if not path:
        return None
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    agents, workspaces = data.get("agents"), data.get("workspaces")
    if data.get("kind") != MANIFEST_KIND or data.get("schema_version") != 1 or not isinstance(agents, dict) \
            or not isinstance(workspaces, list) \
            or not all(isinstance(w, str) and w.startswith("/") and os.path.normpath(w) == w and w != "/"
                       for w in workspaces):
        raise ValueError(f"{path} is not a chat manifest")
    for name, entry in agents.items():
        own = entry.get("workspaces", []) if isinstance(entry, dict) else None
        if not name.startswith(PREFIX) or not entry["config_sha256"] or not entry["harness"] or not entry["models"] \
                or not all(isinstance(w, str) and w.startswith("/") and os.path.normpath(w) == w and w != "/"
                           for w in own):
            raise ValueError(f"{path}: invalid chat agent {name!r}")
    return data


def is_chat(name):
    return str(name or "").startswith(PREFIX)


def check_session(manifest, *, agent, loaded, conv, harness, model, workspace, host_id):
    """Raise ``authz.Refused`` unless this session is exactly a rendered chat agent in a chat folder."""
    def refuse(detail):
        raise authz.Refused("chat_policy", detail)

    if conv.parent_conversation_id or conv.sub_agent_name:
        refuse("a chat agent cannot run as a sub-agent")
    if agent.session_id is not None:
        refuse("the chat agent was modified for this session")
    entry = manifest["agents"].get(agent.name)
    if entry is None:
        refuse("this chat agent is not deployed")
    folder = Path(loaded.workdir)
    if set(os.listdir(folder)) - BUNDLE_FILES \
            or hashlib.sha256((folder / "config.yaml").read_bytes()).hexdigest() != entry["config_sha256"]:
        refuse("the chat agent bundle differs from the rendered one")
    if harness != entry["harness"]:
        refuse(f"harness {harness} is not the chat harness")
    if model not in entry["models"]:
        refuse(f"model {model} is not offered for this chat agent")
    if conv.terminal_launch_args:
        refuse("launch arguments are not allowed")
    if not eligible_host(entry, host_id):
        refuse("this agent runs only on a host prepared for it")
    folders = entry.get("workspaces") or manifest["workspaces"]  # a web search agent has folders of its own
    if workspace not in folders:
        refuse("choose the chat folder as the working directory: " + ", ".join(folders))
    return f"chat:{agent.name}"


def _bare(host_id):
    return str(host_id or "").removeprefix("host_")  # Omnigent reports both forms


def eligible_host(entry, host_id):
    return entry.get("host_ids") is None or _bare(host_id) in {_bare(h) for h in entry["host_ids"]}


def placement_refusal(manifest, name, host_id):
    """Why a new session of this chat agent could never start on that host, or None."""
    entry = manifest["agents"].get(name)
    if entry is None:
        return f"{name} is not a deployed chat agent"
    if eligible_host(entry, host_id):
        return None
    return f"{name} runs only on a chat host prepared for its provider; choose that host"


async def buffered_json(scope, receive, limit=1024 * 1024):
    """A request's JSON object (None when it is not one) and a ``receive`` that replays the body unchanged."""
    if dict(scope.get("headers") or []).get(b"content-type", b"").startswith(b"multipart/"):
        return None, receive
    messages, size = [], 0
    while True:
        message = await receive()
        messages.append(message)
        size += len(message.get("body", b""))
        if message["type"] != "http.request" or not message.get("more_body") or size > limit:
            break

    async def replay():
        return messages.pop(0) if messages else await receive()

    try:
        body = json.loads(b"".join(m.get("body", b"") for m in messages))
    except ValueError:
        body = None
    return (body if isinstance(body, dict) else None), replay


def request_refusal(manifest, name, method, subpath, body):
    """Why this server-to-runner request is not part of a conversation, or None. ``body`` returns the JSON."""
    if method in ("GET", "HEAD", "OPTIONS", "DELETE"):
        return None
    if subpath in POSTS:
        return None
    try:
        data = body() if subpath in ("/events", "/mcp/execute") else None
        if subpath == "/events" and data.get("type") in EVENTS:
            return None
        if subpath == "/mcp/execute":
            tools = (manifest["agents"].get(name) or {}).get("tools") or []
            if data.get("method") == "tools/list":
                return None
            if data.get("method") == "tools/call" and data.get("params", {}).get("name") in tools:
                return None
    except (ValueError, AttributeError, TypeError):
        pass
    return "a conversation cannot use this operation"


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
