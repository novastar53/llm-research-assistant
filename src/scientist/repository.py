"""The public research repository interface (spec sections 3.1 and 4)."""

from __future__ import annotations

import json
import re
import tempfile
from collections import Counter
from collections.abc import Iterable, Iterator
from itertools import islice
from pathlib import Path
from threading import Lock

from pydantic import ValidationError

from . import graph as graph_ops
from .errors import (
    FileTooLargeError,
    GitError,
    GraphError,
    InvalidArgumentError,
    ListingLimitError,
    ManifestError,
    NotFoundError,
    RefConflictError,
    RepositoryError,
    UnsupportedContentError,
    UnsupportedPathError,
)
from .git import Git, TreeEntry, resolve_git_dir
from .graph_cache import GraphCache, detached
from .models import (
    HEX_PATTERN,
    ID_PATTERN,
    Edge,
    Experiment,
    ExperimentGraph,
    ExperimentManifest,
    FileEntry,
    FileKind,
    NewExperiment,
    ParentRef,
    Relationship,
    TextFile,
    manifest_to_bytes,
)

BRANCH_PREFIX = "refs/heads/"  #: Git prefix for all local branches.
EXPERIMENT_PREFIX = "refs/heads/experiments/"  #: Reserved experiment namespace.
MANIFEST_PATH = "experiment.json"  #: Required manifest path, repo-relative.
_MANIFEST_BATCH = 256
MAX_MANIFEST_BYTES = 256 * 1024  #: Manifests larger than this are invalid.
MAX_PREVIEW_BYTES = 256 * 1024  #: Default text preview limit.
MAX_RESULT_BYTES = 4 * 1024 * 1024  #: Full reader only, including saved notebook plots.
RESULT_SUFFIXES = (".csv", ".tsv", ".json", ".ipynb")
MAX_BINARY_PREVIEW_BYTES = 20 * 1024 * 1024  #: Inline image previews: 20 MiB.
MAX_LISTING_ENTRIES = 10_000  #: Recursive listings larger than this are rejected.


