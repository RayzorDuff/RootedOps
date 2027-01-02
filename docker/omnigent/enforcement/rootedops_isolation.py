"""Keep operator conversations away from worker identities (Omnigent 0.24.0; the installed package is not modified).

Omnigent authorizes by signed-in identity: a session is readable by its owner, by identities it was shared with and
by administrators. A host launches only its owner's sessions, and the runner it starts acts as that owner. A
worker account that signs in as the operator therefore *is* the operator, whatever it is asked to do. The boundary
is a separate, non-administrator identity per worker account; this module holds an installation to it.

``ROOTEDOPS_ISOLATION``: ``off`` (default), ``audit`` (log what would be refused) or ``enforce``, with the operator
and worker identities in ``ROOTEDOPS_ISOLATION_POLICY``. In ``enforce``:

- a session with tools launches, and is acted on, only when a worker identity owns it and its host. Everyone
  else, including the operator, runs conversation-only chat agents;
- a worker identity that is an administrator is refused everything;
- a worker identity cannot change who may see anything;
- ``__public__`` grants, old and new, give nothing;
- each operator identity gets manage access to every session a worker identity comes to own.

The limit is the identity. Omnigent 0.24.0 has no credential narrower than a user, so the sessions of one worker
identity can read one another. Give work that must be kept apart separate identities and Linux accounts.
"""

import asyncio
import functools
import importlib.abc
import importlib.util
import inspect
import json
import logging
import os
from pathlib import Path
import re
import sys

import rootedops_chat_lock as chat

TARGET = "omnigent.server.app"
MODES = ("off", "audit", "enforce")
KIND = "rootedops.isolation_policy"
LOG = logging.getLogger("rootedops.isolation")
SESSION_PATH = re.compile(r"^/v1/sessions/([^/]+)(/.*)?$")
CONTROL_EVENTS = ("interrupt", "stop_session")  # stopping is always allowed
SHARING_PATH = re.compile(r"/(permissions|share-mode|sharing)(/|$)")
RUNNER_PATH = re.compile(r"^/v1/runners/([^/]+)/(token|tunnel)/?$")
ATTACH_PATH = re.compile(r"^/v1/sessions/([^/]+)/resources/terminals/[^/]+/attach/?$")
PUBLIC = "__public__"
OWNER, MANAGE = 4, 3


def mode_of(env=None):
    mode = ((os.environ if env is None else env).get("ROOTEDOPS_ISOLATION") or "off").strip().lower()
    if mode not in MODES:
        raise ValueError(f"ROOTEDOPS_ISOLATION must be one of {MODES}, not {mode!r}")
    return mode


