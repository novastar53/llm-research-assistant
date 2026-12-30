"""Local agent ownership. No server process, PID lookup or heartbeat is required."""

import errno
import fcntl
import os
import secrets
import shutil
import stat
import sys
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
        record = _probe(store, item)
    except (InvalidArgumentError, OSError):
        # A damaged lock cannot hide healthy sessions or authorize a takeover.
        return {"state": "unknown"}
    if record is None:
        return {"state": "detached"}
    # Older launchers wrote only the name. Keep private attachment IDs out of the API.
    name = record.partition(b"\n")[0]
    return {
        "state": "attached",
        "agent": name.decode() if name in (b"codex", b"claude") else None,
    }


def _probe(store: SessionStore, item: Session) -> bytes | None:
    """Call under the store lock so probes cannot race acquisition or removal."""
    try:
        fd = _open(store.root / item.id, create=False)
    except FileNotFoundError:
        return None
    try:
        if _try_lock(fd, fcntl.LOCK_SH):
            return None
        # A stale label is never proof of liveness.
        return os.read(fd, 64)
    finally:
        os.close(fd)


def require_detached(store: SessionStore, item: Session) -> None:
    state = ownership(store, item)["state"]
    if state == "unknown":
        raise SessionConflict("Cannot verify agent ownership. Check session storage.")
    if state == "attached":
        raise SessionConflict("An agent is attached. Exit that agent first.")


def require_workspace_access(store: SessionStore, item: Session) -> None:
    """Under the store lock, admit a detached caller or the current attachment."""
    owner = os.environ.get("SCIENTIST_OWNER_SESSION")
    attachment = os.environ.get("SCIENTIST_ATTACHMENT_ID")
    if owner is None and attachment is None:
        require_detached(store, item)
        return
    record = _probe(store, item)
    name, _, current = (record or b"").partition(b"\n")
    if (
        owner != item.id
        or not attachment
        or name not in (b"codex", b"claude")
        or len(current) != 32
        or current != os.fsencode(attachment)
    ):
        raise SessionConflict("No matching live agent attachment. Reattach to this session.")


def _workspace_warning(store: SessionStore, item: Session, repo: Path) -> str | None:
    try:
        info = repo.stat()
        identity = info.st_dev, info.st_ino
        for other in store.list(strict=True):
            claim = other.existing_workspace
            if (
                other.id != item.id
                and claim
                and (claim.matches(repo, identity) or repo.is_relative_to(claim.path))
            ):
                return f"checkout claimed by another session ({other.id})"
        root = store.root.parent.resolve() / "workspaces"
        if repo.is_relative_to(root) and repo != root:
            owner = repo.relative_to(root).parts[0]
            if owner != item.id:
                return "checkout inside another session's workspace storage"
    except (InvalidArgumentError, OSError):
        return "cannot verify workspace ownership"
    return None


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
    env.pop("SCIENTIST_WORKSPACE_CONFLICT", None)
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
            warning = _workspace_warning(store, item, repo)
            if warning:
                env["SCIENTIST_WORKSPACE_CONFLICT"] = "1"
                print(
                    f"Warning: {warning}. Treat this checkout as read-only.",
                    file=sys.stderr,
                    flush=True,
                )
            # A child may outlive its agent and retain the original environment.
            attachment = secrets.token_hex(16)
            env["SCIENTIST_ATTACHMENT_ID"] = attachment
            os.ftruncate(fd, 0)
            os.write(fd, f"{name}\n{attachment}".encode())
            # POSIX record locks survive exec but aren't inherited by forked workers.
            os.set_inheritable(fd, True)
        os.execve(exe, [exe, *arguments], env)
    except OSError as exc:
        raise InvalidArgumentError(f"cannot launch {name}: {exc.strerror}") from exc
    finally:
        if fd is not None:
            os.close(fd)
