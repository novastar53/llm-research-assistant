"""Local agent ownership. No server process, PID lookup or heartbeat is required."""

import errno
import fcntl
import os
import shutil
import stat
from pathlib import Path
from typing import NoReturn

from .errors import InvalidArgumentError, ScientistError
from .session_store import Session, SessionStore


class SessionConflict(ScientistError):
    code = "session_conflict"


def _try_lock(fd: int, mode: int) -> bool:
    try:
        fcntl.lockf(fd, mode | fcntl.LOCK_NB)
    except OSError as exc:
        if exc.errno in (errno.EAGAIN, errno.EACCES):
            return False
        raise
    return True


def _open(folder: Path, *, create: bool) -> int:
    flags = os.O_RDWR | os.O_CREAT if create else os.O_RDONLY
    fd = os.open(folder / "agent.lock", flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        os.close(fd)
        raise InvalidArgumentError("invalid agent lock")
    return fd


def ownership(store: SessionStore, item: Session) -> dict:
    try:
        return _probe(store, item)
    except (InvalidArgumentError, OSError):
        # A damaged lock cannot hide healthy sessions or authorize a takeover.
        return {"state": "unknown"}


def _probe(store: SessionStore, item: Session) -> dict:
    """Call under the store lock so probes cannot race acquisition or removal."""
    try:
        fd = _open(store.root / item.id, create=False)
    except FileNotFoundError:
        return {"state": "detached"}
    try:
        if _try_lock(fd, fcntl.LOCK_SH):
            return {"state": "detached"}
        # A stale label is never proof of liveness.
        name = os.read(fd, 16)
        return {
            "state": "attached",
            "agent": name.decode() if name in (b"codex", b"claude") else None,
        }
    finally:
        os.close(fd)


def require_detached(store: SessionStore, item: Session) -> None:
    state = ownership(store, item)["state"]
    if state == "unknown":
        raise SessionConflict("Cannot verify agent ownership. Check session storage.")
    if state == "attached":
        raise SessionConflict("An agent is attached. Exit that agent first.")


def launch(
    store: SessionStore,
    item: Session,
    agent: str,
    arguments: list[str],
    *,
    config: Path | None = None,
) -> NoReturn:
    """Become the foreground CLI with the session lock bound to this process."""
    if os.environ.get("SCIENTIST_OWNER_SESSION"):
        raise SessionConflict("Start another agent in a separate terminal.")
    repo = Path(item.directory)
    if Path.cwd() != repo or not (repo / ".git").exists():
        raise InvalidArgumentError("start the agent from the saved repository root")
    name = Path(agent).name
    if name not in ("codex", "claude") or (agent != name and not Path(agent).is_absolute()):
        raise InvalidArgumentError("choose codex or claude")
    # Ignore relative and repository-local PATH entries, including interpreter lookups.
    search = os.pathsep.join(
        str(path)
        for path in map(Path, os.get_exec_path())
        if path.is_absolute() and not path.resolve().is_relative_to(repo)
    )
    exe = shutil.which(agent, path=search)
    if not exe or Path(exe).resolve().is_relative_to(repo):
        raise InvalidArgumentError(
            f"cannot find a trusted {name} executable outside the repository"
        )
    env = dict(os.environ, PATH=search, SCIENTIST_SESSION=item.id, SCIENTIST_OWNER_SESSION=item.id)
    if config is not None:
        # Keep symlink-relative TOML entries anchored at the same directory.
        env["SCIENTIST_REPOS"] = str(config.expanduser().absolute())
    fd = None
    try:
        with store.locked(), store.workspace_guard(item.id):
            if store.read(item.id) != item:
                raise SessionConflict("Session changed during launch. Try again.")
            fd = _open(store.root / item.id, create=True)
            if not _try_lock(fd, fcntl.LOCK_EX):
                raise SessionConflict("An agent is attached. Exit that agent first.")
            os.ftruncate(fd, 0)
            os.write(fd, name.encode())
            # POSIX record locks survive exec but aren't inherited by forked workers.
            os.set_inheritable(fd, True)
        os.execve(exe, [exe, *arguments], env)
    except OSError as exc:
        raise InvalidArgumentError(f"cannot launch {name}: {exc.strerror}") from exc
    finally:
        if fd is not None:
            os.close(fd)