def load_policy(path):
    """Operator and worker identities as Omnigent names them. Anything unclear stops start-up."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("kind") != KIND or data.get("schema_version") != 1 \
            or set(data) - {"kind", "schema_version", "operators", "workers", "note"}:
        raise ValueError(f"{path} is not an isolation policy")
    policy = {}
    for key in ("operators", "workers"):
        names = data.get(key)
        if not isinstance(names, list) or not names \
                or not all(isinstance(n, str) and n.strip() == n and n and "*" not in n and n != PUBLIC
                           for n in names):
            raise ValueError(f"{path}: {key} names each identity; there is no wildcard")
        policy[key] = tuple(names)
    folded = lambda key: {n.casefold() for n in policy[key]}
    if folded("operators") & folded("workers"):
        raise ValueError(f"{path}: an identity is either an operator or a worker")
    return policy


class Isolation:
    def __init__(self, mode, policy, *, conversation_store, agent_store, permission_store, host_store, manifest):
        if permission_store is None or host_store is None:
            raise RuntimeError("isolation needs Omnigent authentication and its host records")
        self.mode, self.manifest = mode, manifest
        self.conversations, self.agents = conversation_store, agent_store
        self.permissions, self.hosts = permission_store, host_store
        self.operators = policy["operators"]
        self._workers = {n.casefold() for n in policy["workers"]}

    def is_worker(self, user):
        return bool(user) and user.casefold() in self._workers

    def _root(self, session_id):
        conv, seen = self.conversations.get_conversation(session_id), set()
        while conv is not None and conv.parent_conversation_id and conv.id not in seen:
            seen.add(conv.id)
            conv = self.conversations.get_conversation(conv.parent_conversation_id)
        return None if conv is None or conv.parent_conversation_id else conv

    def conversation_only(self, agent_id):
        """A rendered chat agent. The server gate holds the session to that agent's exact bundle and tools."""
        agent = self.agents.get(agent_id) if agent_id else None
        return bool(self.manifest and agent is not None and agent.session_id is None
                    and chat.is_chat(agent.name) and agent.name in self.manifest["agents"])

    def _host_owner(self, host_id):
        host = self.hosts.get_host(host_id)
        return None if host is None else host.user_id

    def session_reason(self, session_id, host_id=None):
        """Why this session may not execute, or None."""
        conv, root = self.conversations.get_conversation(session_id), self._root(session_id)
        if conv is None or root is None:
            return "the session cannot be resolved"
        if conv.id == root.id and not conv.sub_agent_name and self.conversation_only(conv.agent_id):
            return None
        grants, _ = self.permissions.list_for_session(root.id, limit=1000)
        if not any(g.level >= OWNER and self.is_worker(g.user_id) for g in grants):
            return "a session with tools must belong to a worker identity"
        host_id = host_id or root.host_id
        if host_id and not self.is_worker(self._host_owner(host_id)):
            return "a session with tools runs only on a host of a worker identity"
        return None

    def runner_reason(self, runner_id):
        """Why this runner may not act for its sessions, or None.

        A runner proves itself with a binding token, not a login: the server answers with a token of the session's
        owner. That token outlives a change of cookie secret, so a saved one is held to the same rules, and is
        worth nothing once its host is gone.
        """
        from omnigent.stores.host_store import host_is_live

        for conv in self.conversations.list_conversations_by_runner_id(runner_id):
            reason = self.session_reason(conv.id)
            if reason:
                return reason
            root = self._root(conv.id)
            host = self.hosts.get_host(root.host_id) if root.host_id else None
            if root.host_id and (host is None or not host_is_live(host)):
                return "the host of this runner's session is not connected"
        return None

    def check_runner(self, runner_id):
        try:
            reason = self.runner_reason(runner_id)
        except Exception as exc:  # noqa: BLE001 - as above
            LOG.exception("isolation check failed")
            reason = f"the check failed ({type(exc).__name__})"
        return None if reason is None else self.refuse(f"runner {runner_id}", reason)

    def create_reason(self, user, body):
        """Why this new session would never run, answered before it is created."""
        host_id, agent_id = body.get("host_id"), body.get("agent_id")
        if not isinstance(host_id, str) or not isinstance(agent_id, str) or self.conversation_only(agent_id):
            return None
        if not self.is_worker(user) or not self.is_worker(self._host_owner(host_id)):
            return "this host and identity run conversations only; choose a chat agent"
        return None

    def refuse(self, what, reason):
        """The text of a refusal, or None when only auditing."""
        enforce = self.mode == "enforce"
        LOG.warning("%s %s: %s", "refused" if enforce else "audit (would refuse)", what, reason)
        return f"RootedOps [isolation]: {reason}" if enforce else None

    def check_session(self, session_id, boundary, host_id=None):
        try:
            reason = self.session_reason(session_id, host_id)
        except Exception as exc:  # noqa: BLE001 - an unexpected failure must not authorize execution
            LOG.exception("isolation check failed")
            reason = f"the check failed ({type(exc).__name__})"
        return None if reason is None else self.refuse(f"session {session_id} at {boundary}", reason)

    def request_reason(self, user, method, path, body):
        """Why a worker identity may not make this request, or None. ``body`` is the parsed JSON or None."""
        if user is None:
            return None
        if self.is_worker(user):
            if self.permissions.is_admin(user):
                return "a worker identity must not be an administrator"
            if method not in ("GET", "HEAD", "OPTIONS") and SHARING_PATH.search(path):
                return "a worker identity cannot change who may see anything"
        elif method == "PUT" and path.endswith("/permissions") and (body or {}).get("user_id") == PUBLIC:
            return "public sharing is off"
        return None


