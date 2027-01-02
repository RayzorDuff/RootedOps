"""Server-side enforcement for Omnigent v0.24.0 (version-pinned shim; the installed package is not modified).

Boundaries, all inside the server process where workers cannot alter them:

1. ``HostRegistry.send_text`` - every ``host.launch_runner`` frame (create, relaunch, ``POST /v1/hosts/{id}/runners``).
2. ``WSTunnelTransport.handle_async_request`` - every state-changing server-to-runner request for a session (prompts,
   scheduled and agent-sent messages, compaction, terminals, shell, background titles).
3. Terminal attach WebSocket - keystrokes typed into a native harness.
4. Loopback direct attach is disabled, so browsers cannot reach a runner terminal around (3).

``ROOTEDOPS_ENFORCEMENT``: ``off`` (default), ``audit`` (log decisions, allow) or ``enforce``. Any patch or
configuration failure in ``audit``/``enforce`` aborts start-up.

Conversation-only sessions (``rootedops_chat_lock``) need no authorization record; their own rules apply in every
mode, and the gate is armed in ``off`` too when a chat manifest is configured.
"""

import asyncio
import importlib.abc
import importlib.util
import inspect
import json
import logging
import os
import re
import sys

import rootedops_authz as authz
import rootedops_chat_lock as chat

TARGET = "omnigent.server.app"
MODES = ("off", "audit", "enforce")
LOG = logging.getLogger("rootedops.enforcement")
SESSION_PATH = re.compile(r"^/v1/sessions/([^/]+)(/.*)?$")
ATTACH_PATH = re.compile(r"/v1/sessions/([^/]+)/resources/terminals/[^/]+/attach/?$")
CONTROL_EVENTS = ("interrupt", "stop_session")  # stopping is always allowed


def mode_of(env=None):
    mode = ((os.environ if env is None else env).get("ROOTEDOPS_ENFORCEMENT") or "off").strip().lower()
    if mode not in MODES:
        raise ValueError(f"ROOTEDOPS_ENFORCEMENT must be one of {MODES}, not {mode!r}")
    return mode


def find_sub_agent(spec, name):
    pending = list(getattr(spec, "sub_agents", None) or [])
    while pending:
        sub = pending.pop(0)
        if sub.name == name:
            return sub
        pending.extend(getattr(sub, "sub_agents", None) or [])
    return None


