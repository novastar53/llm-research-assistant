"""Private child process for the macOS window. Its stdin is the app's lifetime pipe."""

import argparse
import asyncio
import json
import os
import socket
import threading
from pathlib import Path

import uvicorn

from .api import create_app
from .cli import _configured_paths
from .desktop_watch import RunWatch
from .errors import ScientistError
from .monitor import RunCaches


async def _serve(
    server: uvicorn.Server,
    listener: socket.socket,
    watch: RunWatch | None = None,
    repositories: dict[str, Path] | None = None,
) -> None:
    stop = threading.Event()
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
            if repositories is not None:
                # Pass the actual startup mapping to the owning window only, before activity.
                print(
                    json.dumps({key: str(path) for key, path in repositories.items()}), flush=True
                )
            if watch:
                threading.Thread(target=watch.run, args=(stop,), daemon=True).start()
        await task
    finally:
        stop.set()
        loop.remove_reader(0)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--frontend", type=Path, required=True)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--monitor-runs", action="store_true")
    parser.add_argument("--watch-runs", action="store_true")
    parser.add_argument("--send-repositories", action="store_true")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--repo", type=Path)
    source.add_argument("--repos", type=Path)
    args = parser.parse_args()

    if args.watch_runs and not args.monitor_runs:
        parser.error("--watch-runs requires --monitor-runs")
    if not (args.frontend / "index.html").is_file():
        return 20
    try:
        repos = args.repo.resolve() if args.repo else _configured_paths(args.repos)
        paths = repos if isinstance(repos, dict) else {"": repos}
        caches = RunCaches(limit=max(4, len(paths)) if args.watch_runs else 4)
        watch = RunWatch(paths, caches) if args.watch_runs else None
        app = create_app(
            repos, static_dir=args.frontend, monitor_runs=args.monitor_runs, run_caches=caches
        )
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
        asyncio.run(
            _serve(
                uvicorn.Server(config), listener, watch, paths if args.send_repositories else None
            )
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
