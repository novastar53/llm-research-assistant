"""Bind an independent foreground agent to its current experiment checkout."""

from __future__ import annotations

import argparse
import json
import os
import secrets
import select
import subprocess
import sys
import tempfile
from contextlib import suppress
from pathlib import Path

from pydantic import ValidationError

from . import adoption_watch
from .agent_process import Agent, DesktopAgent, binding, current_agent
from .errors import InvalidArgumentError
from .experiment_workspaces import _capacity
from .git import Git, resolve_git_dir
from .repository import ResearchRepository
from .session_cli import session_id
from .session_owner import SessionConflict, _open, desktop_record, require_detached
from .session_store import ExistingWorkspace, Research, Session, SessionStore
from .workspaces import (
    _assess,
    _branch_claims,
    _identity,
    _inspect,
    _inventory,
    _managed,
    _owners,
    _repository_guard,
    _storage,
    _verify_directory,
)


def _start_watch(store: SessionStore, agent: Agent, item: Session, config: Path | None):
    """Caller holds the store lock. Hand off only after kernel registration succeeds."""
    fd = _open(store.root / item.id, create=True)
    try:
        proc = subprocess.Popen(
            [
                sys.executable,
                "-I",
                "-S",
                adoption_watch.__file__,
                str(agent.pid),
                str(fd),
                str(agent.marker),
            ],
            cwd="/",
            env={},
            pass_fds=(fd,),
            start_new_session=True,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        published = False
        try:
            if not select.select([proc.stdout], [], [], 5)[0] or proc.stdout.read(1) != b"+":
                raise SessionConflict("Cannot monitor the running agent. Check local permissions.")
            if current_agent() != agent:
                raise SessionConflict("Agent changed during adoption. Retry from the agent.")
            token = secrets.token_hex(16)
            os.ftruncate(fd, 0)
            # Keep a fallback identity in the same inode as the lock. The
            # watcher can be terminated independently of the CLI it tracks.
            record = f"{agent.name}\n{token}\n{agent.pid}:{agent.start}".encode()
            published = True
            if os.write(fd, record) != len(record):
                raise SessionConflict("Cannot save agent identity.")
            data = {
                "id": item.id,
                "token": token,
                "config": str(config.expanduser().absolute()) if config else None,
            }
            marker_fd = os.open(agent.marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(marker_fd, "w") as marker:
                json.dump(data, marker)
            os.write(proc.stdin.fileno(), b"+")
        except BaseException:
            with suppress(ProcessLookupError):
                proc.kill()
            proc.wait()
            if published:
                os.ftruncate(fd, 0)
            agent.marker.unlink(missing_ok=True)
            raise
        finally:
            proc.stdin.close()
            proc.stdout.close()
    finally:
        os.close(fd)


def _start_desktop(store: SessionStore, agent: DesktopAgent, item: Session, config: Path | None):
    """Commit a durable reservation under the same store and workspace locks."""
    token = secrets.token_hex(16)
    data = {
        "id": item.id,
        "token": token,
        "config": str(config.expanduser().absolute()) if config else None,
    }
    # Publish the hint first. A crash before the record is committed leaves
    # only a recoverable hint, never an ownerless persistent reservation.
    marker_temp = temp = None
    published = False
    try:
        with tempfile.NamedTemporaryFile(dir=store.root, delete=False) as marker:
            marker_temp = Path(marker.name)
            marker.write(json.dumps(data).encode())
            marker.flush()
            os.fsync(marker.fileno())
        os.link(marker_temp, agent.marker)  # Atomic, exclusive publication.
        published = True
        with tempfile.NamedTemporaryFile(dir=store.root / item.id, delete=False) as staging:
            temp = Path(staging.name)
            staging.write(f"codex\n{token}\ndesktop:{agent.thread}".encode())
            staging.flush()
            os.fsync(staging.fileno())
        os.replace(temp, store.root / item.id / "agent.lock")
    except BaseException:
        if desktop_record(store, item) != (token, agent.thread):
            if published:
                agent.marker.unlink(missing_ok=True)
            raise
    finally:
        for path in (marker_temp, temp):
            if path is not None:
                path.unlink(missing_ok=True)


def detach_desktop(args: argparse.Namespace) -> dict:
    if args.repo or args.repos:
        raise InvalidArgumentError("A desktop conversation already identifies its repository.")
    agent = current_agent()
    if not isinstance(agent, DesktopAgent):
        raise InvalidArgumentError("Run session detach from the owning Codex desktop conversation.")
    store = SessionStore()
    with store.locked():
        env = binding(store, agent)
        key = env.get("SCIENTIST_SESSION")
        if not key or (args.session is not None and args.session != key):
            raise SessionConflict("This conversation does not own the requested session.")
        item = store.read(key)
        with store.workspace_guard(key):
            if desktop_record(store, item) != (env["SCIENTIST_ATTACHMENT_ID"], agent.thread):
                raise SessionConflict("Desktop ownership changed.")
            # Keep the session, workspace and research pins. Remove only the
            # reservation, so another agent may adopt the same checkout.
            (store.root / key / "agent.lock").unlink()
            agent.marker.unlink(missing_ok=True)
        return {"id": key, "ownership": {"state": "detached"}}


def _check_managed(root: Path, key: str, source: Path, rows: list[dict]) -> None:
    managed = root / key
    if managed != source and (
        os.path.lexists(managed) or any(r["path"] == str(managed) for r in rows)
    ):
        raise SessionConflict("Session already has a managed workspace. Inspect Git worktrees.")


def _existing(store, args, repo, alias, claim, row, root, rows) -> Session | None:
    source = Path(claim.path)
    with store.locked():
        sessions = store.list(strict=True)
        owners = list(_owners(sessions, source, root, claim.directory_id))
        branch_owners = _branch_claims(Git(resolve_git_dir(repo.path)), rows, sessions).get(
            claim.branch, []
        )
        if any(owner not in owners for owner in branch_owners):
            raise SessionConflict("Experiment branch is reserved by another session.")
        if len(owners) > 1 or any(Path(s.directory).is_relative_to(source) for s in sessions):
            raise SessionConflict("Conflicting sessions use this checkout.")
        key = session_id(args) or (owners[0].id if owners else None)
        if not key:
            return None
        if owners and owners[0].id != key:
            raise SessionConflict(f"Workspace already reserved by session {owners[0].id}")
        item = store.read(key)
    if item.directory != str(repo.path) or item.alias != alias:
        raise SessionConflict("Session belongs to a different repository or alias.")
    _verify_directory(item, repo.git_directory_id)
    if item.scope == "repository":
        raise SessionConflict("Use --scope repository from the primary checkout.")
    if args.name is not None and args.name.strip() != item.name:
        raise SessionConflict("Use Sessions to rename an existing session.")
    _check_managed(root, key, source, rows)
    if item.existing_workspace:
        if item.existing_workspace != claim:
            raise SessionConflict("Session already has a different workspace.")
    elif (
        len(item.research.experiments) != 1
        or f"experiments/{item.research.experiments[0].id}" != claim.branch
        or item.research.experiments[0].commit != row["commit"]
    ):
        raise SessionConflict("Session does not match the current experiment and commit.")
    # Resolve saved pins outside the global lock, as for a normal attachment.
    item.research.resolve(repo)
    return item


def _register(args, agent, store, repo, alias, paths, claim, row, root, saved):
    source = Path(claim.path)
    experiment = claim.branch.split("/", 1)[1]
    key = saved.id if saved else None
    with store.locked():
        sessions = store.list(strict=True)
        git = Git(resolve_git_dir(repo.path))
        branch_owners = _branch_claims(git, _inventory(git, root), sessions).get(claim.branch, [])
        if any(owner.id != key for owner in branch_owners):
            raise SessionConflict("Experiment branch is reserved by another session.")
        if any(s.id != key for s in _owners(sessions, source, root, claim.directory_id)) or any(
            Path(s.directory).is_relative_to(source) for s in sessions
        ):
            raise SessionConflict("Checkout ownership changed. Retry adoption.")
        active = binding(store, agent, recover=True).get("SCIENTIST_SESSION")
        if active and active != key:
            raise SessionConflict("This agent is already attached to another session.")
        if saved:
            item = store.read(saved.id)
            if item != saved:
                raise SessionConflict("Session changed. Retry adoption.")
            if not active:
                require_detached(store, item)
        else:
            _capacity(store, paths if alias else {None: repo.path}, 1)
            try:
                item = Session(
                    version=1,
                    id=secrets.token_hex(16),
                    name=args.name.strip() if args.name is not None else experiment,
                    alias=alias,
                    directory=str(repo.path),
                    git_directory_id=repo.git_directory_id,
                    research=Research.model_validate(
                        {
                            "experiments": [{"id": experiment, "commit": row["commit"]}],
                            "focus": experiment,
                        }
                    ),
                )
            except ValidationError as exc:
                raise InvalidArgumentError("Choose a session name of 1 to 80 characters.") from exc
        if _identity(source) != claim.directory_id or source.resolve() != source:
            raise SessionConflict("Checkout changed during adoption. Retry.")
        if not key:
            store.save(item, create=True)
        with store.workspace_guard(item.id):
            try:
                if not item.existing_workspace:
                    store.save_claim(item.id, claim)
                if not active:
                    if isinstance(agent, DesktopAgent):
                        _start_desktop(store, agent, item, args.repos)
                    else:
                        _start_watch(store, agent, item, args.repos)
            except BaseException:
                if not key:
                    store.remove_guarded(item.id)
                elif not item.existing_workspace:
                    (store.root / key / "workspace.json").unlink(missing_ok=True)
                raise
        return {
            **item.info(),
            "created": not key,
            "ownership": {"state": "attached", "agent": agent.name},
            "workspace": {**row, "session_id": item.id, "storage": claim.storage},
        }


def _adopt_repository(args, agent, store, repo, alias, paths, git, root, rows):
    """Reserve this agent identity without claiming or changing any checkout."""
    primary = repo.path
    row = rows[0]
    if args.experiment is not None:
        raise InvalidArgumentError("--experiment is incompatible with --scope repository")
    if (
        not Path.cwd().is_relative_to(primary)
        or resolve_git_dir(Path.cwd()) != git.git_dir
        or row["bare"]
        or row["locked"]
        or row["prunable"]
        or not row["commit"]
        or primary.resolve() != primary
    ):
        raise SessionConflict("Run repository adoption from the verified primary checkout.")
    with store.locked():
        original_binding = binding(store, agent, recover=True)
        active = original_binding.get("SCIENTIST_SESSION")
        requested = session_id(args)
        if active and requested and active != requested:
            raise SessionConflict("This agent is already attached to another session.")
        key = requested or active
        saved = store.read(key) if key else None
        if saved:
            if saved.scope != "repository":
                raise SessionConflict("This is an experiment session; choose a repository session.")
            if saved.directory != str(primary) or saved.alias != alias:
                raise SessionConflict("Session belongs to a different repository or alias.")
            _verify_directory(saved, repo.git_directory_id)
            if args.name is not None and args.name.strip() != saved.name:
                raise SessionConflict("Use Sessions to rename an existing session.")
            if not active:
                require_detached(store, saved)
        else:
            _capacity(store, paths if alias else {None: primary}, 1)
            try:
                saved = Session(
                    version=2,
                    scope="repository",
                    id=secrets.token_hex(16),
                    name=args.name.strip() if args.name is not None else (alias or primary.name),
                    alias=alias,
                    directory=str(primary),
                    git_directory_id=repo.git_directory_id,
                    research=Research(experiments=[]),
                )
            except ValidationError as exc:
                raise InvalidArgumentError("Choose a session name of 1 to 80 characters.") from exc
    # Resolve potentially numerous pins without blocking all other sessions.
    saved.research.resolve(repo)
    with store.locked():
        if binding(store, agent, recover=True) != original_binding:
            raise SessionConflict("Agent binding changed during adoption. Retry.")
        if key:
            if store.read(key) != saved:
                raise SessionConflict("Session changed during adoption. Retry.")
            if not active:
                require_detached(store, saved)
        else:
            _capacity(store, paths if alias else {None: primary}, 1)
        if os.path.lexists(root / saved.id) or any(r["path"] == str(root / saved.id) for r in rows):
            raise SessionConflict("Unexpected workspace for repository session. Inspect worktrees.")
        # Verify the same repository immediately before persisting ownership.
        if (
            _identity(git.git_dir) != repo.git_directory_id
            or resolve_git_dir(Path.cwd()) != git.git_dir
        ):
            raise SessionConflict("Repository changed during adoption. Retry.")
        if not key:
            store.save(saved, create=True)
        with store.workspace_guard(saved.id):
            try:
                if not active:
                    if isinstance(agent, DesktopAgent):
                        _start_desktop(store, agent, saved, args.repos)
                    else:
                        _start_watch(store, agent, saved, args.repos)
            except BaseException:
                if not key:
                    store.remove_guarded(saved.id)
                raise
        return {
            **saved.info(),
            "created": not key,
            "ownership": {"state": "attached", "agent": agent.name},
            "workspaces": [],
            "warning": "Repository scope grants no writable experiment reservation. "
            "Treat the primary checkout as read-only for experiment changes.",
        }


def adopt(args: argparse.Namespace) -> dict:
    from .cli import _configured_paths, _target

    if any(
        k in os.environ
        for k in (
            "SCIENTIST_OWNER_SESSION",
            "SCIENTIST_ATTACHMENT_ID",
            "SCIENTIST_WORKSPACE_CONFLICT",
            "SCIENTIST_WORKSPACE_MODE",
        )
    ):
        raise SessionConflict("This agent already has a managed launch.")
    if args.session and os.environ.get("SCIENTIST_SESSION", args.session) != args.session:
        raise SessionConflict("Existing SCIENTIST_SESSION conflicts with --session.")
    agent = current_agent()
    if not agent:
        raise InvalidArgumentError(
            "Run session adopt inside a local Codex or Claude CLI or a root Codex desktop "
            "conversation with valid thread and session IDs."
        )
    store = SessionStore()
    root = _storage(store)
    if agent.marker.exists() and not args.repos:
        with store.locked():
            config = binding(store, agent, recover=True).get("SCIENTIST_REPOS")
        if config:
            args.repos = Path(config)
    paths = _configured_paths(args.repos)
    try:
        caller = Git(resolve_git_dir("."), use_replace_refs=False)
        with _repository_guard(caller):
            rows = _inventory(caller, root)
            primary = Path(rows[0]["path"])
            if args.repo:
                target, alias = _target(args, paths=paths)
                if Path(target).expanduser().resolve() != primary:
                    raise SessionConflict("Choose the primary repository for this worktree.")
            else:
                matches = [name for name, directory in paths.items() if directory == primary]
                if len(matches) > 1:
                    raise InvalidArgumentError("Multiple aliases match. Specify --repo @ALIAS.")
                alias = matches[0] if matches else None
            if (
                primary.is_relative_to(root)
                or root.is_relative_to(primary)
                or not (primary / ".git").is_dir()
            ):
                raise SessionConflict(
                    "Choose a regular primary repository outside workspace storage."
                )
            repo = ResearchRepository(primary, use_replace_refs=False)
            git = Git(resolve_git_dir(primary), use_replace_refs=False)
            if getattr(args, "scope", "experiment") == "repository":
                return _adopt_repository(args, agent, store, repo, alias, paths, git, root, rows)
            cwd = Path.cwd()
            row = next(
                (r for r in rows if cwd.is_relative_to(r["path"]) and not r["primary"]), None
            )
            if not row:
                raise SessionConflict(
                    "Run from a linked experiment worktree, outside the primary checkout."
                )
            path = Path(row["path"])
            claim_id = _identity(path)
            check = _assess(git, row, rows, root, set(), in_place=True)
            if check["blocked"]:
                raise SessionConflict(check["blocked"])
            if resolve_git_dir(path) != caller.git_dir:
                raise SessionConflict("Current Git directory does not match this worktree.")
            experiment = row["branch"].split("/", 1)[1]
            if args.experiment is not None and args.experiment != experiment:
                raise SessionConflict("Current checkout is on a different experiment branch.")
            if repo.resolve_revision(experiment) != row["commit"]:
                raise SessionConflict("Experiment advanced. Check the worktree and retry.")
            claim = ExistingWorkspace(
                path=str(path),
                branch=row["branch"],
                directory_id=claim_id,
                storage="session" if _managed(path, root) else "existing",
            )
            saved = _existing(store, args, repo, alias, claim, row, root, rows)
            result = _inspect(git, path, rows)
            fresh = _inventory(git, root)
            if saved:
                _check_managed(root, saved.id, path, fresh)
            candidate = next((entry for entry in fresh if entry == row), None)
            if (
                candidate is None
                or _identity(git.git_dir) != repo.git_directory_id
                or _assess(git, candidate, fresh, root, set(), in_place=True)["blocked"]
                or not Path.cwd().is_relative_to(path)
            ):
                raise SessionConflict("Checkout changed during adoption. Retry.")
            return _register(args, agent, store, repo, alias, paths, claim, result, root, saved)
    except OSError as exc:
        raise InvalidArgumentError(f"Cannot adopt this worktree: {exc}") from exc