class Gate:
    def __init__(self, mode, conversation_store, agent_store, agent_cache, env=None):
        env = os.environ if env is None else env
        self.mode = mode
        self.conversations, self.agents, self.cache = conversation_store, agent_store, agent_cache
        self.registry = env.get("ROOTEDOPS_AUTHZ_REGISTRY") or authz.DEFAULT_REGISTRY
        self.state = env.get("ROOTEDOPS_AUTHZ_STATE") or "/data/rootedops-authz"
        self.uids = authz.trusted_uids(env)
        self.allow_qualification = authz.allow_qualification(env)
        self.chat = chat.load_manifest(env)

    def chat_agent(self, session_id):
        """The name of the chat agent this session runs, or None for every other session."""
        if self.chat is None:
            return None
        conv = self.conversations.get_conversation(session_id)
        agent = self.agents.get(conv.agent_id) if conv is not None and conv.agent_id else None
        return agent.name if agent is not None and chat.is_chat(agent.name) else None

    def decide_chat(self, session_id, *, frame=None, model=None):
        from omnigent.harness_aliases import canonicalize_harness

        conv = self.conversations.get_conversation(session_id)
        agent = self.agents.get(conv.agent_id)
        loaded = self.cache.load(agent.id, agent.bundle_location, expand_env=agent.operator_authored)
        executor = loaded.spec.executor
        harness = canonicalize_harness(conv.harness_override or executor.harness_kind)
        workspace, host_id = conv.workspace, conv.host_id
        if frame is not None:
            workspace, host_id = frame["workspace"], frame["host_id"]
            if frame["harness"] and canonicalize_harness(frame["harness"]) != harness:
                raise authz.Refused("chat_policy", "the launch names another harness")
            if frame["inference_config"] is not None or frame["session_env_handoff_id"]:
                raise authz.Refused("chat_policy", "the launch carries provider configuration or environment")
        return chat.check_session(self.chat, agent=agent, loaded=loaded, conv=conv, harness=harness,
                                  model=model or conv.model_override or executor.model, workspace=workspace,
                                  host_id=host_id)

    def _agent(self, conv):
        agent = self.agents.get(conv.agent_id) if conv.agent_id else None
        if agent is None:
            raise authz.Refused("session_unknown", "no agent")
        spec = self.cache.load(agent.id, agent.bundle_location, expand_env=agent.operator_authored).spec
        return agent, spec

    def session_facts(self, session_id):
        """What would run: the root session's host/workspace with this session's harness, model and agent."""
        conv = self.conversations.get_conversation(session_id)
        if conv is None:
            raise authz.Refused("session_unknown")
        root, seen = conv, {conv.id}
        while root.parent_conversation_id:
            if root.parent_conversation_id in seen:
                raise authz.Refused("session_unknown", "parent session cycle")
            seen.add(root.parent_conversation_id)
            root = self.conversations.get_conversation(root.parent_conversation_id)
            if root is None:
                raise authz.Refused("session_unknown", "parent session is missing")
        agent, spec = self._agent(conv)
        if conv.sub_agent_name:  # a sub-agent child shares the parent's bundle but runs its own harness and model
            spec = find_sub_agent(spec, conv.sub_agent_name)
            if spec is None:
                raise authz.Refused("session_unknown", "the sub-agent cannot be resolved")
        from omnigent.harness_aliases import canonicalize_harness

        executor = spec.executor
        harness = canonicalize_harness(conv.harness_override or executor.harness_kind)
        model = conv.model_override or executor.model or (executor.config or {}).get("model")
        args = list(root.terminal_launch_args or [])
        if conv.id != root.id:
            args += list(conv.terminal_launch_args or [])
        if conv.workspace and root.workspace and conv.workspace != root.workspace:
            raise authz.Refused("workspace_not_provisioned", "child session uses another directory")
        custom = agent.session_id is not None or bool(executor.auth) or bool(executor.connection)
        return {"root": root.id, "host_id": root.host_id, "workspace": root.workspace, "harness": harness,
                "model": model, "agent_name": agent.name, "terminal_args": args, "custom_credentials": custom}

    def decide(self, session_id, *, frame=None, model=None):
        """Raise ``authz.Refused`` unless this session may execute now; returns the authorization id."""
        facts = self.session_facts(session_id)
        if frame is not None:
            facts["host_id"] = frame["host_id"]
            facts["workspace"] = frame["workspace"]
            if frame["harness"]:
                from omnigent.harness_aliases import canonicalize_harness

                facts["harness"] = canonicalize_harness(frame["harness"])
            if frame["inference_config"] is not None or frame["session_env_handoff_id"]:
                raise authz.Refused("fallback_prohibited", "the launch carries provider configuration or environment")
        if model:  # the model named in the request itself (per-message override, routing or model change)
            facts["model"] = model
        if facts["custom_credentials"]:
            raise authz.Refused("fallback_prohibited", "the agent bundle brings its own credentials or connection")
        authz.check_terminal_args(facts["terminal_args"])
        record = authz.select(authz.load_registry(self.registry, self.uids), host_id=facts["host_id"],
                              workspace=facts["workspace"])
        authz.check_current(record)
        authz.check_route(record, harness=facts["harness"], model=facts["model"], agent_name=facts["agent_name"],
                          allow_qualification=self.allow_qualification)
        authz.claim(self.state, record, facts["root"])
        return record["authorization_id"]

    def refusal(self, session_id, boundary, **kw):
        """The refusal to act on (None = proceed). Audit mode logs and proceeds, except for chat sessions."""
        is_chat = False
        try:
            is_chat = self.chat_agent(session_id) is not None
            if not is_chat and self.mode == "off":
                return None
            if is_chat and boundary == "terminal-attach":
                raise authz.Refused("chat_policy", "a conversation has no terminal")
            auth_id = (self.decide_chat if is_chat else self.decide)(session_id, **kw)
        except authz.Refused as exc:
            refused = exc
        except Exception as exc:  # noqa: BLE001 - an unexpected failure must not authorize execution
            LOG.exception("authorization check failed")
            refused = authz.Refused("gate_error", type(exc).__name__)
            is_chat = is_chat or self.chat is not None and self.mode == "off"
        else:
            LOG.info("authorized %s at %s under %s", session_id, boundary, auth_id)
            return None
        blocking = is_chat or self.mode == "enforce"
        LOG.warning("%s session %s at %s: %s", "refused" if blocking else "audit (would refuse)",
                    session_id, boundary, refused.message)
        return refused if blocking else None


