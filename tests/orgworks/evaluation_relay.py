"""Relay owner-only Unix sockets into the disposable browser test network."""

import asyncio
import os
import sys
from pathlib import Path


async def copy(source, destination):
    while data := await source.read(65536):
        destination.write(data)
        await destination.drain()


async def relay(reader, writer, port):
    upstream = None
    try:
        remote, upstream = await asyncio.open_connection("127.0.0.1", port)
        tasks = {asyncio.create_task(copy(reader, upstream)), asyncio.create_task(copy(remote, writer))}
        _, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    finally:
        writer.close()
        if upstream:
            upstream.close()


async def serve(directory):
    os.umask(0o077)
    servers = []
    sockets = [("appsmith", 18444), ("panel", 18443), ("authentik", 9443)]
    if (directory / "viewer.pid").is_file():
        sockets.append(("viewer", 18446))
    for name, port in sockets:
        async def connect(reader, writer, target=port):
            await relay(reader, writer, target)
        servers.append(await asyncio.start_unix_server(connect, path=directory / (name + ".sock")))
    (directory / "relay.pid").write_text(str(os.getpid()))
    await asyncio.gather(*(server.serve_forever() for server in servers))


if __name__ == "__main__":
    asyncio.run(serve(Path(sys.argv[1])))
