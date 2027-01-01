#!/usr/bin/env python3
"""TEST-ONLY OIDC discovery stub for isolated Omnigent test installations (for example test3).

The pinned Omnigent server fetches the OIDC discovery document over verified HTTPS at startup and
refuses to start without it. A test host with no real issuer can satisfy that with this stub. It
serves the discovery document and an empty JWKS and nothing else, so *no login can succeed*: it
cannot authenticate anyone, and therefore cannot authorize any session, provider use or inference.

Run it inside the already-pulled Omnigent server image (which provides Python) with a private CA:

  docker run -d --name omnigent-oidc-stub --restart unless-stopped -p BRIDGE_GATEWAY_IP:443:443 \\
    -v DIR:/stub:ro --entrypoint python IMAGE /stub/omnigent_oidc_stub.py \\
    --issuer https://HOST/application/o/omnigent/ --cert /stub/server.crt --key /stub/server.key
"""
import argparse
import http.server
import json
import ssl
from urllib.parse import urlsplit

ap = argparse.ArgumentParser()
ap.add_argument("--issuer", required=True)
ap.add_argument("--cert", required=True)
ap.add_argument("--key", required=True)
ap.add_argument("--port", type=int, default=443)
args = ap.parse_args()
issuer = args.issuer.rstrip("/") + "/"
base_path = urlsplit(issuer).path
DISCOVERY = {"issuer": issuer, "authorization_endpoint": issuer + "authorize/", "token_endpoint": issuer + "token/",
             "userinfo_endpoint": issuer + "userinfo/", "jwks_uri": issuer + "jwks/",
             "response_types_supported": ["code"], "subject_types_supported": ["public"],
             "id_token_signing_alg_values_supported": ["RS256"], "scopes_supported": ["openid", "email", "profile"],
             "token_endpoint_auth_methods_supported": ["client_secret_post"]}


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path == base_path + ".well-known/openid-configuration":
            body = json.dumps(DISCOVERY).encode()
        elif self.path == base_path + "jwks/":
            body = b'{"keys": []}'
        else:
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


server = http.server.ThreadingHTTPServer(("0.0.0.0", args.port), Handler)
ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
ctx.load_cert_chain(args.cert, args.key)
server.socket = ctx.wrap_socket(server.socket, server_side=True)
server.serve_forever()