def _omnigent_error(message):
    from omnigent.errors import ErrorCode, OmnigentError

    return OmnigentError(message, code=ErrorCode.FORBIDDEN)


def patch_launch(registry_cls, gate_ref):
    original = registry_cls.send_text

    def send_text(self, conn, data):
        from omnigent.host.frames import HostLaunchRunnerFrame, decode_host_frame

        frame = decode_host_frame(data)
        if isinstance(frame, HostLaunchRunnerFrame):
            refused = gate_ref["gate"].refusal(
                frame.session_id, "launch",
                frame={"host_id": conn.host_id, "workspace": frame.workspace, "harness": frame.harness,
                       "inference_config": frame.inference_config,
                       "session_env_handoff_id": frame.session_env_handoff_id})
            if refused:
                conn.pending_launches.pop(frame.request_id, None)
                raise _omnigent_error(refused.message)
        return original(self, conn, data)

    registry_cls.send_text = send_text


def patch_transport(transport_cls, gate_ref):
    original = transport_cls.handle_async_request

    async def handle_async_request(self, request):
        import httpx

        match = SESSION_PATH.match(request.url.path)
        gate = gate_ref["gate"]
        if match and gate.chat is not None:
            name = await asyncio.to_thread(gate.chat_agent, match.group(1))
            if name is not None:
                raw = await request.aread()
                reason = chat.request_refusal(gate.chat, name, request.method, match.group(2),
                                              lambda: json.loads(raw))
                if reason:
                    refused = authz.Refused("chat_policy", reason)
                    LOG.warning("refused session %s %s %s: %s", match.group(1), request.method, match.group(2),
                                refused.message)
                    return httpx.Response(403, request=request,
                                          json={"error": {"code": "forbidden", "message": refused.message}})
        if match and request.method not in ("GET", "HEAD", "OPTIONS", "DELETE"):
            control, model, forbidden_event = False, None, None
            if match.group(2) == "/events":
                try:
                    event = json.loads(await request.aread())
                    if not isinstance(event, dict):
                        raise ValueError("event must be an object")
                    data = event.get("data") if isinstance(event.get("data"), dict) else {}
                    control = event.get("type") in CONTROL_EVENTS
                    if event.get("inference_config") is not None or data.get("inference_config") is not None \
                            or event.get("harness_override") or data.get("harness_override"):
                        forbidden_event = authz.Refused(
                            "fallback_prohibited", "per-event provider configuration or harness override is prohibited"
                        )
                    model = (
                        event.get("model_override")
                        or data.get("model_override")
                        or (event.get("model") or data.get("model") if event.get("type") == "model_change" else None)
                    )
                except (ValueError, AttributeError):
                    control = False
            if forbidden_event is not None and gate_ref["gate"].mode == "enforce":
                return httpx.Response(403, request=request,
                                      json={"error": {"code": "forbidden", "message": forbidden_event.message}})
            if not control:
                refused = await asyncio.to_thread(gate_ref["gate"].refusal, match.group(1), "dispatch",
                                                  model=model if isinstance(model, str) else None)
                if refused:
                    return httpx.Response(403, request=request,
                                          json={"error": {"code": "forbidden", "message": refused.message}})
        return await original(self, request)

    transport_cls.handle_async_request = handle_async_request


