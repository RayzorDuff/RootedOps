#!/usr/bin/env python3
"""Loopback TLS in front of a plain loopback HTTP service (disposable CI only).

The jurisdiction plugin only calls an HTTPS verifier. In production a reverse proxy supplies TLS.
"""
import argparse
import http.server
import ssl
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--certificate', required=True)
    parser.add_argument('--key', required=True)
    parser.add_argument('--listen', type=int, required=True)
    parser.add_argument('--target', type=int, required=True)
    parser.add_argument('--record', help='keep the last request body, to explain a refusal; synthetic data only')
    args = parser.parse_args()
    upstream = build_opener(ProxyHandler({})).open

    class Forward(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers.get('Content-Length', 0)))
            if args.record:
                with open(args.record, 'wb') as last:
                    last.write(body)
            request = Request(f'http://127.0.0.1:{args.target}{self.path}', data=body, headers={
                name: self.headers[name] for name in ('Authorization', 'Content-Type') if self.headers[name]})
            try:
                with upstream(request, timeout=30) as reply:
                    status, payload = reply.status, reply.read()
            except HTTPError as error:
                status, payload = error.code, error.read()
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    server = http.server.ThreadingHTTPServer(('127.0.0.1', args.listen), Forward)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(args.certificate, args.key)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    server.serve_forever()


if __name__ == '__main__':
    main()
