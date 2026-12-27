"""Advisory health checks on committed experiment tips, without worktree reads."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import asdict, dataclass
from functools import lru_cache
from html import unescape
from posixpath import normpath
from typing import Any
from urllib.parse import unquote

from .chat_tools import is_secret_path
from .errors import ListingLimitError, UnsupportedContentError, UnsupportedPathError
from .models import ExperimentStatus, FileKind
from .repository import MAX_PREVIEW_BYTES, ResearchRepository
from .search import _texts, file_link

DOCUMENTS = {"experiment.md": "warning", "references.md": "warning", "blog.md": "info"}
MAX_FINDINGS = 2500
MAX_LINK_ISSUES = 100
MAX_BYTES = 16 * 1024 * 1024

# Only unambiguous single-line inline Markdown links and images. Leave unusual
# syntax alone. Accept angle-delimited paths, one nested pair and optional titles.
_LINK = re.compile(
    r"""(?<!\\)\[[^\]\n]{0,512}\]\(\s*(?:<([^<>]+)>|((?:[^()\s<>]|\([^()\s]*\))+))"""
    r"""(?:\s+(?:"[^"]*"|'[^']*'|\([^()]*\)))?\s*\)"""
)
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")


@dataclass(frozen=True)
class Finding:
    code: str
    severity: str
    message: str
    path: str | None = None
    line: int | None = None
    target: str | None = None


def _links(text: str):
    fence = ""
    comment = False
    for number, line in enumerate(text.split("\n"), 1):
        if fence:
            if line.lstrip().startswith(fence) and not line.strip().strip(fence[0]):
                fence = ""
            continue
        if comment or "<!--" in line:
            comment = "-->" not in line
            continue
        marker = _FENCE.match(line)
        if marker:
            fence = marker[1]
            continue
        if line.startswith(("    ", "\t")):
            continue
        # Mask inline examples without changing source line numbers.
        line = re.sub(r"(`+)[^`]*?\1", " ", line)
        for link in _LINK.finditer(line):
            raw = unescape(link[1] or link[2])
            try:
                path = unquote(re.split(r"[?#]", raw, maxsplit=1)[0], errors="strict")
            except UnicodeDecodeError:
                continue
            if (
                not path
                or path.startswith("/")
                or ":" in path
                or "\\" in path
                or any(ord(c) < 32 for c in path)
            ):
                continue
            path = normpath(path)
            if path not in {".", ".."} and not path.startswith("../") and not is_secret_path(path):
                yield number, path


@lru_cache(maxsize=256)
def _check_tip(repo: ResearchRepository, commit: str, completed: bool):
    """Cache only findings and coverage, never file bodies, trees or alias-specific URLs."""
    try:
        files = {file.path: (file, oid) for file, oid in repo._tree_entries(commit)}
    except (ListingLimitError, UnsupportedPathError, UnsupportedContentError):
        return (Finding("inventory_unavailable", "info", "Cannot list this committed tree."),), 0

    findings = []
    if completed and not any(
        name.startswith("results/")
        and file.kind == FileKind.FILE
        and file.size > 0
        and name.rsplit("/", 1)[-1] not in {".gitkeep", ".keep", ".gitignore"}
        and not is_secret_path(name)
        for name, (file, _) in files.items()
    ):
        findings.append(
            Finding(
                "missing_results",
                "warning",
                "Marked completed, but no nonempty result file was found under results/.",
                "results/",
            )
        )

    batch = []
    for path, severity in DOCUMENTS.items():
        if path not in files:
            findings.append(Finding("missing_document", severity, f"Missing {path}.", path))
            continue
        file, oid = files[path]
        if file.kind == FileKind.FILE and file.size <= MAX_PREVIEW_BYTES:
            batch.append((path, oid, file.size))

    docs = dict(_texts(repo, batch)) if batch else {}
    for path, severity in DOCUMENTS.items():
        if path not in files:
            continue
        if path not in docs:
            findings.append(
                Finding(
                    "unreadable_document",
                    "info",
                    f"Could not check {path}. Expected regular UTF-8 text up to 256 KiB.",
                    path,
                )
            )
        elif not docs[path].strip():
            findings.append(Finding("empty_document", severity, f"{path} is empty.", path))

    used = sum(size for _, _, size in batch)
    directories = set()
    for name in files:
        parent = name.rpartition("/")[0]
        while parent and parent not in directories:
            directories.add(parent)
            parent = parent.rpartition("/")[0]

    seen = set()
    for path, text in docs.items():
        if any(len(line) > 8192 for line in text.split("\n")):
            findings.append(
                Finding("link_limit", "info", f"Skipped links in {path} due to long lines.", path)
            )
            continue
        for line, target in _links(text):
            if target in directories or (path, line, target) in seen:
                continue
            if target in files and files[target][0].kind == FileKind.FILE:
                continue
            if len(seen) >= MAX_LINK_ISSUES:
                findings.append(Finding("link_limit", "info", "Additional link findings omitted."))
                return tuple(findings), used
            seen.add((path, line, target))
            # An uninspectable subtree is not evidence of a broken link.
            prefix = target
            while prefix and prefix not in files:
                prefix = prefix.rpartition("/")[0]
            if prefix and files[prefix][0].kind != FileKind.FILE:
                findings.append(
                    Finding(
                        "unsupported_link",
                        "info",
                        "Link crosses a symlink or submodule.",
                        path,
                        line,
                        target[:512],
                    )
                )
            else:
                findings.append(
                    Finding(
                        "broken_link",
                        "error",
                        "Local link target is missing.",
                        path,
                        line,
                        target[:512],
                    )
                )
    return tuple(findings), used


def audit(repo: ResearchRepository, alias: str | None = None) -> dict[str, Any]:
    graph = repo.get_graph()
    findings = []
    revisions = {}
    incomplete = False
    used = 0
    for node in graph.nodes:
        if len(findings) >= MAX_FINDINGS or used >= MAX_BYTES:
            incomplete = True
            break
        exp = node.manifest.id
        commit = node.commit
        issues, size = _check_tip(repo, commit, node.manifest.status == ExperimentStatus.COMPLETED)
        used += size
        revisions[exp] = commit
        for issue in issues:
            if len(findings) >= MAX_FINDINGS:
                incomplete = True
                break
            if issue.code in {
                "inventory_unavailable",
                "unreadable_document",
                "unsupported_link",
                "link_limit",
            }:
                incomplete = True
            url = None
            if issue.path and issue.line:
                url = file_link(exp, commit, issue.path, issue.line, alias)
            findings.append({"experiment_id": exp, "commit": commit, "url": url, **asdict(issue)})

    levels = Counter(f["severity"] for f in findings)
    return {
        "counts": {
            "experiments": len(graph.nodes),
            "scanned": len(revisions),
            "affected": len({f["experiment_id"] for f in findings}),
            "errors": levels["error"],
            "warnings": levels["warning"],
            "info": levels["info"],
        },
        "incomplete": incomplete,
        "revisions": revisions,
        "findings": findings,
    }