class AttachGate:
    """ASGI middleware: refuse terminal attach for a session that may not execute."""

    def __init__(self, app, gate_ref):
        self.app, self.gate_ref = app, gate_ref

    async def __call__(self, scope, receive, send):
        if scope["type"] == "websocket":
            match = ATTACH_PATH.search(scope.get("path", ""))
            if match:
                refused = await asyncio.to_thread(self.gate_ref["gate"].refusal, match.group(1), "terminal-attach")
                if refused:
                    await receive()
                    await send({"type": "websocket.close", "code": 4403, "reason": refused.message[:120]})
                    return
        await self.app(scope, receive, send)


class PlacementGate:
    """ASGI middleware: refuse a chat agent on a host not prepared for it before a session exists. The launch
    boundary refuses it anyway; this answers at the point where another host can still be chosen."""

    def __init__(self, app, gate_ref):
        self.app, self.gate_ref = app, gate_ref

    def reason(self, body):
        gate = self.gate_ref["gate"]
        agent_id, host_id = body.get("agent_id"), body.get("host_id")
        if not isinstance(agent_id, str) or not isinstance(host_id, str):
            return None
        agent = gate.agents.get(agent_id)
        if agent is None or not chat.is_chat(agent.name):
            return None
        return chat.placement_refusal(gate.chat, agent.name, host_id)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope.get("method") == "POST" and scope.get("path") == "/v1/sessions":
            body, receive = await chat.buffered_json(scope, receive)
            reason = None if body is None else await asyncio.to_thread(self.reason, body)
            if reason:
                message = authz.Refused("chat_policy", reason).message
                payload = json.dumps({"error": {"code": "conflict", "message": message}}).encode()
                await send({"type": "http.response.start", "status": 409,
                            "headers": [(b"content-type", b"application/json"),
                                        (b"content-length", str(len(payload)).encode())]})
                await send({"type": "http.response.body", "body": payload})
                return
        await self.app(scope, receive, send)


def armed(mode, env=None):
    return mode != "off" or bool((os.environ if env is None else env).get("ROOTEDOPS_CHAT_MANIFEST"))


def _apply(module, env=None):
    mode = mode_of(env)
    if not armed(mode, env):
        return module
    from omnigent.runner.transports.ws_tunnel.transport import WSTunnelTransport
    from omnigent.server import _runner_ws_tunnel
    from omnigent.server.host_registry import HostRegistry
    from omnigent.version import VERSION

    if VERSION != "0.24.0":
        raise RuntimeError(f"unsupported Omnigent {VERSION}: enforcement is verified for 0.24.0 only")
    for owner, name in ((module, "create_app"), (_runner_ws_tunnel, "make_direct_attach_resolver"),
                        (HostRegistry, "send_text"), (WSTunnelTransport, "handle_async_request")):
        if not callable(getattr(owner, name, None)):
            raise RuntimeError(f"unsupported Omnigent: {name} is missing; enforcement cannot be applied")
    gate_ref = {}
    create_app = module.create_app
    signature = inspect.signature(create_app)
    patch_launch(HostRegistry, gate_ref)
    patch_transport(WSTunnelTransport, gate_ref)
    if mode == "enforce":
        disabled = lambda *a, **k: (lambda *a2, **k2: None)  # noqa: E731
        _runner_ws_tunnel.make_direct_attach_resolver = disabled
        if hasattr(module, "make_direct_attach_resolver"):
            module.make_direct_attach_resolver = disabled

    def gated_create_app(*args, **kwargs):
        bound = signature.bind(*args, **kwargs).arguments
        gate_ref["gate"] = Gate(mode, bound["conversation_store"], bound["agent_store"], bound["agent_cache"], env)
        app = create_app(*args, **kwargs)
        app.add_middleware(AttachGate, gate_ref=gate_ref)
        if gate_ref["gate"].chat is not None:
            app.add_middleware(PlacementGate, gate_ref=gate_ref)
        LOG.warning("RootedOps enforcement active: mode=%s registry=%s", mode, gate_ref["gate"].registry)
        return app

    gated_create_app.rootedops_mode = mode
    module.create_app = gated_create_app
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
    if armed(mode, env) and not any(isinstance(f, _Finder) for f in sys.meta_path):
        if TARGET in sys.modules:
            _apply(sys.modules[TARGET], env)
        else:
            sys.meta_path.insert(0, _Finder())
    return mode
