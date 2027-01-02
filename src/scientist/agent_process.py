"""Identify the nearest independent local CLI across separate shell invocations."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from contextlib import suppress
from pathlib import Path
from typing import NamedTuple

from .errors import InvalidArgumentError
from .session_files import session_root

DESKTOP_ID = r"[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}"


class DesktopAgent(NamedTuple):
    thread: str

    @property
    def name(self) -> str:
        return "codex"

    @property
    def marker(self) -> Path:
        return session_root() / f".adopt-desktop-{self.thread}"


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


def _ps(pid: int, *fields: str) -> str:
    # Never log or persist command lines. Use a stable time zone for lstart.
    return subprocess.check_output(
        [
            "/bin/ps",
            "-ww",
            "-p",
            str(pid),
            *[arg for field in fields for arg in ("-o", field + "=")],
        ],
        env={"LC_ALL": "C", "TZ": "UTC0"},
        stderr=subprocess.DEVNULL,
        timeout=3,
        text=True,
    ).strip()


def _identity(pid: int) -> tuple[int, str, str | None]:
    if sys.platform == "darwin":
        uid, parent, state, *fields = _ps(pid, "uid", "ppid", "state", "lstart", "comm").split(
            maxsplit=8
        )
        if int(uid) != os.getuid():
            raise PermissionError
        if state.startswith("Z"):
            raise ProcessLookupError
        return int(parent), "".join(fields[:5]).replace(":", ""), fields[5]
    if sys.platform != "linux":
        raise InvalidArgumentError("session adopt requires macOS or Linux")
    folder = Path("/proc") / str(pid)
    if folder.stat().st_uid != os.getuid():
        raise PermissionError
    fields = (folder / "stat").read_bytes().rsplit(b") ", 1)[1].split()
    if fields[0] == b"Z":
        raise ProcessLookupError
    return int(fields[1]), fields[19].decode(), None


def original_agent_alive(agent: Agent) -> bool:
    """After watcher loss only a verified exit or recycled PID permits takeover."""
    try:
        _, start, _ = _identity(agent.pid)
    except ProcessLookupError:
        return False
    except (OSError, ValueError, IndexError, OverflowError, subprocess.SubprocessError) as exc:
        # ps and /proc may also fail for a live but inaccessible process.
        try:
            os.kill(agent.pid, 0)
        except ProcessLookupError:
            return False
        except (OSError, OverflowError):
            pass
        raise InvalidArgumentError("Cannot verify adopted agent process.") from exc
    return start == agent.start


def discard_exited_marker(agent: Agent, key: str, token: bytes) -> None:
    """After a lost watcher, retire only this exact session's private hint."""
    with suppress(OSError, ValueError, TypeError, KeyError):
        data = json.loads(agent.marker.read_bytes())
        if data["id"] == key and data["token"] == token.decode():
            agent.marker.unlink()


def _versioned_launcher(executable: str, invocation: str) -> str | None:
    # Native CLIs can be installed as e.g. claude -> versions/2.1.0.
    # Verify the actual executable, never accept an argv label alone.
    match = re.match(r"(?:(/.*?/))?(codex|claude)(?: |$)", invocation)
    if not match:
        return None
    directory, name = match.groups()
    launcher = Path(directory) / name if directory else shutil.which(name)
    if launcher and Path(launcher).is_absolute() and os.path.samefile(launcher, executable):
        return name
    return None


def _process(pid: int) -> tuple[int, str, str, str]:
    parent, start, executable = _identity(pid)
    folder = Path("/proc") / str(pid)
    if executable is None:
        try:
            executable = str((folder / "exe").readlink())
        except PermissionError:
            # Hardened CLIs can hide /proc/PID/exe from their own children.
            executable = (folder / "comm").read_text().strip()
    name = _executable(executable)
    args = ""
    versioned = re.fullmatch(r"v?[0-9]+(?:\.[0-9]+){2}(?:[-+][\w.-]+)?", name)
    if name in ("codex", "claude") or versioned:
        if sys.platform == "darwin":
            invocation = args = _ps(pid, "args")
        else:
            command = (folder / "cmdline").read_bytes()
            invocation = os.fsdecode(command.partition(b"\0")[0])
            args = os.fsdecode(command.replace(b"\0", b" "))
        if versioned:
            name = _versioned_launcher(executable, invocation) or name
    return parent, start, name, args


def _desktop_agent() -> DesktopAgent | None:
    # Codex labels correlate commands, but are not authentication credentials.
    # Restrict adoption to root conversations under a recognized local server.
    thread = os.environ.get("CODEX_THREAD_ID", "")
    session = os.environ.get("CODEX_SESSION_ID", "")
    if thread == session and re.fullmatch(DESKTOP_ID, thread):
        return DesktopAgent(thread)
    return None


def current_agent() -> Agent | DesktopAgent | None:
    pid = os.getppid()
    executor_seen = False
    try:
        for _ in range(64):
            if pid <= 1:
                return _desktop_agent() if executor_seen else None
            parent, start, name, args = _process(pid)
            if name == "codex-exec-server" or (
                name == "codex" and re.search(r"(?:^|\s)exec-server(?:\s|$)", args)
            ):
                # Executors also serve foreground CLIs. Keep walking to
                # discover a dedicated agent or a shared app server.
                executor_seen = True
            elif name in ("codex", "claude"):
                if name == "codex" and re.search(r"(?:^|\s)app-server(?:\s|$)", args):
                    return _desktop_agent()
                # A shared server is not the lifetime of one conversation.
                if re.search(r"(?:^|\s)(?:app-server|mcp-server)(?:\s|$)", args):
                    return None
                if "codex-linux-sandbox" not in args.split(" ", 1)[0]:
                    return Agent(name, pid, start)
            pid = parent
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return None
    return None


def binding(store, agent: Agent | DesktopAgent, *, recover=False) -> dict[str, str]:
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
        if recover and not os.path.lexists(store.root / key):
            # Older clients could close the session after a lost watcher.
            agent.marker.unlink(missing_ok=True)
            return {}
        item = store.read(key)
        record = _probe(store, item)
        if isinstance(agent, DesktopAgent) and record is not None:
            from .session_owner import desktop_record

            desktop = desktop_record(store, item)
            if desktop != (token, agent.thread):
                # Detachment removes the reservation before deleting its
                # hint. An interrupted cleanup can leave the hint pointing
                # at a session that another agent has since adopted. Only
                # explicit adoption can discard this superseded hint.
                # A record for the same conversation with another token is
                # inconsistent; preserve it for investigation.
                if recover and (desktop is None or desktop[1] != agent.thread):
                    agent.marker.unlink(missing_ok=True)
                    return {}
                raise SessionConflict("Desktop conversation no longer owns this session.")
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
        SCIENTIST_WORKSPACE_MODE="repository" if item.scope == "repository" else "branch",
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