def patch_launch(registry_cls, ref):
    original = registry_cls.send_text

    def send_text(self, conn, data):
        from omnigent.errors import ErrorCode, OmnigentError
        from omnigent.host.frames import HostLaunchRunnerFrame, decode_host_frame

        frame = decode_host_frame(data)
        if isinstance(frame, HostLaunchRunnerFrame):
            refused = ref["isolation"].check_session(frame.session_id, "launch", conn.host_id)
            if refused:
                conn.pending_launches.pop(frame.request_id, None)
                raise OmnigentError(refused, code=ErrorCode.FORBIDDEN)
        return original(self, conn, data)

    registry_cls.send_text = send_text


def patch_transport(transport_cls, ref):
    """A runner started before isolation was enforced must not be driven afterwards."""
    original = transport_cls.handle_async_request

    async def handle_async_request(self, request):
        import httpx

        match = SESSION_PATH.match(request.url.path)
        if match and request.method not in ("GET", "HEAD", "OPTIONS", "DELETE"):
            control = False
            if match.group(2) == "/events":
                try:
                    control = json.loads(await request.aread()).get("type") in CONTROL_EVENTS
                except (ValueError, AttributeError):
                    pass
            if not control:
                refused = await asyncio.to_thread(ref["isolation"].check_session, match.group(1), "dispatch")
                if refused:
                    return httpx.Response(403, request=request,
                                          json={"error": {"code": "forbidden", "message": refused}})
        return await original(self, request)

    transport_cls.handle_async_request = handle_async_request


def patch_grants(store, ref):
    """Give operators manage access to whatever a worker identity comes to own."""
    def watch(original):
        @functools.wraps(original)
        def grant(user_id, conversation_id, level, **kwargs):
            result = original(user_id, conversation_id, level, **kwargs)
            isolation = ref["isolation"]
            if isolation.mode == "enforce" and level >= OWNER and isolation.is_worker(user_id):
                for operator in isolation.operators:
                    try:
                        store.ensure_user(operator)
                        original_grant(operator, conversation_id, MANAGE, ensure_minimum=True)
                    except Exception:  # noqa: BLE001 - the session stays private to the worker; say so
                        LOG.exception("could not give %s access to session %s", operator, conversation_id)
            return result

        return grant

    original_grant = store.grant
    store.grant = watch(store.grant)
    store.grant_if_absent = watch(store.grant_if_absent)


def ignore_public_grants():
    """Everywhere a ``__public__`` grant is evaluated: the store, the route checks and the list/stream helper."""
    from omnigent.server import permissions
    from omnigent.server.routes import sessions
    from omnigent.server.routes._sessions import helpers, orchestration
    from omnigent.server.routes.sessions import routes_core
    from omnigent.stores.permission_store import sqlalchemy_store

    for module in (permissions, sqlalchemy_store):
        if not callable(getattr(module, "effective_public_level", None)):
            raise RuntimeError(f"unsupported Omnigent: {module.__name__} changed; isolation cannot be applied")
        module.effective_public_level = lambda level: None
    # This one reads the grant rows itself and does not consult the public-sharing ceiling.
    original = getattr(helpers, "_permission_level_from_grants", None)
    importers = (helpers, orchestration, sessions, routes_core)
    if original is None or any(getattr(m, "_permission_level_from_grants", None) is not original for m in importers):
        raise RuntimeError("unsupported Omnigent: the session list permission helper changed")

    def without_public(user_id, grants, is_admin):
        return original(user_id, [g for g in grants if g.user_id != PUBLIC], is_admin)

    for module in importers:
        module._permission_level_from_grants = without_public


