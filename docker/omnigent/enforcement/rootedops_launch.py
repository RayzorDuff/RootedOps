"""Worker launch page and its broker route on the Omnigent server (RootedOps #368; pinned to 0.24.0).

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


def add_routes(app, auth_provider, socket_path):
    from starlette.requests import Request
    from starlette.responses import JSONResponse, Response
    from starlette.routing import Route

    async def page(request):
        name, kind = (("launch.js", "text/javascript") if request.url.path.endswith(".js")
                      else ("launch.html", "text/html"))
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
