"""Conversation-only Claude sessions on the existing subscription (Omnigent 0.24.0 ``claude-sdk``, version-pinned).

Omnigent already gives this harness no shell or file tools and, with ``skills: none``, loads no user settings,
plugins or hooks. It still offers Claude Code's ``Skill``, ``ToolSearch`` and question tools, may load MCP servers
from the account's own configuration, and no field of an agent spec turns either off. On a chat host, one whose account
names a chat folder in ``~/.config/agentworks/chat-host.json``, a session in that folder gets no built-in tool at all, only the
MCP servers Omnigent passes, and no auto-memory. Sessions elsewhere are untouched. Login is the CLI's own: no
credential is read, copied or configured here.

A second folder, ``web_workspace`` in the same file, gets exactly one built-in tool: Claude's ``WebSearch``, which
the provider runs. ``WebFetch`` is left out because it requests pages from this host, including private addresses.
"""

import datetime
import importlib.abc
import importlib.util
import json
import os
import stat
import sys

TARGET = "omnigent.inner.claude_sdk_executor"
HOST_CONFIG = ".config/agentworks/chat-host.json"


def folder_setting(key, home=None):
    """A folder named in the chat host file, or None. A file rather than a variable: runners and harness processes start from
    an allowlisted environment, and naming extra variables to pass through is refused by the host gate."""
    path = os.path.join(home or os.path.expanduser("~"), HOST_CONFIG)
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o022:
        raise ValueError(f"{path} must be this account's own file, not writable by others")
    with open(path, encoding="utf-8") as handle:
        folder = json.load(handle).get(key)
    if folder is None and key != "workspace":
        return None
    if not isinstance(folder, str) or not folder.startswith("/") or folder == "/" or os.path.normpath(folder) != folder:
        raise ValueError(f"{path}: {key} must be a canonical absolute folder")
    return folder


def chat_folder(home=None):
    return folder_setting("workspace", home)


def web_folder(home=None):
    folder = folder_setting("web_workspace", home)
    if folder is not None and folder == chat_folder(home):
        raise ValueError("web_workspace must differ from workspace")
    return folder


def offered_tools(cwd, home=None):
    """The only built-in tools a session in ``cwd`` is given, or None when it is not a conversation."""
    here = os.path.realpath(cwd or os.getcwd())
    web = web_folder(home)  # read first: a file naming one folder for both is refused, not resolved
    if here == chat_folder(home):
        return []
    return ["WebSearch"] if here == web else None


def time_context(now=None):
    """The chat host's clock in its time zone (``TZ`` of the host service), for every prompt."""
    now = now or datetime.datetime.now().astimezone()
    zone = os.environ.get("TZ") or now.tzname()
    return (f"The user's current local date and time is {now:%A, %Y-%m-%d %H:%M} ({zone}, UTC{now:%z}). "
            "Use this rather than any other date.")


def add_time_hook(sdk, options):
    matcher = getattr(sdk, "HookMatcher", None)
    if matcher is None:
        return

    async def add_time(_payload, _tool_use_id, _context):
        return {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": time_context()}}

    hooks = dict(getattr(options, "hooks", None) or {})
    hooks["UserPromptSubmit"] = [*hooks.get("UserPromptSubmit", []), matcher(hooks=[add_time])]
    options.hooks = hooks


def _apply(module):
    from omnigent.version import VERSION

    cls = getattr(module, "ClaudeSDKExecutor", None)
    base_tools = getattr(cls, "_base_tools", None)
    hook = getattr(cls, "_install_framework_context_hook", None)
    if VERSION != "0.24.0" or base_tools is None or hook is None:
        raise RuntimeError("unsupported Omnigent: Claude chat sessions cannot be restricted")

    def chat_base_tools(self, sdk):
        tools = offered_tools(self._cwd)
        return base_tools(self, sdk) if tools is None else tools

    def chat_context_hook(self, sdk, options, session_key):
        hook(self, sdk, options, session_key)
        tools = offered_tools(self._cwd)
        if tools is not None:
            options.tools = tools
            options.strict_mcp_config = True
            options.env = {**(options.env or {}), "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}
            add_time_hook(sdk, options)

    cls._base_tools = chat_base_tools
    cls._install_framework_context_hook = chat_context_hook


class _Finder(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path, target=None):
        if name != TARGET:
            return None
        sys.meta_path.remove(self)
        spec = importlib.util.find_spec(name)
        if spec is None or spec.loader is None:
            raise RuntimeError(f"cannot locate {TARGET}; Claude chat sessions cannot be restricted")
        loader, run = spec.loader, spec.loader.exec_module

        def exec_module(module):
            run(module)
            _apply(module)

        loader.exec_module = exec_module
        return spec


def install():
    """Wrap the Claude executor wherever this interpreter later imports it. Sessions elsewhere are unaffected."""
    if TARGET in sys.modules:
        if chat_folder() is not None:
            _apply(sys.modules[TARGET])
    elif not any(isinstance(f, _Finder) for f in sys.meta_path):
        if chat_folder() is None:
            return False
        sys.meta_path.insert(0, _Finder())
    return chat_folder() is not None
