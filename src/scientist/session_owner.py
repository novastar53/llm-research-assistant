"""Local agent ownership with process verification for lost adoption watchers."""

import errno
import fcntl
import os
import re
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
        unlocked = _try_lock(fd, fcntl.LOCK_SH)
        label, _, rest = os.read(fd, 256).partition(b"\n")
        token, _, identity = rest.partition(b"\n")
        if identity.startswith(b"desktop:"):
            from .agent_process import DESKTOP_ID

            if (
                label != b"codex"
                or not re.fullmatch(b"[a-f0-9]{32}", token)
                or not re.fullmatch(DESKTOP_ID.encode(), identity[len(b"desktop:") :])
            ):
                raise InvalidArgumentError("Cannot verify desktop ownership.")
            # A desktop conversation can be idle with no dedicated OS process.
            # This persistent reservation is released explicitly.
            return label + b"\n" + token
        if not identity:
            # Managed launches and older launchers rely on the kernel lock.
            return None if unlocked else label + b"\n" + token
        if unlocked:
            from .agent_process import Agent, discard_exited_marker, original_agent_alive

            match = re.fullmatch(rb"([1-9][0-9]{0,9}):([A-Za-z0-9]{1,64})", identity)
            if (
                not match
                or label not in (b"codex", b"claude")
                or not re.fullmatch(b"[a-f0-9]{32}", token)
            ):
                raise InvalidArgumentError("Cannot verify adopted agent identity.")
            agent = Agent(label.decode(), int(match[1]), match[2].decode())
            if not original_agent_alive(agent):
                discard_exited_marker(agent, item.id, token)
                return None
        return label + b"\n" + token
    finally:
        os.close(fd)


def desktop_record(store: SessionStore, item: Session) -> tuple[str, str] | None:
    """Read a verified desktop record while holding the store lock."""
    from .agent_process import DESKTOP_ID

    try:
        fd = _open(store.root / item.id, create=False)
    except FileNotFoundError:
        return None
    try:
        raw = os.read(fd, 256)
    finally:
        os.close(fd)
    match = re.fullmatch(rb"codex\n([a-f0-9]{32})\ndesktop:(" + DESKTOP_ID.encode() + rb")", raw)
    return (match[1].decode(), match[2].decode()) if match else None


def require_detached(store: SessionStore, item: Session) -> None:
    state = ownership(store, item)["state"]
    if state == "unknown":
        raise SessionConflict("Cannot verify agent ownership. Check session storage.")
    if state == "attached":
        raise SessionConflict(
            "An agent is attached. Exit that agent first, or detach its desktop conversation."
        )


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


def workspace_warning(
    store: SessionStore, item: Session, repo: Path, *, sessions: list[Session] | None = None
) -> str | None:
    """Use the same ownership rules for launches and read-only dashboard scans."""
    try:
        info = repo.stat()
        identity = info.st_dev, info.st_ino
        if sessions is None:
            sessions = store.list(strict=True)
        for other in sessions:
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
            own = item.existing_workspace
            if owner != item.id and not (
                own
                and own.storage == "session"
                and own.path == str(repo)
                and own.directory_id == identity
            ):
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
    workspace: str = "repository",
    experiment: str | None = None,
) -> NoReturn:
    """Become the foreground CLI with the session lock bound to this process."""
    from .workspaces import launch_workspace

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
    original = None
    try:
        with launch_workspace(store, item, config, workspace, experiment) as checkout:
            if store.read(item.id) != item:
                raise SessionConflict("Session changed during launch. Try again.")
            target = Path(checkout["path"]) if checkout else repo
            if checkout:
                # The worktree can be outside the original repository. Never
                # source an agent binary or its runtime from either checkout.
                env["PATH"] = os.pathsep.join(
                    p
                    for p in search.split(os.pathsep)
                    if p and not Path(p).resolve().is_relative_to(target)
                )
                if Path(exe).resolve().is_relative_to(target):
                    raise InvalidArgumentError("agent executable is inside the selected worktree")
                claim = item.existing_workspace
                original = os.open(".", os.O_RDONLY | os.O_DIRECTORY)
                os.chdir(target)
                here = os.stat(".")
                if (
                    Path.cwd() != target
                    or not claim
                    or claim.directory_id != (here.st_dev, here.st_ino)
                ):
                    raise SessionConflict("workspace moved during launch")
                env["PWD"] = str(target)
            env["SCIENTIST_WORKSPACE_MODE"] = (
                "snapshot"
                if checkout and checkout["detached"]
                else "branch"
                if checkout
                else "review"
                if workspace == "review"
                else "repository"
            )
            # A competing adoption can finish (and lose its watcher) after
            # the initial CLI check but before this final lock handoff.
            require_detached(store, item)
            fd = _open(store.root / item.id, create=True)
            if not _try_lock(fd, fcntl.LOCK_EX):
                raise SessionConflict("An agent is attached. Exit that agent first.")
            warning = workspace_warning(store, item, target)
            if workspace == "review":
                warning = warning or "review only, no worktree reserved"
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
        if checkout:
            label = checkout["branch"] or "detached snapshot"
            print(
                f"Workspace: {target} ({label} @ {checkout['commit'][:12]})",
                file=sys.stderr,
                flush=True,
            )
        os.execve(exe, [exe, *arguments], env)
    except OSError as exc:
        raise InvalidArgumentError(f"cannot launch {name}: {exc.strerror}") from exc
    finally:
        if fd is not None:
            os.close(fd)
        if original is not None:
            try:
                os.fchdir(original)
            finally:
                os.close(original)
