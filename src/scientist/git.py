"""Adapter around the native Git CLI.

All commands run with ``subprocess`` argument arrays (never a shell), a
controlled noninteractive environment, and timeouts. Reads never touch the
working tree, index or HEAD; ``GIT_OPTIONAL_LOCKS=0`` keeps Git from even
attempting index locks.
"""

from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Iterator
from io import BytesIO
from pathlib import Path

from .errors import GitError, GitTimeoutError, RepositoryError

DEFAULT_TIMEOUT_SECONDS = 30.0
TreeEntry = tuple[str, str, str, int]
_OID = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
_BATCH_BYTES = 1024 * 1024

_SAFE_ENV = {
    **os.environ,
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_OPTIONAL_LOCKS": "0",
    # The repository adapter is local-only. Even cat-file on a missing pin
    # can fetch from a promisor remote in a partial clone. Block transports
    # as a fallback for Git versions without GIT_NO_LAZY_FETCH.
    "GIT_NO_LAZY_FETCH": "1",
    "GIT_ALLOW_PROTOCOL": "",
    "LC_ALL": "C",  # stable, parseable command output
}


def _object_info(fields: list[bytes], width: int) -> tuple[str, str, int]:
    if len(fields) != 3 or not fields[2].isdigit() or len(fields[2]) > 20:
        raise GitError("invalid metadata in Git batch")
    oid, kind, size = (part.decode("ascii", errors="replace") for part in fields)
    if (
        len(oid) != width
        or not _OID.fullmatch(oid)
        or kind not in {"tree", "blob", "commit", "tag"}
    ):
        raise GitError("unexpected object in Git batch")
    return oid, kind, int(size)


def _is_commit(header: list[bytes], expected: str) -> bool:
    if header == [expected.encode(), b"missing"]:
        return False
    oid, kind, _ = _object_info(header, len(expected))
    if oid != expected:
        raise GitError("unexpected commit in Git batch")
    return kind == "commit"


def _tree_target(raw: bytes, path: bytes, width: int) -> tuple[str, str]:
    # Tree records are mode SP filename NUL followed by a fixed-width binary ID.
    start = 0
    while start < len(raw):
        end = raw.find(b"\0", start)
        if end == -1 or end + 1 + width > len(raw):
            break
        mode, _, name = raw[start:end].partition(b" ")
        start = end + 1 + width
        if name == path and mode.isdigit():
            return mode.decode("ascii").zfill(6), raw[end + 1 : start].hex()
    raise GitError("missing or malformed file in Git tree batch")


def resolve_git_dir(path: str | Path) -> Path:
    """Validate that *path* is a Git repository and return its absolute git dir.

    Supports normal working repositories and bare repositories (including
    linked worktrees). Nothing is initialized or modified.
    """
    candidate = Path(path)
    if not candidate.exists():
        raise RepositoryError(f"repository path does not exist: {candidate}")
    proc = subprocess.run(
        ["git", "-C", str(candidate), "rev-parse", "--absolute-git-dir"],
        capture_output=True,
        text=True,
        env=_SAFE_ENV,
        timeout=DEFAULT_TIMEOUT_SECONDS,
    )
    if proc.returncode != 0:
        detail = proc.stderr.strip() or "not a Git repository"
        raise RepositoryError(f"invalid repository at {candidate}: {detail}")
    return Path(proc.stdout.strip())


