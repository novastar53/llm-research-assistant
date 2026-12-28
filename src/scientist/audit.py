"""Advisory health checks on committed experiment tips, without worktree reads."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from html import unescape
from posixpath import normpath
from typing import Any
from urllib.parse import unquote

from .errors import (
    GitError,
    InvalidArgumentError,
    ListingLimitError,
    ScientistError,
    UnsupportedContentError,
    UnsupportedPathError,
)
from .freshness import newer_results
from .models import ExperimentStatus, FileKind
from .recent import RepositoryReads
from .repository import MAX_PREVIEW_BYTES, ResearchRepository
from .search import _texts, file_link
from .secret_paths import is_secret_path

DOCUMENTS = {"experiment.md": "warning", "references.md": "warning", "blog.md": "info"}
DEFAULT_INACTIVE_DAYS = 30
MAX_INACTIVE_DAYS = 3650
PLACEHOLDERS = {".gitkeep", ".keep", ".gitignore"}
MAX_FINDINGS = 2500
MAX_LINK_ISSUES = 100
MAX_BYTES = 16 * 1024 * 1024

# Only unambiguous single-line inline Markdown links and images. Leave unusual
# syntax alone. Accept angle-delimited paths, one nested pair and optional titles.
_LINK = re.compile(
    r"""(?<!\\)\[(?P<label>[^\]\n]{0,512})\]\(\s*(?:<([^<>]+)>|((?:[^()\s<>]|\([^()\s]*\))+))"""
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
    evidence_commit: str | None = None
    parent_id: str | None = None
    parent_pin: str | None = None
    run_id: str | None = None
    last_commit_at: str | None = None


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
            raw = unescape(link[2] or link[3])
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
                yield number, path, link["label"]


tip_cache = RepositoryReads(256)


@tip_cache.memoize
def _check_tip(
    repo: ResearchRepository, commit: str, experiment_id: str, completed: bool, shallow: bool
):
    """Cache findings and exact run identifiers, never bodies, trees or alias-specific URLs."""
    try:
        files = {file.path: (file, oid) for file, oid in repo._tree_entries(commit)}
    except (ListingLimitError, UnsupportedPathError, UnsupportedContentError):
        return (
            (Finding("inventory_unavailable", "info", "Cannot list this committed tree."),),
            0,
            None,
        )

    findings = []
    results = {
        name
        for name, (file, _) in files.items()
        if name.startswith("results/")
        and file.kind == FileKind.FILE
        and file.size > 0
        and name.rsplit("/", 1)[-1] not in PLACEHOLDERS
        and not is_secret_path(name)
    }
    # Match complete directory components. A filename, prefix or source SHA alone
    # cannot distinguish repeated executions of the same commit.
    recorded = {name.split("/", 2)[1] for name in results if name.count("/") >= 2}
    if completed and not results:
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
    documents = {path for path in ("experiment.md", "blog.md") if docs.get(path, "").strip()}
    if results and documents:
        changes, partial = {}, shallow
        if not shallow:
            changes, partial = newer_results(repo, commit, experiment_id, results, documents)
        if partial:
            findings.append(
                Finding(
                    "history_limited",
                    "info",
                    "Cannot compare edits. History is shallow, limited or unavailable.",
                )
            )
        for path, evidence in changes.items():
            findings.append(
                Finding(
                    "journal_behind" if path == "experiment.md" else "blog_behind",
                    "info",
                    f"Results changed in {evidence[:10]} after the last edit to {path}.",
                    path,
                    evidence_commit=evidence,
                )
            )

    directories = set()
    for name in files:
        parent = name.rpartition("/")[0]
        while parent and parent not in directories:
            directories.add(parent)
            parent = parent.rpartition("/")[0]

    seen = set()
    journal_checked = "experiment.md" not in files or "experiment.md" in docs
    for path, text in docs.items():
        if any(len(line) > 8192 for line in text.split("\n")):
            if path == "experiment.md":
                journal_checked = False
            findings.append(
                Finding("link_limit", "info", f"Skipped links in {path} due to long lines.", path)
            )
            continue
        for line, target, label in _links(text):
            if (
                path == "experiment.md"
                and label.startswith("rex:")
                and target in files
                and files[target][0].kind == FileKind.FILE
                and files[target][0].size > 0
                and target not in DOCUMENTS
                and target != "experiment.json"
                and target.rsplit("/", 1)[-1] not in PLACEHOLDERS
            ):
                recorded.add(label[4:])
            if target in directories or (path, line, target) in seen:
                continue
            if target in files and files[target][0].kind == FileKind.FILE:
                continue
            if len(seen) >= MAX_LINK_ISSUES:
                findings.append(Finding("link_limit", "info", "Additional link findings omitted."))
                return tuple(findings), used, None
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
    return tuple(findings), used, frozenset(recorded) if journal_checked else None


RunReader = Callable[[], dict[str, Any]]


def _run_snapshot(repo: ResearchRepository, heads: dict[str, str], read: RunReader):
    """Only use verified run summaries associated with this exact graph snapshot."""
    try:
        # rex verifies original objects. Avoid comparing against a local replacement tree.
        if repo._git.use_replace_refs and repo._git.for_each_ref("refs/replace/"):
            return {}, {"status": "replaced"}
        data = read()
        if repo.experiment_heads() != heads:
            return {}, {"status": "changed"}
    except ScientistError:
        return {}, {"status": "unavailable"}
    runs = {}
    unknown = data["unverified_count"]
    for row in data["runs"]:
        if row.get("stale") or not row["state"] or row["state"] == "unknown":
            unknown += 1
        elif row["state"] == "completed":
            key = row["run_id"]
            if (
                row["exit_status"] != 0
                or not key
                or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,255}", key)
            ):
                unknown += 1
                continue
            runs.setdefault(row["experiment_id"], []).append((key, row["source_commit"]))
    pending, overflow = data["pending_count"], data["overflow_count"]
    return runs, {
        "status": "partial" if pending or overflow or unknown else "checked",
        "pending": pending,
        "overflow": overflow,
        "unverified": unknown,
        "checked": 0,
    }


def audit(
    repo: ResearchRepository,
    alias: str | None = None,
    *,
    inactive_days: int = DEFAULT_INACTIVE_DAYS,
    read_runs: RunReader | None = None,
) -> dict[str, Any]:
    if type(inactive_days) is not int or not 1 <= inactive_days <= MAX_INACTIVE_DAYS:
        raise InvalidArgumentError(f"inactive_days must be between 1 and {MAX_INACTIVE_DAYS}")
    graph = repo.get_graph()
    heads = {node.manifest.id: node.commit for node in graph.nodes}
    dates = (
        repo.commit_dates(graph)
        if any(node.manifest.status == ExperimentStatus.IN_PROGRESS for node in graph.nodes)
        else {}
    )
    shallow = repo._git.run_checked("rev-parse", "--is-shallow-repository").strip() == b"true"
    runs, coverage = _run_snapshot(repo, heads, read_runs) if read_runs else ({}, {"status": "off"})
    cutoff = datetime.now(UTC) - timedelta(days=inactive_days)
    findings = []
    revisions = {}
    incomplete = coverage["status"] not in {"checked", "off"}
    used = 0
    for node in graph.nodes:
        if len(findings) >= MAX_FINDINGS or used >= MAX_BYTES:
            incomplete = True
            break
        exp = node.manifest.id
        commit = node.commit
        completed = node.manifest.status == ExperimentStatus.COMPLETED
        try:
            cached, size, recorded = _check_tip(repo, commit, exp, completed, shallow)
        except GitError:
            # Don't cache a transient history failure under the normal cache key.
            if shallow:
                raise
            cached, size, recorded = _check_tip(repo, commit, exp, completed, True)
        issues = list(cached)
        used += size
        revisions[exp] = commit
        # These facts can change without changing the child's commit.
        for parent in node.manifest.parents:
            head = heads[parent.id]
            if parent.commit != head:
                issues.append(
                    Finding(
                        "parent_advanced",
                        "info",
                        f"Parent {parent.id} advanced from pin {parent.commit[:10]} "
                        f"to {head[:10]}.",
                        parent_id=parent.id,
                        parent_pin=parent.commit,
                        evidence_commit=head,
                    )
                )
        if node.manifest.status == ExperimentStatus.IN_PROGRESS:
            try:
                last = datetime.fromisoformat(dates[commit])
                if last <= cutoff:
                    issues.append(
                        Finding(
                            "inactive",
                            "info",
                            f"In progress with no commit for at least {inactive_days} days. "
                            f"Last commit on {last.date().isoformat()}.",
                            last_commit_at=dates[commit],
                        )
                    )
            except (KeyError, ValueError, TypeError):
                issues.append(Finding("history_limited", "info", "Cannot read tip date."))
        for key, source in runs.get(exp, []):
            if recorded is None:
                coverage["status"] = "partial"
                incomplete = True
                break
            coverage["checked"] += 1
            if key not in recorded:
                issues.append(
                    Finding(
                        "unlinked_run",
                        "info",
                        f"Completed run {key} has no matching result folder or journal link. "
                        "Evidence may be stored elsewhere.",
                        run_id=key,
                        evidence_commit=source,
                    )
                )
        for issue in issues:
            if len(findings) >= MAX_FINDINGS:
                incomplete = True
                break
            if issue.code in {
                "inventory_unavailable",
                "unreadable_document",
                "unsupported_link",
                "link_limit",
                "history_limited",
            }:
                incomplete = True
            url = None
            if issue.path and (issue.line or issue.code in {"journal_behind", "blog_behind"}):
                url = file_link(exp, commit, issue.path, issue.line, alias)
            findings.append({"experiment_id": exp, "commit": commit, "url": url, **asdict(issue)})

    if runs.keys() - revisions.keys():
        coverage["status"] = "partial"
        incomplete = True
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
        "inactive_days": inactive_days,
        "run_check": coverage,
        "incomplete": incomplete,
        "revisions": revisions,
        "findings": findings,
    }
