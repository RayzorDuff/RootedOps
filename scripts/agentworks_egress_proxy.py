#!/usr/bin/env python3
"""The only way out of an AgentWorks worker network (#335).

Two listeners, both deny by default:

* an HTTP ``CONNECT`` proxy that opens TLS tunnels to allowlisted ``host:port`` destinations only;
* optionally, a raw TCP forward to one fixed upstream (the Omnigent server, whose client cannot use a proxy).

An allowlisted name that resolves to a private, loopback or link-local address is still refused, so a name
cannot be used to reach the host, another worker or production services. Standard library only; it sees no
tunnel content and no credential.
"""
from __future__ import annotations

import argparse
import asyncio
import ipaddress
import os
from pathlib import Path
import socket
import sys


def load_allowlist(path):
    """Lines of ``host:port`` or ``*.domain:port``; ``#`` starts a comment."""
    entries = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip().lower()
        if not line:
            continue
        host, _, port = line.rpartition(":")
        if not host or not port.isdigit():
            raise ValueError(f"not host:port: {line}")
        entries.append((host, int(port)))
    return entries


def allowed(entries, host, port):
    host = host.lower().rstrip(".")
    return any(port == p and (host == name or name.startswith("*.") and host.endswith(name[1:]))
               for name, p in entries)


async def public_address(host, port, resolve=None):
    """One address to connect to, or None. Every resolved address must be public."""
    resolve = resolve or asyncio.get_running_loop().getaddrinfo
    found = await resolve(host, port, type=socket.SOCK_STREAM)
    addresses = [item[4][0] for item in found]
    if not addresses or not all(ipaddress.ip_address(a.split("%")[0]).is_global for a in addresses):
        return None
    return addresses[0]


async def pipe(reader, writer):
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    except (ConnectionError, OSError):
        pass
    finally:
        writer.close()


async def join(client, upstream):
    await asyncio.gather(pipe(client[0], upstream[1]), pipe(upstream[0], client[1]))


def log(*parts):
    print(*parts, file=sys.stderr, flush=True)


async def connect_proxy(entries, reader, writer, resolve=None):
    async def refuse(reason, target):
        log("denied", target, reason)
        writer.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        await writer.drain()
        writer.close()

    try:
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 15)
        method, target, _ = head.split(b"\r\n", 1)[0].decode("ascii").split(" ", 2)
        if method != "CONNECT":
            return await refuse("only CONNECT", method)
        host, _, port = target.rpartition(":")
        host, port = host.strip("[]"), int(port)
        if not allowed(entries, host, port):
            return await refuse("not allowlisted", target)
        address = await public_address(host, port, resolve)
        if not address:
            return await refuse("not a public address", target)
        upstream = await asyncio.wait_for(asyncio.open_connection(address, port), 20)
    except (ValueError, UnicodeError, OSError, asyncio.TimeoutError, asyncio.IncompleteReadError,
            asyncio.LimitOverrunError) as exc:
        return await refuse(type(exc).__name__, "request")
    writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
    await writer.drain()
    await join((reader, writer), upstream)


async def forward(upstream, reader, writer):
    host, _, port = upstream.rpartition(":")
    try:
        other = await asyncio.wait_for(asyncio.open_connection(host.strip("[]"), int(port)), 20)
    except (OSError, asyncio.TimeoutError) as exc:
        log("forward failed", type(exc).__name__)
        writer.close()
        return
    await join((reader, writer), other)


async def serve(args):
    entries = load_allowlist(args.allowlist)
    servers = [await asyncio.start_server(lambda r, w: connect_proxy(entries, r, w), "0.0.0.0", args.port,
                                          limit=16384)]
    if args.forward_upstream:
        servers.append(await asyncio.start_server(lambda r, w: forward(args.forward_upstream, r, w),
                                                  "0.0.0.0", args.forward_port))
    log(f"egress: {len(entries)} allowed destinations")
    await asyncio.gather(*(s.serve_forever() for s in servers))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--allowlist", default=os.environ.get("EGRESS_ALLOWLIST", "/etc/egress/allowlist"))
    parser.add_argument("--port", type=int, default=3128)
    parser.add_argument("--forward-upstream", default=os.environ.get("OMNIGENT_UPSTREAM"),
                        help="host:port of the Omnigent server, as reachable from this container")
    parser.add_argument("--forward-port", type=int, default=int(os.environ.get("OMNIGENT_PORT", "443")))
    asyncio.run(serve(parser.parse_args(argv)))


if __name__ == "__main__":
    main()