class Git:
    """Runs read-only Git commands against a fixed repository."""

    def __init__(
        self,
        git_dir: Path,
        *,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        use_replace_refs: bool = True,
    ) -> None:
        self.git_dir = git_dir
        self.timeout = timeout
        self.use_replace_refs = use_replace_refs

    def run(
        self, *args: str, input_bytes: bytes | None = None, extra_env: dict[str, str] | None = None
    ) -> subprocess.CompletedProcess[bytes]:
        """Run ``git --git-dir=<dir> <args>`` and return the completed process.

        Never raises on nonzero exit; callers that expect success should use
        :meth:`run_checked`. Timeout and spawn failures raise typed errors.
        *extra_env* is merged over the safe base environment (used, for
        example, to point ``GIT_INDEX_FILE`` at a temporary index).
        """
        command = ["git", f"--git-dir={self.git_dir}"]
        if not self.use_replace_refs:
            command.append("--no-replace-objects")
        command.extend(args)
        env = {**_SAFE_ENV, **extra_env} if extra_env else _SAFE_ENV
        try:
            return subprocess.run(
                command,
                capture_output=True,
                input=input_bytes,
                env=env,
                timeout=self.timeout,
            )
        except subprocess.TimeoutExpired as exc:
            raise GitTimeoutError(
                f"git command timed out after {self.timeout:.0f}s: {' '.join(args)}",
                command=tuple(command),
            ) from exc
        except OSError as exc:
            raise GitError(f"failed to run git: {exc}", command=tuple(command)) from exc

    def run_checked(
        self, *args: str, input_bytes: bytes | None = None, extra_env: dict[str, str] | None = None
    ) -> bytes:
        proc = self.run(*args, input_bytes=input_bytes, extra_env=extra_env)
        if proc.returncode != 0:
            stderr = proc.stderr.decode("utf-8", errors="replace").strip()
            raise GitError(f"git {' '.join(args)} failed: {stderr}")
        return proc.stdout

    # --- repository facts -------------------------------------------------

    def object_format(self) -> str:
        out = self.run_checked("rev-parse", "--show-object-format").decode().strip()
        if out not in ("sha1", "sha256"):
            raise RepositoryError(f"unsupported repository object format: {out}")
        return out

    def has_any_commit(self) -> bool:
        proc = self.run("rev-list", "--all", "--max-count=1")
        return proc.returncode == 0 and bool(proc.stdout.strip())

    # --- refs and objects -------------------------------------------------

    def history_override_paths(self) -> tuple[Path, ...]:
        """Locate history overrides in the common Git directory, including worktrees."""
        if any(
            k in _SAFE_ENV for k in ("GIT_REPLACE_REF_BASE", "GIT_GRAFT_FILE", "GIT_SHALLOW_FILE")
        ):
            return ()  # An empty set of paths disables reuse.
        raw = self.run_checked("rev-parse", "--git-path", "shallow", "--git-path", "info/grafts")
        paths = tuple(Path(os.fsdecode(line)) for line in raw.splitlines())
        return paths if len(paths) == 2 and all(p.is_absolute() for p in paths) else ()

    def for_each_ref(self, prefix: str, *others: str) -> list[tuple[str, str]]:
        """Return ``(refname, object ID)`` pairs for the given prefixes in one snapshot."""
        out = self.run_checked(
            "for-each-ref", "--format=%(refname) %(objectname)", prefix, *others
        ).decode("utf-8", errors="strict")
        pairs: list[tuple[str, str]] = []
        for line in out.splitlines():
            if not line:
                continue
            refname, _, oid = line.partition(" ")
            pairs.append((refname, oid))
        return pairs

    def ref_oid(self, ref: str) -> str | None:
        """Resolve a full ref to an object ID, or ``None`` if it does not exist."""
        proc = self.run("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
        if proc.returncode != 0:
            return None
        return proc.stdout.decode().strip()

    def cat_file_type(self, oid: str) -> str | None:
        """Return the object type (``commit``/``tree``/``blob``/``tag``) or None."""
        proc = self.run("cat-file", "-t", oid)
        if proc.returncode != 0:
            return None
        return proc.stdout.decode().strip()

    def cat_file_bytes(self, kind: str, oid: str) -> bytes:
        return self.run_checked("cat-file", kind, oid)

    def batch_entries(self, commits: list[str], path: str) -> dict[str, TreeEntry | None]:
        """Check object types and a fixed filename. Non-commits are omitted."""
        if not re.fullmatch(r"[A-Za-z0-9._-]+", path) or not all(
            _OID.fullmatch(oid) for oid in commits
        ):
            raise GitError("invalid batch object request")
        request = "".join(f"{oid}\n{oid}:{path}\n" for oid in commits).encode("ascii")
        proc = self.run(
            "cat-file",
            "--batch-check=%(objectname) %(objecttype) %(objectsize) %(objectmode)",
            input_bytes=request,
        )
        if proc.returncode:
            if b"objectmode" in proc.stderr and b"format" in proc.stderr:
                return self._legacy_entries(commits, path)
            raise GitError(
                f"git cat-file --batch-check failed: {proc.stderr.decode(errors='replace')}"
            )

        stream = BytesIO(proc.stdout)
        entries: dict[str, TreeEntry | None] = {}
        for oid in commits:
            header = stream.readline().split()
            entry = stream.readline().split()
            if not _is_commit(header, oid):
                continue
            if entry == [f"{oid}:{path}".encode(), b"missing"]:
                entries[oid] = None
            elif len(entry) == 2 and entry[1] == b"submodule":
                entries[oid] = ("160000", "commit", entry[0].decode("ascii"), -1)
            else:
                if len(entry) != 4 or not entry[3].isdigit():
                    raise GitError("unexpected file metadata in Git batch")
                blob, kind, size = _object_info(entry[:3], len(oid))
                entries[oid] = (entry[3].decode("ascii"), kind, blob, size)
        if stream.read(1):
            raise GitError("unexpected trailing Git metadata")
        return entries

    def _legacy_entries(self, commits: list[str], path: str) -> dict[str, TreeEntry | None]:
        """Older Git lacks %(objectmode). Read bounded root trees to distinguish
        regular blobs from symlinks without resolving or following the latter.
        """
        request = "".join(f"{oid}\n{oid}^{{tree}}\n{oid}:{path}\n" for oid in commits)
        stream = BytesIO(
            self.run_checked("cat-file", "--batch-check", input_bytes=request.encode())
        )
        entries: dict[str, TreeEntry | None] = {}
        trees: dict[str, int] = {}
        by_tree: dict[str, list[str]] = {}
        for oid in commits:
            header = stream.readline().split()
            root = stream.readline().split()
            entry = stream.readline().split()
            if not _is_commit(header, oid):
                continue
            tree, kind, size = _object_info(root, len(oid))
            if kind != "tree":
                raise GitError("expected root tree in Git batch")
            if size > _BATCH_BYTES or entry[-1:] == [b"submodule"]:
                entries[oid] = self.ls_tree_entry(oid, path)
                continue
            if entry == [f"{oid}:{path}".encode(), b"missing"]:
                entries[oid] = None
                continue
            trees[tree] = size
            by_tree.setdefault(tree, []).append(oid)
            blob, kind, size = _object_info(entry, len(oid))
            entries[oid] = ("", kind, blob, size)
        if stream.read(1):
            raise GitError("unexpected trailing Git metadata")
        for tree, raw in self.batch_objects("tree", trees):
            mode, target = _tree_target(raw, path.encode(), len(tree) // 2)
            for oid in by_tree[tree]:
                entry_info = entries[oid]
                if entry_info is None or entry_info[2] != target:
                    raise GitError("inconsistent file in Git tree batch")
                entries[oid] = (mode, *entry_info[1:])
        return entries

    def batch_objects(self, kind: str, sizes: dict[str, int]) -> Iterator[tuple[str, bytes]]:
        """Read preflighted objects in bounded groups and verify each binary frame."""
        group: dict[str, int] = {}
        total = 0
        for oid, size in sizes.items():
            if not _OID.fullmatch(oid) or not 0 <= size <= _BATCH_BYTES:
                raise GitError("invalid batch object request")
            if total + size > _BATCH_BYTES:
                yield from self._read_group(kind, group)
                group = {}
                total = 0
            group[oid] = size
            total += size
        if group:
            yield from self._read_group(kind, group)

    def _read_group(self, kind: str, sizes: dict[str, int]) -> Iterator[tuple[str, bytes]]:
        request = "".join(f"{oid}\n" for oid in sizes).encode("ascii")
        stream = BytesIO(self.run_checked("cat-file", "--batch", input_bytes=request))
        for index, (oid, size) in enumerate(sizes.items(), 1):
            if stream.readline() != f"{oid} {kind} {size}\n".encode("ascii"):
                raise GitError("unexpected object in Git batch")
            raw = stream.read(size)
            if len(raw) != size or stream.read(1) != b"\n":
                raise GitError("incomplete Git object batch")
            if index == len(sizes) and stream.read(1):
                raise GitError("unexpected trailing Git object data")
            yield oid, raw

    def ls_tree_entry(self, commit: str, path: str) -> TreeEntry | None:
        """Look up a literal path in a commit's tree.

        Returns ``(mode, object type, object ID, size)`` where size is -1 when
        Git reports no size (e.g. directories). ``None`` when the path is
        absent or does not match exactly.
        """
        out = self.run_checked("ls-tree", "-l", "-z", commit, "--", path)
        entries = [e for e in out.split(b"\x00") if e]
        if not entries:
            return None
        # Format: "<mode> <type> <oid> <size>\t<path>" (size is "-" for trees)
        meta, _, entry_path = entries[0].partition(b"\t")
        if entry_path.decode("utf-8", errors="surrogateescape") != path:
            return None
        # Format: "<mode> <type> <oid> <size>\t<path>". Git pads the size
        # column with spaces, so drop empty tokens. Size is "-" for trees.
        parts = [token for token in meta.split(b" ") if token]
        mode = parts[0].decode()
        kind = parts[1].decode()
        oid = parts[2].decode()
        size = -1 if parts[3] == b"-" else int(parts[3])
        return mode, kind, oid, size

    def merge_base_is_ancestor(self, ancestor: str, descendant: str) -> bool:
        """Whether *ancestor* is reachable from *descendant*.

        Exit status 1 means "not an ancestor" (a valid answer); any other
        failure is an error, per the spec.
        """
        proc = self.run("merge-base", "--is-ancestor", ancestor, descendant)
        if proc.returncode == 0:
            return True
        if proc.returncode == 1:
            return False
        stderr = proc.stderr.decode("utf-8", errors="replace").strip()
        raise GitError(f"git merge-base --is-ancestor {ancestor} {descendant} failed: {stderr}")
