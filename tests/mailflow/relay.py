"""Owner-only forwards for the native MailFlow evaluation."""
import asyncio
import os
import sys
from pathlib import Path


async def copy(reader, writer):
    while data := await reader.read(65536):
        writer.write(data)
        await writer.drain()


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
    for name, port in (("mailflow", 18445), ("identity", 19443)):
        async def connect(reader, writer, target=port):
            await relay(reader, writer, target)
        servers.append(await asyncio.start_unix_server(connect, path=directory / (name + ".sock")))
    (directory / "relay.pid").write_text(str(os.getpid()))
    await asyncio.gather(*(server.serve_forever() for server in servers))


if __name__ == "__main__":
    asyncio.run(serve(Path(sys.argv[1])))