class Guard:
    """ASGI middleware: rules about who is asking."""

    def __init__(self, app, ref, auth_provider):
        self.app, self.ref, self.auth = app, ref, auth_provider

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        from starlette.requests import HTTPConnection

        isolation = self.ref["isolation"]
        path, method = scope.get("path", ""), scope.get("method", "GET")
        runner, attach = RUNNER_PATH.match(path), ATTACH_PATH.match(path)
        if runner or attach:
            refused = await asyncio.to_thread(
                isolation.check_runner if runner else functools.partial(isolation.check_session,
                                                                        boundary="terminal-attach"),
                (runner or attach).group(1))
            if refused:
                return await self._refuse(scope, receive, send, refused, 403)
        user = self.auth.get_user_id(HTTPConnection(scope))
        body = None
        if scope["type"] == "http" and ((method == "POST" and path == "/v1/sessions")
                                        or (method == "PUT" and path.endswith("/permissions"))):
            body, receive = await chat.buffered_json(scope, receive)
        reason = await asyncio.to_thread(isolation.request_reason, user, method, path, body)
        status = 403
        if reason is None and user is not None and method == "POST" and path == "/v1/sessions" and body:
            reason = await asyncio.to_thread(isolation.create_reason, user, body)
            status = 409
        refused = None if reason is None else isolation.refuse(f"{method} {path}", reason)
        if refused is None:
            return await self.app(scope, receive, send)
        await self._refuse(scope, receive, send, refused, status)

    @staticmethod
    async def _refuse(scope, receive, send, refused, status):
        if scope["type"] == "websocket":
            await receive()
            await send({"type": "websocket.close", "code": 4403, "reason": refused[:120]})
            return
        payload = json.dumps({"error": {"code": "forbidden", "message": refused}}).encode()
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"application/json"),
                                (b"content-length", str(len(payload)).encode())]})
        await send({"type": "http.response.body", "body": payload})


def _apply(module, env=None):
    env = os.environ if env is None else env
    mode = mode_of(env)
    if mode == "off":
        return module
    from omnigent.runner.transports.ws_tunnel.transport import WSTunnelTransport
    from omnigent.server import _runner_ws_tunnel
    from omnigent.server.host_registry import HostRegistry
    from omnigent.version import VERSION

    if VERSION != "0.24.0":
        raise RuntimeError(f"unsupported Omnigent {VERSION}: isolation is verified for 0.24.0 only")
    for owner, name in ((module, "create_app"), (_runner_ws_tunnel, "make_direct_attach_resolver"),
                        (HostRegistry, "send_text"), (WSTunnelTransport, "handle_async_request")):
        if not callable(getattr(owner, name, None)):
            raise RuntimeError(f"unsupported Omnigent: {name} is missing; isolation cannot be applied")
    policy = load_policy(env["ROOTEDOPS_ISOLATION_POLICY"])
    manifest = chat.load_manifest(env)
    ref = {}
    create_app = module.create_app
    signature = inspect.signature(create_app)
    patch_launch(HostRegistry, ref)
    patch_transport(WSTunnelTransport, ref)
    if mode == "enforce":
        ignore_public_grants()
        # A browser attached straight to a runner's loopback terminal would pass no server check.
        disabled = lambda *a, **k: (lambda *a2, **k2: None)  # noqa: E731
        _runner_ws_tunnel.make_direct_attach_resolver = disabled
        if hasattr(module, "make_direct_attach_resolver"):
            module.make_direct_attach_resolver = disabled

    @functools.wraps(create_app)  # other shims inspect the real signature
    def create_app_isolated(*args, **kwargs):
        bound = signature.bind(*args, **kwargs).arguments
        ref["isolation"] = Isolation(
            mode, policy, conversation_store=bound["conversation_store"], agent_store=bound["agent_store"],
            permission_store=bound.get("permission_store"), host_store=bound.get("host_store"), manifest=manifest)
        if bound.get("auth_provider") is None:
            raise RuntimeError("isolation needs Omnigent authentication")
        patch_grants(bound["permission_store"], ref)
        app = create_app(*args, **kwargs)
        app.add_middleware(Guard, ref=ref, auth_provider=bound["auth_provider"])
        LOG.warning("RootedOps isolation active: mode=%s operators=%d workers=%d", mode, len(policy["operators"]),
                    len(policy["workers"]))
        return app

    module.create_app = create_app_isolated
    return module


class _Finder(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path, target=None):
        if name != TARGET:
            return None
        sys.meta_path.remove(self)
        spec = importlib.util.find_spec(name)
        if spec is None or spec.loader is None:
            raise RuntimeError(f"cannot locate {TARGET}; isolation cannot be applied")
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
