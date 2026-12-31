"""Worker launch page and its broker route on the Omnigent server (RootedOps #368; pinned to 0.24.0).

Omnigent 0.24.0 has no supported way to link to a server page from its
navigation, so one same-origin script tag is added to the web application's HTML.

Adds ``GET /agentworks/launch`` and ``POST /v1/agentworks/{operation}``. The
route only forwards to the broker's launcher socket. It grants nothing: the
broker requires an identity-provider signature over the exact plan. Set
``ROOTEDOPS_LAUNCH_SOCKET`` to enable it; unset, nothing changes.
"""

import asyncio
import functools
import importlib.abc
import importlib.util
import inspect
import json
import os
from pathlib import Path
import socket
import sys
from urllib.parse import urlsplit

TARGET = "omnigent.server.app"
UI = Path(__file__).resolve().parent / "launch_ui"
OPERATIONS = ("options", "plan", "approve", "bind", "status", "revoke")
HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff",
           "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'unsafe-inline'; "
                                      "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; "
                                      "form-action 'none'"}


def call(path, op, args, *, timeout=120):
    with socket.socket(socket.AF_UNIX) as conn:
        conn.settimeout(timeout)
        conn.connect(path)
        conn.sendall(json.dumps({"op": op, "args": args}).encode() + b"\n")
        return json.loads(conn.makefile("rb").readline())


NAV_TAG = b'<script src="/agentworks/nav.js" defer></script>'


class NavigationEntry:
    """Adds the "Start a worker" link to web application documents; everything else passes untouched."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        headers = dict(scope.get("headers") or ())
        path = scope.get("path", "")
        if (scope["type"] != "http" or scope.get("method") != "GET" or b"text/html" not in headers.get(b"accept", b"")
                or path.startswith(("/v1/", "/api/", "/auth/", "/agentworks/"))):
            return await self.app(scope, receive, send)
        # Ask for the whole, uncompressed document so the tag can be added to it.
        drop = (b"accept-encoding", b"if-none-match", b"if-modified-since", b"range")
        scope = dict(scope, headers=[(k, v) for k, v in scope["headers"] if k not in drop])
        held = {"start": None, "body": b""}

        async def forward(message):
            if message["type"] == "http.response.start":
                sent = dict(message.get("headers") or ())
                if (message["status"] == 200 and sent.get(b"content-type", b"").startswith(b"text/html")
                        and b"content-encoding" not in sent):
                    held["start"] = message
                    return
            elif held["start"] is not None and message["type"] == "http.response.body":
                held["body"] += message.get("body", b"")
                if message.get("more_body"):
                    return
                body, start = held["body"], held["start"]
                held["start"] = None
                if b"</body>" in body:
                    body = body.replace(b"</body>", NAV_TAG + b"</body>", 1)
                kept = [(k, v) for k, v in start["headers"] if k.lower() not in (b"content-length", b"etag")]
                await send(dict(start, headers=kept + [(b"content-length", str(len(body)).encode())]))
                return await send({"type": "http.response.body", "body": body})
            await send(message)

        return await self.app(scope, receive, forward)


def add_routes(app, auth_provider, socket_path):
    from starlette.requests import Request
    from starlette.responses import JSONResponse, Response
    from starlette.routing import Route

    async def page(request):
        name = {"/agentworks/launch.js": "launch.js", "/agentworks/nav.js": "nav.js"}.get(request.url.path,
                                                                                         "launch.html")
        kind = "text/javascript" if name.endswith(".js") else "text/html"
        return Response((UI / name).read_bytes(), media_type=kind, headers=HEADERS)

    async def operate(request: Request):
        def refuse(status, message):
            return JSONResponse({"error": {"message": message}}, status_code=status, headers=HEADERS)

        if auth_provider is None:
            return refuse(503, "Managed launches need Omnigent authentication to be enabled")
        if auth_provider.get_user_id(request) is None:
            return refuse(401, "Sign in to Omnigent first")
        origin = request.headers.get("origin")
        if origin and urlsplit(origin).netloc != request.headers.get("host"):
            return refuse(403, "Cross-origin requests are not accepted")
        if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
            return refuse(415, "Send JSON")
        op = request.path_params["operation"]
        if op not in OPERATIONS:
            return refuse(404, "Unknown operation")
        raw = await request.body()
        try:
            args = json.loads(raw) if len(raw) <= 65536 else None
            if not isinstance(args, dict):
                raise ValueError
        except ValueError:
            return refuse(400, "Send a JSON object of at most 64 KiB")
        try:
            reply = await asyncio.to_thread(call, socket_path, "launch-" + op, args)
        except (OSError, ValueError):
            return refuse(502, "The RootedOps broker is unavailable")
        if not reply.get("ok"):
            return refuse(409, reply.get("error") or "Refused")
        return JSONResponse(reply["result"], headers=HEADERS)

    # First, so the web application's catch-all route cannot shadow these.
    app.router.routes[0:0] = [Route("/agentworks/launch", page, methods=["GET"]),
                              Route("/agentworks/launch.js", page, methods=["GET"]),
                              Route("/agentworks/nav.js", page, methods=["GET"]),
                              Route("/v1/agentworks/{operation}", operate, methods=["POST"])]


def _apply(module, socket_path):
    from omnigent.version import VERSION

    if VERSION != "0.24.0":
        raise RuntimeError(f"unsupported Omnigent {VERSION}: managed launch is verified for 0.24.0 only")
    create_app = module.create_app
    signature = inspect.signature(create_app)

    @functools.wraps(create_app)  # other shims inspect the real signature
    def create_app_with_launch(*args, **kwargs):
        provider = signature.bind(*args, **kwargs).arguments.get("auth_provider")
        app = create_app(*args, **kwargs)
        add_routes(app, provider, socket_path)
        app.add_middleware(NavigationEntry)
        return app

    module.create_app = create_app_with_launch


class _Finder(importlib.abc.MetaPathFinder):
    def __init__(self, socket_path):
        self.socket_path = socket_path

    def find_spec(self, name, path, target=None):
        if name != TARGET:
            return None
        sys.meta_path.remove(self)
        spec = importlib.util.find_spec(name)
        if spec is None or spec.loader is None:
            raise RuntimeError(f"cannot locate {TARGET}; managed launch cannot be added")
        loader, run = spec.loader, spec.loader.exec_module

        def exec_module(module):
            run(module)
            _apply(module, self.socket_path)

        loader.exec_module = exec_module
        return spec


def install(env=None):
    path = (os.environ if env is None else env).get("ROOTEDOPS_LAUNCH_SOCKET", "").strip()
    if path and not any(isinstance(f, _Finder) for f in sys.meta_path):
        if TARGET in sys.modules:
            _apply(sys.modules[TARGET], path)
        else:
            sys.meta_path.insert(0, _Finder(path))
    return bool(path)
