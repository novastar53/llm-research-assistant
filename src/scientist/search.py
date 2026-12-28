"""Literal line search over the same committed text the Explorer can display."""

from __future__ import annotations

import re
import shlex
from fnmatch import fnmatchcase
from io import BytesIO
from typing import Any
from urllib.parse import urlencode

from .errors import GitError, InvalidArgumentError, ListingLimitError, UnsupportedPathError
from .models import ExperimentStatus, FileKind
from .repository import MAX_PREVIEW_BYTES, ResearchRepository
from .secret_paths import is_secret_path

MAX_BYTES = 64 * 1024 * 1024
MAX_FILES = 20_000
BATCH_SIZE = 32
IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png", ".webp", ".gif")


def file_link(
    experiment_id: str, commit: str, path: str, line: int | None, alias: str | None = None
) -> str:
    prefix = f"/repos/{alias}" if alias else ""
    params = {"commit": commit, "file": path}
    if line is not None:
        params["line"] = str(line)
    return f"{prefix}/experiments/{experiment_id}?{urlencode(params)}"


def parse_query(query: str) -> tuple[str, str, str]:
    if len(query) > 512 or "\x00" in query:
        raise InvalidArgumentError("expected at most 512 characters without NUL")
    try:
        lexer = shlex.shlex(query, posix=True)
        lexer.whitespace_split = True
        lexer.quotes = '"'
        lexer.commenters = lexer.escape = ""
        tokens = list(lexer)
    except ValueError as exc:
        raise InvalidArgumentError("check query double quotes") from exc
    text = []
    filters: dict[str, str] = {}
    for token in tokens:
        key, sep, value = token.partition(":")
        if sep and key in {"file", "status"}:
            if not value or key in filters:
                raise InvalidArgumentError(f"expected one nonempty {key}: filter")
            filters[key] = value
        else:
            text.append(token)
    status = filters.get("status", "")
    if status and status != "unspecified" and status not in set(ExperimentStatus):
        raise InvalidArgumentError(f"unknown experiment status {status!r}")
    phrase = " ".join(text).strip()
    if not phrase or "\n" in phrase or "\r" in phrase:
        raise InvalidArgumentError("enter a single line of text to search for")
    return phrase, filters.get("file", "*"), status


def _texts(repo: ResearchRepository, batch: list[tuple[str, str, int]]):
    # Only Git-provided object IDs enter the protocol. Paths and queries never do.
    request = "".join(oid + "\n" for _, oid, _ in batch).encode("ascii")
    stream = BytesIO(repo._git.run_checked("cat-file", "--batch", input_bytes=request))
    for path, oid, size in batch:
        if stream.readline() != f"{oid} blob {size}\n".encode("ascii"):
            raise GitError("unexpected Git object in search batch")
        data = stream.read(size)
        if len(data) != size or stream.read(1) != b"\n":
            raise GitError("incomplete Git search batch")
        if b"\x00" in data:
            continue
        try:
            yield path, data.decode("utf-8")
        except UnicodeDecodeError:
            continue


def search(
    repo: ResearchRepository,
    query: str,
    *,
    alias: str | None = None,
    limit: int = 100,
    experiment_ids: set[str] | None = None,
) -> dict[str, Any]:
    phrase, pattern, status = parse_query(query)
    if not 1 <= limit <= 500:
        raise InvalidArgumentError("limit must be between 1 and 500")
    match = re.compile(re.escape(phrase), re.IGNORECASE)
    hits = []
    experiments = []
    scanned = total = used = 0
    incomplete = False
    for node in repo.get_graph().nodes:
        # Apply graph filters before charging the scan budget or capping hits.
        if experiment_ids is not None and node.manifest.id not in experiment_ids:
            continue
        if status and (node.manifest.status or "unspecified") != status:
            continue
        before = total
        try:
            entries = repo._tree_entries(node.commit)
        except (ListingLimitError, UnsupportedPathError):
            incomplete = True
            continue
        files = []
        exhausted = False
        for file, oid in entries:
            path = file.path
            if (
                file.kind != FileKind.FILE
                or file.size > MAX_PREVIEW_BYTES
                or "\\" in path
                or path.lower().endswith(IMAGE_SUFFIXES)
                or is_secret_path(path)
                or not fnmatchcase(path if "/" in pattern else path.rsplit("/", 1)[-1], pattern)
            ):
                continue
            if used + file.size > MAX_BYTES or scanned >= MAX_FILES:
                exhausted = True
                break
            used += file.size
            scanned += 1
            files.append((path, oid, file.size))
        for offset in range(0, len(files), BATCH_SIZE):
            for path, text in _texts(repo, files[offset : offset + BATCH_SIZE]):
                for number, line in enumerate(text.split("\n"), 1):
                    found = match.search(line)
                    if not found:
                        continue
                    total += 1
                    if len(hits) >= limit:
                        continue
                    start = max(0, found.start() - 70)
                    end = min(len(line), found.end() + 115)
                    hits.append(
                        {
                            "experiment_id": node.manifest.id,
                            "commit": node.commit,
                            "path": path,
                            "line": number,
                            "before": ("…" if start else "") + line[start : found.start()],
                            "match": found.group(),
                            "after": line[found.end() : end] + ("…" if end < len(line) else ""),
                            "url": file_link(node.manifest.id, node.commit, path, number, alias),
                        }
                    )
        if total > before:
            experiments.append(node.manifest.id)
        if exhausted:
            incomplete = True
            break
    return {"hits": hits, "total": total, "experiments": experiments, "incomplete": incomplete}
