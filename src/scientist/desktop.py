"""Private child process for the macOS window. Its stdin is the app's lifetime pipe."""

import argparse
import asyncio
import os
import socket
from pathlib import Path

import uvicorn

from .api import create_app
from .cli import _configured_paths
from .errors import ScientistError


async def _serve(server: uvicorn.Server, listener: socket.socket) -> None:
    loop = asyncio.get_running_loop()

    def disconnected():
        # The parent only holds the pipe open. Quit and crashes both close it.
        loop.remove_reader(0)
        server.should_exit = True
        loop.call_later(5, os._exit, 1)  # Bound shutdown even with a blocked worker.

    loop.add_reader(0, disconnected)
    try:
        task = asyncio.create_task(server.serve(sockets=[listener]))
        while not server.started and not task.done():
            await asyncio.sleep(0.025)
        if server.started and not server.should_exit:
            # A private readiness signal. Never infer ownership by probing port 8000.
            os.write(1, b"R")
        await task
    finally:
        loop.remove_reader(0)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--frontend", type=Path, required=True)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--monitor-runs", action="store_true")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--repo", type=Path)
    source.add_argument("--repos", type=Path)
    args = parser.parse_args()

    if not (args.frontend / "index.html").is_file():
        return 20
    try:
        repos = args.repo if args.repo else _configured_paths(args.repos)
        app = create_app(repos, static_dir=args.frontend, monitor_runs=args.monitor_runs)
    except (ScientistError, OSError, ValueError):
        return 21
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            listener.bind(("127.0.0.1", args.port))
            listener.listen()
        except OSError:
            return 22
        config = uvicorn.Config(
            app, access_log=False, log_level="warning", timeout_graceful_shutdown=3
        )
        asyncio.run(_serve(uvicorn.Server(config), listener))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
