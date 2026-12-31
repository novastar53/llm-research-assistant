"""Identify the nearest independent local CLI across separate shell invocations."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple

from .errors import InvalidArgumentError
from .session_files import session_root


class Agent(NamedTuple):
    name: str
    pid: int
    start: str

    @property
    def marker(self) -> Path:
        return session_root() / f".adopt-{self.pid}-{self.start}"


def _executable(path: str) -> str:
    name = Path(path).name
    if re.fullmatch(r"codex-(aarch64|x86_64)-(apple-darwin|unknown-linux-(musl|gnu))", name):
        return "codex"
    return name


def _process(pid: int) -> tuple[int, str, str, str]:
    if sys.platform == "darwin":
        # Only inspect our own ancestry. Never log or persist command lines.
        def ps(*fields: str) -> str:
            return subprocess.check_output(
                [
                    "/bin/ps",
                    "-ww",
                    "-p",
                    str(pid),
                    *[arg for field in fields for arg in ("-o", field + "=")],
                ],
                env={"LC_ALL": "C"},
                stderr=subprocess.DEVNULL,
                timeout=3,
                text=True,
            ).strip()

        uid, parent, *fields = ps("uid", "ppid", "lstart", "comm").split(maxsplit=7)
        if int(uid) != os.getuid():
            raise PermissionError
        name = _executable(fields[5])
        args = ps("args") if name in ("codex", "claude") else ""
        return int(parent), "".join(fields[:5]).replace(":", ""), name, args
    if sys.platform != "linux":
        raise InvalidArgumentError("session adopt requires macOS or Linux")
    folder = Path("/proc") / str(pid)
    if folder.stat().st_uid != os.getuid():
        raise PermissionError
    fields = (folder / "stat").read_bytes().rsplit(b") ", 1)[1].split()
    try:
        name = _executable(str((folder / "exe").readlink()))
    except PermissionError:
        # Hardened CLIs can hide /proc/PID/exe from their own children.
        name = (folder / "comm").read_text().strip()
    args = ""
    if name in ("codex", "claude"):
        args = os.fsdecode((folder / "cmdline").read_bytes().replace(b"\0", b" "))
    return int(fields[1]), fields[19].decode(), name, args


def current_agent() -> Agent | None:
    pid = os.getppid()
    try:
        for _ in range(64):
            if pid <= 1:
                break
            parent, start, name, args = _process(pid)
            if name in ("codex", "claude"):
                # A shared server is not the lifetime of one conversation.
                if re.search(r"(?:^|\s)(?:app-server|mcp-server)(?:\s|$)", args):
                    return None
                if "codex-linux-sandbox" not in args.split(" ", 1)[0]:
                    return Agent(name, pid, start)
            pid = parent
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return None
    return None


def binding(store, agent: Agent, *, recover=False) -> dict[str, str]:
    """Caller holds the store lock. A hint alone never grants ownership."""
    from .session_owner import SessionConflict, _probe

    try:
        data = json.loads(agent.marker.read_bytes())
        key, token, config = data["id"], data["token"], data["config"]
        if not re.fullmatch("[a-f0-9]{32}", key) or not re.fullmatch("[a-f0-9]{32}", token):
            raise ValueError
        if config is not None and (
            not isinstance(config, str) or not Path(config).is_absolute() or "\x00" in config
        ):
            raise ValueError
        record = _probe(store, store.read(key))
    except FileNotFoundError:
        return {}
    except (ValueError, KeyError, TypeError) as exc:
        raise SessionConflict("Cannot verify adopted agent binding.") from exc
    if record != f"{agent.name}\n{token}".encode():
        if recover and record is None:
            agent.marker.unlink(missing_ok=True)
            return {}
        raise SessionConflict("Adopted agent lost its lock. Run session adopt again.")
    if os.environ.get("SCIENTIST_SESSION", key) != key:
        raise SessionConflict("This agent is already bound to a different research session.")
    env = dict(
        SCIENTIST_SESSION=key,
        SCIENTIST_OWNER_SESSION=key,
        SCIENTIST_ATTACHMENT_ID=token,
        SCIENTIST_WORKSPACE_MODE="branch",
    )
    if config:
        env["SCIENTIST_REPOS"] = config
    return env


def adopted_environment() -> dict[str, str]:
    """Only the original agent's descendants may use its private attachment."""
    if os.environ.get("SCIENTIST_OWNER_SESSION") or not any(session_root().glob(".adopt-*")):
        return {}
    agent = current_agent()
    if not agent or not agent.marker.exists():
        return {}
    from .session_store import SessionStore

    store = SessionStore()
    with store.locked():
        return binding(store, agent)
