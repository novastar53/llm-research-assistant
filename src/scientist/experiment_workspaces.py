"""Prepare isolated child sessions for an explicit experiment creation request."""

from __future__ import annotations

import os
import secrets
from collections.abc import Callable
from contextlib import ExitStack, nullcontext
from pathlib import Path
from typing import Any

from .errors import InvalidArgumentError, ScientistError
from .git import Git, resolve_git_dir
from .models import Experiment, NewExperiment
from .repository import ResearchRepository
from .session_owner import SessionConflict, require_detached, require_workspace_access
from .session_store import MAX_SESSIONS, Research, Session, SessionStore
from .workspaces import (
    _add_checkout,
    _branch_claims,
    _check_branch,
    _identity,
    _inspect_session,
    _inventory,
    _repository_guard,
    _save_managed_claim,
    _storage,
    _verified_repo,
)


def _binding(
    path: Path, alias: str | None, paths: dict[str, Path], source: Session | None
) -> tuple[ResearchRepository, str | None]:
    if source:
        # An attached agent normally runs in a linked checkout. Its children
        # must still be visible under the original Explorer repository.
        if alias is not None and alias != source.alias:
            raise SessionConflict("Choose the current session's repository.")
        if source.alias and paths.get(source.alias) != Path(source.directory):
            raise SessionConflict("Saved repository alias changed. Verify scientist repos.")
        if not (
            source.git_directory_id
            or source.research.experiments
            or source.research.pinned_excerpts
        ):
            raise SessionConflict("Update the session to verify the original repository first.")
        claim = source.existing_workspace
        if path != Path(source.directory) and not (
            claim and str(path) == claim.path and _identity(path) == claim.directory_id
        ):
            raise SessionConflict("Start at the session repository or its assigned workspace.")
        return _verified_repo(source), source.alias
    return ResearchRepository(path, use_replace_refs=False), alias


def _check_access(store: SessionStore, source: Session | None):
    if source:
        if not source.same_workspace_context(store.read(source.id)):
            raise SessionConflict("Source session changed. Check its context before continuing.")
        require_workspace_access(store, source)


def _capacity(store: SessionStore, roots: dict[str | None, Path], count: int):
    active = sum(roots.get(item.alias) == Path(item.directory) for item in store.list(strict=True))
    if active + count > MAX_SESSIONS:
        raise InvalidArgumentError("Close unused research sessions before creating workspaces.")


def _prepare(
    store: SessionStore,
    source: Session | None,
    repo: ResearchRepository,
    git: Git,
    alias: str | None,
    roots: dict[str | None, Path],
    root: Path,
    experiment: Experiment,
) -> dict[str, Any]:
    name = experiment.manifest.id
    item = Session(
        version=1,
        id=secrets.token_hex(16),
        name=name,
        alias=alias,
        directory=str(repo.path),
        git_directory_id=repo.git_directory_id,
        research=Research.model_validate(
            {"experiments": [{"id": name, "commit": experiment.commit}], "focus": name}
        ),
    )
    path = root / item.id
    row = experiment.model_dump(mode="json")
    try:
        with ExitStack() as guards:
            # Reserve a recoverable session before checkout. Prevent attach and
            # close from observing the gap between reservation and claim.
            with store.locked():
                _check_access(store, source)
                _capacity(store, roots, 1)
                _check_branch(
                    git, _inventory(git, root), store.list(strict=True), item, experiment.branch
                )
                if os.path.lexists(path):
                    raise SessionConflict("Workspace path already exists. Inspect Git worktrees.")
                store.save(item, create=True)
                row["session_id"] = item.id
                guards.enter_context(store.workspace_guard(item.id))
            if repo.resolve_revision(name) != experiment.commit:
                raise SessionConflict("New branch advanced before checkout. Inspect its history.")
            current = _add_checkout(git, path, experiment.branch, experiment.commit)
            with store.locked():
                _check_access(store, source)
                require_detached(store, item)
                _check_branch(
                    git, _inventory(git, root), store.list(strict=True), item, experiment.branch
                )
                _save_managed_claim(store, item, path, current)
            row["workspace"] = {**current, "created": True, "session_id": item.id}
    except (OSError, ScientistError) as exc:
        # Published branches can already have new commits. Never roll back
        # refs or remove a partial checkout, including on a split.
        row["workspace_error"] = str(exc)
    return row


def publish_with_workspaces(
    path: Path,
    alias: str | None,
    paths: dict[str, Path],
    source_id: str | None,
    specs: list[NewExperiment],
    publish: Callable[[ResearchRepository], list[Experiment]],
) -> list[dict[str, Any]]:
    if (
        os.environ.get("SCIENTIST_WORKSPACE_CONFLICT")
        or os.environ.get("SCIENTIST_WORKSPACE_MODE") == "review"
    ):
        raise SessionConflict("Review mode cannot prepare new workspaces.")
    if not source_id and "SCIENTIST_ATTACHMENT_ID" in os.environ:
        raise SessionConflict("Cannot verify the source agent attachment.")
    store = SessionStore()
    root = _storage(store)
    try:
        source = store.read(source_id) if source_id else None
        path = path.resolve()
        repo, alias = _binding(path, alias, paths, source)
        if not (repo.path / ".git").exists() or repo.path.is_relative_to(root):
            raise InvalidArgumentError("Use the original research repository root or @ALIAS.")
        roots = dict(paths) if alias else {None: repo.path}
        git = Git(resolve_git_dir(repo.path), use_replace_refs=False)
        guard = store.workspace_guard(source.id) if source else nullcontext()
        with _repository_guard(git), guard:
            if _identity(git.git_dir) != repo.git_directory_id:
                raise SessionConflict("Repository changed. Verify the checkout.")
            rows = _inventory(git, root)
            if any(root.is_relative_to(r["path"]) for r in rows):
                raise InvalidArgumentError("workspace storage must be outside existing checkouts")
            # Git may already have checked out an unborn branch with no ref.
            targets = {f"experiments/{spec.id}" for spec in specs}
            if any(r["branch"] in targets for r in rows):
                raise SessionConflict("Target branch already exists in a Git checkout.")
            root.mkdir(mode=0o700, parents=True, exist_ok=True)
            # Resolve HEAD and other checkout-local refs as the unflagged command
            # would. Save child sessions against the original Explorer root.
            caller = repo
            if source and path != repo.path:
                _inspect_session(store, source, git, root / source.id, rows)
                caller = ResearchRepository(path, use_replace_refs=False)
            with store.locked():
                _check_access(store, source)
                _capacity(store, roots, len(specs))
                claims = _branch_claims(git, rows, store.list(strict=True))
                reserved = sorted(targets & claims.keys())
                if reserved:
                    raise SessionConflict(
                        f"Target branch is reserved by another session: {reserved[0]}"
                    )
            experiments = publish(caller)
            return [
                _prepare(store, source, repo, git, alias, roots, root, experiment)
                for experiment in experiments
            ]
    except OSError as exc:
        raise InvalidArgumentError(f"Cannot prepare experiment workspaces: {exc}") from exc