class ResearchRepository:
    """Opens an existing Git repository and projects its experiment graph.

    All persistent scientific state lives in the repository itself; instances
    of this class hold no open Git resources and never modify the repository.
    """

    def __init__(
        self,
        path: str | Path,
        *,
        use_replace_refs: bool = True,
        graph_cache: GraphCache | None = None,
    ) -> None:
        self.path = Path(path)
        git_dir = resolve_git_dir(self.path)
        # A saved path can later point to a different checkout, even at the same SHA.
        try:
            info = git_dir.stat()
        except OSError as exc:
            raise RepositoryError(f"cannot identify Git directory at {git_dir}") from exc
        self.git_directory_id = (info.st_dev, info.st_ino)
        self._git = Git(git_dir, use_replace_refs=use_replace_refs)
        self._object_format = self._git.object_format()
        if not self._git.has_any_commit():
            raise RepositoryError(
                f"repository at {self.path} has no commits; a research repository "
                "needs at least one commit"
            )
        self._oid_length = 64 if self._object_format == "sha256" else 40
        self._graph_cache = graph_cache
        self._graph_lock = Lock()
        self._overrides = self._git.history_override_paths() if graph_cache else ()

    # --- public read API ---------------------------------------------------

    def remote_url(self, remote: str) -> str:
        """Read the configured fetch URL for a named Git remote."""
        result = self._git.run("remote", "get-url", "--", remote)
        if result.returncode:
            raise InvalidArgumentError(f"Git remote {remote!r} is unavailable; select --remote")
        return result.stdout.decode("utf-8", errors="surrogateescape").rstrip("\n")

    def experiment_heads(self) -> dict[str, str]:
        """Read branch tips without loading manifests or walking history."""
        return {
            ref.removeprefix(EXPERIMENT_PREFIX): oid
            for ref, oid in self._git.for_each_ref(EXPERIMENT_PREFIX)
        }

    def get_graph(self) -> ExperimentGraph:
        """Discover experiment branches and build the validated DAG.

        Always capture fresh refs. Only the Explorer opts into reusing
        previously validated objects. Invalid updates fail the whole request.
        """
        cache = self._graph_cache
        if cache is None or not self._overrides:
            return self._build_graph(self._git.for_each_ref(EXPERIMENT_PREFIX))

        with self._graph_lock:
            captured = self._git.for_each_ref(EXPERIMENT_PREFIX, "refs/replace/")
            refs = [(ref, oid) for ref, oid in captured if ref.startswith(EXPERIMENT_PREFIX)]
            if len(refs) != len(captured) or any(path.exists() for path in self._overrides):
                # Replacements, grafts and shallow boundaries can change the meaning
                # of a commit or its ancestry without advancing a branch.
                cache.discard(self._git)
                return self._build_graph(refs)
            previous = cache.get(self._git)
            prior = {BRANCH_PREFIX + n.branch: n for n in previous.graph.nodes} if previous else {}
            changed = [
                (ref, oid) for ref, oid in refs if ref not in prior or prior[ref].commit != oid
            ]
            if previous and not changed and len(refs) == len(prior):
                return detached(previous.graph)
            retained = {
                prior[ref].manifest.id: prior[ref]
                for ref, oid in refs
                if ref in prior and prior[ref].commit == oid
            }
            graph = self._build_graph(changed, retained, previous.graph if previous else None)
            if cache.store(self._git, graph, previous):
                return detached(graph)
            return graph

    def _build_graph(
        self,
        changed: list[tuple[str, str]],
        retained: dict[str, Experiment] | None = None,
        previous: ExperimentGraph | None = None,
    ) -> ExperimentGraph:
        nodes = dict(retained or {})
        manifests = self._manifests(oid for _, oid in changed)
        for (refname, oid), manifest in zip(changed, manifests, strict=True):
            node = self._discover_node(refname, oid, manifest)
            if node.manifest.id in nodes:
                raise GraphError(f"duplicate experiment ID: {node.manifest.id}")
            nodes[node.manifest.id] = node

        # An immutable commit keeps its identity. Ancestry proofs, however,
        # apply only while the parent experiment still has the same tip.
        identities: dict[str, str | ManifestError | None] = {}
        verified: set[tuple[str, str]] = set()
        edges: list[Edge] = []
        if previous:
            identities.update((n.commit, n.manifest.id) for n in previous.nodes)
            for edge in previous.edges:
                # The child manifest defines the edge, even if its parent has moved.
                if retained and edge.target in retained:
                    edges.append(edge)
                identities[edge.source_commit] = edge.source
                if retained and edge.source in retained:
                    verified.add((edge.source, edge.source_commit))
        historical = dict.fromkeys(
            parent.commit
            for node in nodes.values()
            for parent in node.manifest.parents
            if parent.id in nodes
            and parent.commit != nodes[parent.id].commit
            and parent.commit not in identities
            and len(parent.commit) == self._oid_length
        )
        for oid, result in zip(historical, self._manifests(historical), strict=True):
            identities[oid] = result.id if isinstance(result, ExperimentManifest) else result
        for node in nodes.values():
            child_id = node.manifest.id
            for parent in node.manifest.parents:
                parent_node = nodes.get(parent.id)
                if parent_node is None:
                    raise GraphError(
                        f"Parent branch {BRANCH_PREFIX}experiments/{parent.id} "
                        f"referenced by '{node.branch}' is missing."
                    )
                key = (parent.id, parent.commit)
                if parent.commit != parent_node.commit and key not in verified:
                    self._validate_parent_pin(
                        node.branch, parent, parent_node.commit, identities.get(parent.commit)
                    )
                    verified.add(key)
                if retained and child_id in retained:
                    continue
                edges.append(
                    Edge(
                        source=parent.id,
                        target=child_id,
                        source_commit=parent.commit,
                        relationship=parent.relationship,
                    )
                )
        return graph_ops.assemble_graph(list(nodes.values()), edges)

    def list_experiments(self) -> list[Experiment]:
        return self.get_graph().nodes

    def _experiment_ref(self, experiment_id: str) -> tuple[str, str]:
        self._check_id(experiment_id)
        refname = f"{EXPERIMENT_PREFIX}{experiment_id}"
        oid = self._git.ref_oid(refname)
        if oid is None:
            raise NotFoundError(f"unknown experiment: {experiment_id}")
        return refname, oid

    def get_experiment(self, experiment_id: str) -> Experiment:
        refname, oid = self._experiment_ref(experiment_id)
        return self._discover_node(refname, oid, next(self._manifests([oid])))

    def get_ancestors(self, experiment_id: str) -> list[str]:
        return self._traverse(experiment_id, forward=False)

    def get_descendants(self, experiment_id: str) -> list[str]:
        return self._traverse(experiment_id, forward=True)

    def _traverse(self, experiment_id: str, *, forward: bool) -> list[str]:
        self._check_id(experiment_id)
        result = self.get_graph()
        ids = {node.manifest.id for node in result.nodes}
        if experiment_id not in ids:
            raise NotFoundError(f"unknown experiment: {experiment_id}")
        if forward:
            return graph_ops.descendants(experiment_id, result.edges)
        return graph_ops.ancestors(experiment_id, result.edges)

    # --- committed file inspection (spec section 3.3) ------------------------

    def commit_dates(self, graph: ExperimentGraph) -> dict[str, str]:
        """Look up only missing dates. Never mix a newer ref view into this response."""
        commits = [node.commit for node in graph.nodes]
        if self._graph_cache is None:
            return self._read_dates(commits)
        with self._graph_lock:
            snapshot = self._graph_cache.get(self._git)
            if snapshot is None or commits != [n.commit for n in snapshot.graph.nodes]:
                return self._read_dates(commits)
            missing = [oid for oid in commits if oid not in snapshot.dates]
            snapshot.dates.update(self._read_dates(missing))
            return dict(snapshot.dates)

    def _read_dates(self, commits: list[str]) -> dict[str, str]:
        if not commits:
            return {}
        revisions = "".join(f"{commit}\n" for commit in commits)
        output = self._git.run_checked(
            "log",
            "--no-walk",
            "--no-show-signature",
            "--format=%H %cI",
            "--stdin",
            input_bytes=revisions.encode("ascii"),
        )
        return dict(line.split(" ", 1) for line in output.decode("ascii").splitlines())

    def list_commits(self, experiment_id: str) -> list[dict[str, str]]:
        """List reachable snapshots with a valid manifest for this experiment."""
        refname, tip = self._experiment_ref(experiment_id)
        log = self._git.run_checked(
            "log",
            "--date-order",
            "--no-show-signature",
            "--format=%H %cI %s",
            "-z",
            tip,
            "--",
        )
        commits = []
        # Keep only one group of decoded log records in addition to the result.
        records = (
            match.group().decode("utf-8", errors="replace").split(" ", 2)
            for match in re.finditer(rb"[^\0]+", log)
        )
        while batch := list(islice(records, _MANIFEST_BATCH)):
            manifests = self._manifests(oid for oid, _, _ in batch)
            for (commit, timestamp, subject), manifest in zip(batch, manifests, strict=True):
                # A bad tip is fatal. Ancestors may predate or belong to another experiment.
                if commit == tip:
                    self._discover_node(refname, commit, manifest)
                if isinstance(manifest, ExperimentManifest) and manifest.id == experiment_id:
                    commits.append(
                        {"commit": commit, "committed_at": timestamp, "subject": subject}
                    )
        if not commits or commits[0]["commit"] != tip:
            raise GitError("missing experiment tip in Git history")
        return commits

    def resolve_revision(self, experiment_id: str, *, commit: str | None = None) -> str:
        """Resolve the revision to inspect: the captured HEAD, or a validated pin.

        An explicit *commit* must be a full object ID reachable from the
        captured experiment head whose manifest identifies this experiment;
        anything else is an :class:`InvalidArgumentError` (never a silent
        fallback to HEAD).
        """
        self._check_id(experiment_id)
        experiment = self.get_experiment(experiment_id)
        if commit is None:
            return experiment.commit
        return self.verify_pin(experiment, commit)

    def verify_pin(self, experiment: Experiment, commit: str) -> str:
        """Verify against a node from this repository's captured graph, without re-reading refs."""
        experiment_id = experiment.manifest.id
        if commit == experiment.commit:
            return experiment.commit
        if not HEX_PATTERN.fullmatch(commit) or len(commit) != self._oid_length:
            raise InvalidArgumentError(
                f"commit {commit!r} is not a full {self._object_format} object ID"
            )
        if self._git.cat_file_type(commit) != "commit":
            raise InvalidArgumentError(f"commit {commit} does not exist or is not a commit")
        if not self._git.merge_base_is_ancestor(commit, experiment.commit):
            raise InvalidArgumentError(
                f"commit {commit} is outside the history of {experiment.branch}"
            )
        try:
            manifest = self._load_manifest(commit, experiment.branch)
        except ManifestError as exc:
            raise InvalidArgumentError(
                f"commit {commit} has no valid manifest for {experiment_id}: {exc.reason}"
            ) from exc
        if manifest.id != experiment_id:
            raise InvalidArgumentError(
                f"commit {commit} belongs to experiment {manifest.id!r}, not {experiment_id!r}"
            )
        return commit

    def list_files(self, experiment_id: str, *, commit: str | None = None) -> list[FileEntry]:
        """List committed files recursively at the resolved revision.

        Symlinks and submodules are listed as unsupported kinds and never
        followed. Entries are sorted by path; listings over the entry cap
        raise :class:`ListingLimitError` rather than pretending to be complete.
        """
        resolved = self.resolve_revision(experiment_id, commit=commit)
        return [file for file, _ in self._tree_entries(resolved)]

    def _tree_entries(self, resolved: str) -> list[tuple[FileEntry, str]]:
        """Pair each entry with its blob ID for batched reads of captured trees."""
        out = self._git.run_checked("ls-tree", "-r", "-z", "-l", resolved)
        entries: list[tuple[FileEntry, str]] = []
        for raw_entry in out.split(b"\x00"):
            if not raw_entry:
                continue
            meta, _, raw_path = raw_entry.partition(b"\t")
            # "<mode> <type> <oid> <size>"; Git pads the size column with
            # spaces, so drop empty tokens. Size is "-" for gitlinks.
            parts = [token for token in meta.split(b" ") if token]
            mode = parts[0].decode()
            kind = parts[1].decode()
            size = -1 if parts[3] == b"-" else int(parts[3])
            try:
                path = raw_path.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise UnsupportedPathError(
                    f"repository contains a non-UTF-8 path ({raw_path!r}) that cannot "
                    "be listed; rename it with ordinary Git"
                ) from exc
            file = FileEntry(path=path, size=size, kind=self._file_kind(mode, kind, path))
            entries.append((file, parts[2].decode("ascii")))
            if len(entries) > MAX_LISTING_ENTRIES:
                raise ListingLimitError(
                    f"file listing exceeds the limit of {MAX_LISTING_ENTRIES} entries"
                )
        entries.sort(key=lambda entry: entry[0].path)
        return entries

    def read_text(
        self, experiment_id: str, path: str, *, commit: str | None = None, reader: bool = False
    ) -> TextFile:
        """Read a committed regular file as strict UTF-8 text without truncation.

        Only the full reader can opt into the larger structured result limit.
        No smudge filters or worktree reads are used.

        Raises :class:`NotFoundError` for missing paths,
        :class:`UnsupportedContentError` for symlinks/submodules/binary data,
        and :class:`FileTooLargeError` over the preview limit.
        """
        resolved = self.resolve_revision(experiment_id, commit=commit)
        self._check_repo_path(path)
        entry = self._git.ls_tree_entry(resolved, path)
        if entry is None:
            raise NotFoundError(f"no such committed file: {path}")
        mode, kind, blob_oid, size = entry
        if kind == "tree":
            raise NotFoundError(f"{path} is a directory, not a file")
        if kind != "blob" or mode == "120000":
            what = "a symlink" if mode == "120000" else "a submodule entry"
            raise UnsupportedContentError(f"{path} is {what}; only regular files can be previewed")
        result = reader and path.lower().endswith(RESULT_SUFFIXES)
        limit = MAX_RESULT_BYTES if result else MAX_PREVIEW_BYTES
        if size > limit:
            raise FileTooLargeError(
                f"{path} is {size} bytes; the preview limit is {limit} "
                "and content is never truncated"
            )
        raw = self._git.cat_file_bytes("blob", blob_oid)
        if b"\x00" in raw:
            raise UnsupportedContentError(f"{path} contains NUL bytes and is treated as binary")
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise UnsupportedContentError(
                f"{path} is not valid UTF-8; binary files have no preview"
            ) from exc
        return TextFile(path=path, commit=resolved, content=text)

    def read_binary(self, experiment_id: str, path: str, *, commit: str | None = None) -> bytes:
        """Read a committed regular file's raw bytes (inline image preview).

        Same path/revision validation as :meth:`read_text`; the HTTP layer
        restricts which media types are actually served inline.
        """
        resolved = self.resolve_revision(experiment_id, commit=commit)
        self._check_repo_path(path)
        entry = self._git.ls_tree_entry(resolved, path)
        if entry is None:
            raise NotFoundError(f"no such committed file: {path}")
        mode, kind, blob_oid, size = entry
        if kind == "tree":
            raise NotFoundError(f"{path} is a directory, not a file")
        if kind != "blob" or mode == "120000":
            what = "a symlink" if mode == "120000" else "a submodule entry"
            raise UnsupportedContentError(f"{path} is {what}; only regular files are served")
        if size > MAX_BINARY_PREVIEW_BYTES:
            raise FileTooLargeError(
                f"{path} is {size} bytes; the inline preview limit is {MAX_BINARY_PREVIEW_BYTES}"
            )
        return self._git.cat_file_bytes("blob", blob_oid)

    @staticmethod
    def _file_kind(mode: str, kind: str, path: str) -> FileKind:
        if kind == "commit" or mode == "160000":
            return FileKind.SUBMODULE
        if mode == "120000":
            return FileKind.SYMLINK
        if kind == "blob" and mode in ("100644", "100755"):
            return FileKind.FILE
        raise UnsupportedContentError(
            f"{path} has unsupported tree entry mode {mode} (type {kind})"
        )

    @staticmethod
    def _check_repo_path(path: str) -> None:
        if not path:
            raise InvalidArgumentError("path must not be empty")
        if "\x00" in path:
            raise InvalidArgumentError("path must not contain NUL characters")
        if "\\" in path:
            raise InvalidArgumentError("path must use forward slashes, not backslashes")
        if path.startswith("/"):
            raise InvalidArgumentError("path must be repository-relative, not absolute")
        components = path.split("/")
        if any(component in ("", ".", "..") for component in components):
            raise InvalidArgumentError(f"invalid repository path: {path!r}")

    # --- discovery internals ------------------------------------------------

    def _manifests(
        self, commits: Iterable[str]
    ) -> Iterator[ExperimentManifest | ManifestError | None]:
        """Yield one result per input, in order. None denotes a non-commit.

        Preserve per-commit errors so graph discovery can reject invalid branches
        while history skips unrelated or malformed snapshots. No cross-read cache.
        """
        source = iter(commits)
        while batch := list(islice(source, _MANIFEST_BATCH)):
            entries = self._git.batch_entries(list(dict.fromkeys(batch)), MANIFEST_PATH)
            sizes: dict[str, int] = {}
            blobs: dict[str, str] = {}
            errors: dict[str, ManifestError] = {}
            for oid, entry in entries.items():
                try:
                    blob, size = self._manifest_entry(entry, oid)
                except ManifestError as exc:
                    errors[oid] = ManifestError(oid, exc.reason)
                    continue
                sizes[blob] = size
                blobs[oid] = blob

            # Git returns blobs in first-use order. Cache only repeated manifests.
            remaining = Counter(blobs[oid] for oid in batch if oid in blobs)
            shared: dict[str, ExperimentManifest | ManifestError] = {}
            contents = self._git.batch_objects("blob", sizes)
            for oid in batch:
                if oid not in blobs:
                    yield errors.get(oid)
                    continue
                blob = blobs[oid]
                if blob in shared:
                    result = shared[blob]
                else:
                    _, raw = next(contents)
                    try:
                        result = self._parse_manifest(raw, oid)
                    except ManifestError as exc:
                        result = ManifestError(oid, exc.reason)
                remaining[blob] -= 1
                if remaining[blob]:
                    shared[blob] = result
                else:
                    shared.pop(blob, None)
                yield result

    def _discover_node(
        self, refname: str, oid: str, manifest: ExperimentManifest | ManifestError | None
    ) -> Experiment:
        """Build and validate one experiment node at a captured object ID."""
        branch = refname[len(BRANCH_PREFIX) :]
        suffix = refname[len(EXPERIMENT_PREFIX) :]
        if not ID_PATTERN.fullmatch(suffix):
            raise ManifestError(
                branch,
                f"branch name suffix {suffix!r} is not a valid experiment ID "
                f"(must match {ID_PATTERN.pattern})",
            )
        if manifest is None:
            raise ManifestError(branch, "ref does not point to a commit")
        if isinstance(manifest, ManifestError):
            raise ManifestError(branch, manifest.reason)
        if manifest.id != suffix:
            raise ManifestError(
                branch,
                f"manifest ID {manifest.id!r} does not match branch suffix {suffix!r}",
            )
        return Experiment(branch=branch, commit=oid, manifest=manifest)

    def _load_manifest(self, commit: str, branch: str) -> ExperimentManifest:
        """Read and strictly validate ``experiment.json`` at *commit*."""
        entry = self._git.ls_tree_entry(commit, MANIFEST_PATH)
        blob_oid, _ = self._manifest_entry(entry, branch)
        return self._parse_manifest(self._git.cat_file_bytes("blob", blob_oid), branch)

    @staticmethod
    def _manifest_entry(entry: TreeEntry | None, branch: str) -> tuple[str, int]:
        if entry is None:
            raise ManifestError(branch, f"missing required file {MANIFEST_PATH}")
        mode, kind, blob_oid, size = entry
        if kind == "commit":
            raise ManifestError(branch, f"{MANIFEST_PATH} is a submodule entry")
        if kind != "blob" or mode not in {"100644", "100755"}:
            raise ManifestError(branch, f"{MANIFEST_PATH} must be a regular file (mode {mode})")
        if size > MAX_MANIFEST_BYTES:
            raise ManifestError(
                branch, f"{MANIFEST_PATH} is {size} bytes; limit is {MAX_MANIFEST_BYTES}"
            )
        return blob_oid, size

    @staticmethod
    def _parse_manifest(raw: bytes, branch: str) -> ExperimentManifest:
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ManifestError(branch, f"{MANIFEST_PATH} is not valid UTF-8: {exc}") from exc
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ManifestError(branch, f"{MANIFEST_PATH} is not valid JSON: {exc}") from exc
        try:
            return ExperimentManifest.model_validate(data)
        except ValidationError as exc:
            raise ManifestError(branch, f"{MANIFEST_PATH} failed validation: {exc}") from exc

    def _validate_parent_pin(
        self,
        child_branch: str,
        parent: ParentRef,
        parent_head: str,
        identity: str | ManifestError | None,
    ) -> None:
        """Validate one historical parent pin (spec section 2.2).

        The pinned commit must exist, carry a manifest identifying the parent,
        and be reachable from the captured current tip of the parent's branch.
        Git ancestry between parent and child is deliberately NOT required.
        """
        pin = parent.commit
        parent_id = parent.id
        if len(pin) != self._oid_length:
            raise GraphError(
                f"'{child_branch}': parent {parent_id!r} pin {pin} is not a full "
                f"{self._object_format} object ID"
            )
        if identity is None:
            raise GraphError(
                f"'{child_branch}': parent {parent_id!r} pin {pin} is missing or not a commit"
            )
        if isinstance(identity, ManifestError):
            raise GraphError(
                f"'{child_branch}': parent {parent_id!r} pin {pin} does not "
                f"contain a valid manifest: {identity.reason}"
            )
        if identity != parent_id:
            raise GraphError(
                f"'{child_branch}': parent {parent_id!r} pin {pin} has manifest ID {identity!r}"
            )
        if not self._git.merge_base_is_ancestor(pin, parent_head):
            raise GraphError(
                f"'{child_branch}': parent {parent_id!r} pin {pin} is not "
                f"reachable from the captured tip of {parent_id!r}"
            )

    def _check_id(self, experiment_id: str) -> None:
        if not ID_PATTERN.fullmatch(experiment_id):
            raise InvalidArgumentError(
                f"invalid experiment ID {experiment_id!r}; must match {ID_PATTERN.pattern}"
            )

    # --- scientific mutation operations (spec section 4) --------------------

    def create_experiment(self, spec: NewExperiment, *, base: str) -> Experiment:
        """Create a root experiment with no scientific parents.

        The new branch starts at *base* (a full commit ID or local ref) with a
        single initial commit replacing the root manifest; the Git parent of
        that commit is *base*, but the graph gains no scientific edge.
        """
        self.get_graph()  # the existing graph must be valid before any mutation
        ref = self._target_ref(spec.id)
        self._ensure_ref_available(ref)
        base_commit = self._resolve_base(base)
        self._check_manifest_slot(base_commit)
        manifest = ExperimentManifest(**spec.model_dump(), parents=[])
        commit = self._commit_manifest(base_commit, manifest, f"scientist: create {spec.id}")
        self._publish_new_refs([(ref, commit)])
        return self._discover_node(ref, commit, manifest)

    def extend_experiment(
        self,
        parent_id: str,
        spec: NewExperiment,
        *,
        parent_commit: str | None = None,
    ) -> Experiment:
        """Create one experiment extending *parent_id* (``extends`` edge).

        The child inherits the exact tree pinned by *parent_commit* (default:
        the parent's captured tip), with only the root manifest replaced.
        """
        self.get_graph()
        ref = self._target_ref(spec.id)
        self._ensure_ref_available(ref)
        pin = self._resolve_parent_pin(parent_id, parent_commit)
        manifest = self._child_manifest(
            spec, [ParentRef(id=parent_id, commit=pin, relationship=Relationship.EXTENDS)]
        )
        commit = self._commit_manifest(pin, manifest, f"scientist: extend {parent_id} -> {spec.id}")
        self._publish_new_refs([(ref, commit)])
        return self._discover_node(ref, commit, manifest)

    def split_experiment(
        self,
        parent_id: str,
        specs: list[NewExperiment],
        *,
        parent_commit: str | None = None,
    ) -> list[Experiment]:
        """Create two or more experiments split from *parent_id*.

        All children share the same pinned source tree and a ``split_from``
        edge to the parent; the parent branch is untouched. All new refs are
        published in a single transaction: a collision on any child aborts
        the whole split with no refs created.
        """
        self.get_graph()
        if len(specs) < 2:
            raise InvalidArgumentError("split requires at least two child experiments")
        self._ensure_distinct_specs(specs)
        refs = [self._target_ref(spec.id) for spec in specs]
        for ref in refs:
            self._ensure_ref_available(ref)
        pin = self._resolve_parent_pin(parent_id, parent_commit)

        children = []
        for ref, spec in zip(refs, specs, strict=True):
            manifest = self._child_manifest(
                spec,
                [ParentRef(id=parent_id, commit=pin, relationship=Relationship.SPLIT_FROM)],
            )
            commit = self._commit_manifest(
                pin, manifest, f"scientist: split {parent_id} -> {spec.id}"
            )
            children.append(self._discover_node(ref, commit, manifest))
        self._publish_new_refs([(BRANCH_PREFIX + e.branch, e.commit) for e in children])
        # Keep the exact published commits even if another writer advances a branch.
        return children

    def merge_experiments(
        self,
        parent_ids: list[str],
        spec: NewExperiment,
        *,
        base_parent_id: str,
    ) -> Experiment:
        """Create one experiment scientifically combining *parent_ids*.

        This is NOT a code merge: the child inherits the tree of
        *base_parent_id*'s captured tip unchanged, records a ``combines`` edge
        to every parent at its captured tip, and the caller integrates code
        afterwards using ordinary Git inside the child worktree.
        """
        self.get_graph()
        if len(parent_ids) < 2:
            raise InvalidArgumentError("merge requires at least two parents")
        if len(set(parent_ids)) != len(parent_ids):
            raise InvalidArgumentError("merge parents must be distinct")
        if base_parent_id not in parent_ids:
            raise InvalidArgumentError("base parent must be one of the merge parents")
        ref = self._target_ref(spec.id)
        self._ensure_ref_available(ref)

        # Capture every parent's tip before creating any objects.
        tips = {pid: self._resolve_parent_pin(pid, None) for pid in parent_ids}
        manifest = self._child_manifest(
            spec,
            [
                ParentRef(id=pid, commit=tips[pid], relationship=Relationship.COMBINES)
                for pid in parent_ids
            ],
        )
        message = f"scientist: merge {', '.join(parent_ids)} -> {spec.id} (base: {base_parent_id})"
        commit = self._commit_manifest(tips[base_parent_id], manifest, message)
        self._publish_new_refs([(ref, commit)])
        return self._discover_node(ref, commit, manifest)

    # --- mutation internals ---------------------------------------------------

    def _target_ref(self, experiment_id: str) -> str:
        self._check_id(experiment_id)
        return f"{EXPERIMENT_PREFIX}{experiment_id}"

    def _ensure_distinct_specs(self, specs: list[NewExperiment]) -> None:
        ids = [spec.id for spec in specs]
        if len(set(ids)) != len(ids):
            raise InvalidArgumentError(f"duplicate child experiment ID in {ids}")

    def _ensure_ref_available(self, ref: str) -> None:
        if self._git.ref_oid(ref) is not None:
            branch = ref[len(BRANCH_PREFIX) :]
            raise RefConflictError(f"experiment branch already exists: {branch}")

    def _resolve_base(self, base: str) -> str:
        """Resolve *base* (full commit ID or local ref) once to a commit."""
        if HEX_PATTERN.fullmatch(base):
            if len(base) != self._oid_length:
                raise InvalidArgumentError(
                    f"base {base!r} is not a full {self._object_format} object ID"
                )
            if self._git.cat_file_type(base) != "commit":
                raise InvalidArgumentError(f"base commit not found: {base}")
            return base
        proc = self._git.run(
            "rev-parse", "--verify", "--quiet", "--end-of-options", f"{base}^{{commit}}"
        )
        if proc.returncode != 0:
            raise InvalidArgumentError(
                f"base {base!r} is neither a commit ID nor a resolvable local ref"
            )
        return proc.stdout.decode().strip()

    def _resolve_parent_pin(self, parent_id: str, parent_commit: str | None) -> str:
        """Pin a parent's source revision, fixing it before any object creation."""
        parent = self.get_experiment(parent_id)
        pin = parent_commit if parent_commit is not None else parent.commit
        if not HEX_PATTERN.fullmatch(pin) or len(pin) != self._oid_length:
            raise InvalidArgumentError(
                f"parent_commit {pin!r} is not a full {self._object_format} object ID"
            )
        if self._git.cat_file_type(pin) != "commit":
            raise InvalidArgumentError(f"parent_commit {pin!r} does not exist or is not a commit")
        try:
            manifest = self._load_manifest(pin, parent.branch)
        except ManifestError as exc:
            raise InvalidArgumentError(f"parent_commit {pin!r}: {exc.reason}") from exc
        if manifest.id != parent_id:
            raise InvalidArgumentError(
                f"parent_commit {pin!r} has manifest ID {manifest.id!r}, expected {parent_id!r}"
            )
        if pin != parent.commit and not self._git.merge_base_is_ancestor(pin, parent.commit):
            raise InvalidArgumentError(
                f"parent_commit {pin!r} is not reachable from the current tip of {parent.branch}"
            )
        return pin

    def _check_manifest_slot(self, base_commit: str) -> None:
        """The new manifest must replace a regular file, never a directory."""
        entry = self._git.ls_tree_entry(base_commit, MANIFEST_PATH)
        if entry is None:
            return
        mode, kind, _, _ = entry
        if kind != "blob" or mode == "120000":
            raise InvalidArgumentError(
                f"source tree has a non-regular entry named {MANIFEST_PATH} "
                f"(mode {mode}, type {kind}); refusing to replace it"
            )

    @staticmethod
    def _child_manifest(spec: NewExperiment, parents: list[ParentRef]) -> ExperimentManifest:
        return ExperimentManifest(**spec.model_dump(), parents=parents)

    def _require_identity(self) -> None:
        """Commit creation needs a configured (or environment-provided) identity."""
        missing = [
            name
            for name in ("GIT_AUTHOR_IDENT", "GIT_COMMITTER_IDENT")
            if self._git.run("var", name).returncode != 0
        ]
        if missing:
            raise GitError(
                "git identity is not configured; set user.name and user.email (or the "
                f"GIT_AUTHOR_*/GIT_COMMITTER_* variables) to create experiments: {missing}"
            )

    def _commit_manifest(self, base_commit: str, manifest: ExperimentManifest, message: str) -> str:
        """Create a commit on top of *base_commit* whose tree is the base tree
        with the root manifest replaced.

        Uses a temporary index (``GIT_INDEX_FILE``); the real index, worktrees
        and HEAD are untouched. The temporary index is removed on every path.
        """
        self._require_identity()
        content = manifest_to_bytes(manifest)
        if len(content) > MAX_MANIFEST_BYTES:
            raise InvalidArgumentError(f"{MANIFEST_PATH} exceeds {MAX_MANIFEST_BYTES} bytes")
        with tempfile.TemporaryDirectory(prefix="scientist-index-") as tmp:
            index_file = str(Path(tmp) / "index")
            env = {"GIT_INDEX_FILE": index_file}
            self._git.run_checked("read-tree", base_commit, extra_env=env)
            blob = (
                self._git.run_checked("hash-object", "-w", "--stdin", input_bytes=content)
                .decode()
                .strip()
            )
            # --cacheinfo --add inserts or replaces the manifest entry; a
            # directory occupying the path is rejected by the slot check.
            self._git.run_checked(
                "update-index",
                "--add",
                "--cacheinfo",
                "100644",
                blob,
                MANIFEST_PATH,
                extra_env=env,
            )
            tree = self._git.run_checked("write-tree", extra_env=env).decode().strip()
            return (
                self._git.run_checked("commit-tree", tree, "-p", base_commit, "-m", message)
                .decode()
                .strip()
            )

    def _publish_new_refs(self, refs: list[tuple[str, str]]) -> None:
        """Publish new branch refs in one compare-and-create transaction.

        A competing creation of the same ref fails rather than overwriting
        it; if the transaction fails, no new refs remain.
        """
        script = "".join(
            "start\n"
            + "".join(f"create {ref} {oid}\n" for ref, oid in refs)
            + "prepare\n"
            + "commit\n"
        )
        proc = self._git.run("update-ref", "--stdin", input_bytes=script.encode("ascii"))
        if proc.returncode != 0:
            stderr = proc.stderr.decode("utf-8", errors="replace").strip()
            for ref, _ in refs:
                if self._git.ref_oid(ref) is not None:
                    branch = ref[len(BRANCH_PREFIX) :]
                    raise RefConflictError(
                        f"experiment branch appeared concurrently and was not "
                        f"overwritten: {branch} ({stderr})"
                    )
            raise GitError(f"git update-ref --stdin failed: {stderr}")
