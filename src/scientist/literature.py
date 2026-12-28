"""On-demand, offline literature discovery over commit-pinned Git trees."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import cache, lru_cache
from typing import Any
from urllib.parse import quote, unquote

from .errors import ListingLimitError, UnsupportedPathError
from .models import FileKind
from .repository import MAX_PREVIEW_BYTES, ResearchRepository
from .search import file_link
from .secret_paths import is_secret_path

MAX_BYTES = 8 * 1024 * 1024
MAX_ENTRIES = 5000
MAX_LINE = 4096

_ARXIV = re.compile(
    r"(?i)(?:\barxiv\s*:\s*|https?://(?:www\.)?arxiv\.org/(?:abs|pdf)/)"
    r"(\d{4}\.\d{4,5}|[a-z][a-z.-]*/\d{7})(v[1-9]\d*)?(?:\.pdf)?(?![\w/])"
)
_DOI = re.compile(r"(?i)(?<![\w.])10\.\d{4,9}/[-._;()/:a-z0-9+%]+")
_LINK = re.compile(r"\[([^\]\n]{0,512})\]\(([^)\n]{1,2048})\)")
_LABEL = re.compile(r"(?i)^\[?(R\d+)\]?(?:[.:)]|\s+[-\u2013\u2014])?\s+")
_FIELD = re.compile(
    r"(?i)^(?:source|doi|arxiv|pdf|authors?|year|link|claim|outcome|evidence|"
    r"relationship[s]?|version|notes?)\s*:"
)
_ROLE = re.compile(r"(?i)^(?:\*\*relationships?:?\*\*\s*:?|relationships?\s*:)\s*(.*)$")
_ROLES = {
    "reproduces": "reproduction",
    "replicates": "replication",
    "extends": "extension",
    "validates": "validation",
    "implements": "implementation",
    "challenges": "critique",
    "background": "background",
    "theoretical foundation": "theoretical foundation",
    "alternative methodology": "alternative methodology",
    "baseline": "baseline",
    "inspiration": "inspiration",
    "method": "method",
}
_ROLES.update({role: role for role in _ROLES.values()})


@dataclass
class Block:
    line: int
    title: str
    label: str
    lines: list[str]
    structured: bool

    def identifiers(self) -> dict[str, set[str]]:
        # Ignore citations in notes about outcomes, claims or data.
        source = [
            line
            for line in self.lines
            if not re.match(r"(?i)^(?:evidence|outcome|claim|notes?)\s*:", line.replace("**", ""))
        ]
        return _identifiers("\n".join(source))


def _blocks(text: str) -> list[Block]:
    """Recognize headings, bold R-labels, numbered lists and plain Markdown links."""
    blocks: list[Block] = []
    current = None
    fence = ""
    comment = False
    for number, raw in enumerate(text.split("\n"), 1):
        line = raw.strip()
        if fence:
            if line.startswith(fence):
                fence = ""
            continue
        if comment or "<!--" in line:
            comment = "-->" not in line
            continue
        if line.startswith(("\x60\x60\x60", "~~~")):
            fence = line[:3]
            continue
        if not line or line.startswith(">"):
            continue
        heading = re.match(r"^#{1,6}\s+", line)
        bullet = re.match(r"^(?:[-*+]|\d+[.)])\s+", line)
        start = heading or bullet
        body = line[start.end() :] if start else line
        plain = body.replace("**", "").strip()
        label = _LABEL.match(plain)
        if heading and plain.lower() in {"references", "bibliography", "literature map", "papers"}:
            current = None
            continue
        if plain.lower().rstrip(".") == "no references identified yet":
            continue
        if (
            current is None
            or heading
            or label
            or (bullet and not (_FIELD.match(plain) or _ROLE.match(body)))
            or (not current.structured and re.match(r"(?i)^(?:https?://|arxiv:|doi:|\[)", plain))
        ):
            title = plain[label.end() :] if label else plain
            current = Block(
                number, title, label[1].upper() if label else "", [], bool(heading or label)
            )
            blocks.append(current)
        if len(blocks) > MAX_ENTRIES:
            break
        current.lines.append(body)
    return blocks


def _roles(block: Block, issues: list[str]) -> list[str]:
    declarations = set()
    for line in block.lines:
        match = _ROLE.match(line)
        if not match:
            continue
        # Consume only the explicit field. Prose and outcomes never establish a role.
        value = re.split(r"\.(?:\s|$)", match[1].lower(), maxsplit=1)[0].replace("**", "")
        parts = [part.strip() for part in re.split(r",\s*(?:and\b)?|;|&|\band\b", value)]
        if not all(part in _ROLES for part in parts):
            issues.append("Unrecognized relationship")
            continue
        declarations.add(tuple(sorted({_ROLES[part] for part in parts})))
    if len(declarations) > 1:
        issues.append("Conflicting relationships")
        return []
    return list(next(iter(declarations), ()))


def _identifiers(text: str) -> dict[str, set[str]]:
    # Keep cited versions on individual occurrences, group on the arXiv work ID.
    ids: dict[str, set[str]] = defaultdict(set)
    for match in _ARXIV.finditer(text):
        base = match[1].lower()
        ids["arxiv:" + base].add("https://arxiv.org/abs/" + base + (match[2] or "").lower())
    for match in _DOI.finditer(text):
        doi = unquote(match[0]).lower().rstrip(".,;")
        extra = max(0, doi.count(")") - doi.count("("))
        if extra:
            doi = doi[: max(len(doi.rstrip(")")), len(doi) - extra)]
        if re.fullmatch(r"10\.\d{4,9}/[-._;()/:a-z0-9+]+", doi):
            ids["doi:" + doi].add("https://doi.org/" + quote(doi, safe="/"))
    return ids


def _local(target: str) -> str | None:
    path = unquote(target.strip("<>").split("#", 1)[0]).removeprefix("./")
    if (
        not path
        or ":" in path
        or "\\" in path
        or "\x00" in path
        or any(part in {"", ".", ".."} for part in path.split("/"))
        or is_secret_path(path)
    ):
        return None
    return path


def _title(block: Block, ids: dict[str, set[str]]) -> str:
    title = _LINK.sub(r"\1", block.title).strip()
    if _FIELD.match(title) or title.startswith(("http://", "https://")):
        title = ""
    return (title or next(iter(ids), "Untitled reference"))[:300]


def _linked_pdfs(block: Block, files: dict[str, str], issues: list[str]) -> list[str]:
    pdfs = []
    for line in block.lines:
        for match in _LINK.finditer(line):
            target = match[2]
            if target.lower().startswith(("https://", "http://")):
                continue
            path = _local(target)
            if line.replace("**", "").lower().startswith("evidence:"):
                if path not in files:
                    issues.append("Missing or unsupported evidence")
                continue
            if target.split("#")[0].lower().rstrip(">").endswith(".pdf"):
                if path in files:
                    pdfs.append(path)
                else:
                    issues.append("Missing or unsupported PDF")
    if len(set(pdfs)) > 1:
        issues.append("Multiple PDF targets")
    return sorted(set(pdfs))


def _occurrence(
    block: Block,
    files: dict[str, str],
    inherited: set[str],
    parent_roles: set[tuple[str, str]],
    duplicate: bool,
) -> dict[str, Any]:
    text = "\n".join(block.lines)
    ids = block.identifiers()
    issues: list[str] = []
    roles = _roles(block, issues)
    if len(ids) > 1 and not block.structured:
        issues.append("Unclear identifier pairing")
    if duplicate:
        issues.append("Repeated reference label")
    if any(n > 1 for n in Counter(key.split(":")[0] for key in ids).values()):
        issues.append("Multiple paper identifiers")
    pdfs = _linked_pdfs(block, files, issues)
    pdf_ids = {"pdf:" + files[path] for path in pdfs}
    if not ids and len(pdf_ids) == 1:
        ids[next(iter(pdf_ids))] = set()
    if not ids:
        issues.append("No unique identifier")
    if " ".join(text.split()) in inherited:
        issues.append("Unchanged entry from a pinned parent")
    elif any((key, role) in parent_roles for key in ids.keys() | pdf_ids for role in roles):
        issues.append("Same relationship as a pinned parent")
    return {
        "title": _title(block, ids),
        "label": block.label,
        "line": block.line,
        "identifiers": list(ids),
        "links": sorted({link for links in ids.values() for link in links}),
        "pdfs": pdfs,
        "excerpt": " ".join(text.split())[:500],
        "issues": sorted(set(issues)),
        "roles": roles,
    }


def _group(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    # Accept a DOI/arXiv pairing only if it is unambiguous in both directions.
    pairs: dict[str, set[str]] = defaultdict(set)
    for row in rows:
        ids = row["identifiers"]
        if (
            len(ids) == 2
            and "Unclear identifier pairing" not in row["issues"]
            and {key.split(":")[0] for key in ids} == {"arxiv", "doi"}
        ):
            a, b = ids
            pairs[a].add(b)
            pairs[b].add(a)
    aliases = {}
    for identifier, matches in pairs.items():
        if len(matches) == 1:
            other = next(iter(matches))
            if pairs[other] == {identifier}:
                aliases[identifier] = min(identifier, other)

    groups: dict[str, dict[str, Any]] = {}
    for row in rows:
        ids = row["identifiers"]
        key = f"entry:{row['experiment_id']}:{row['line']}"
        if len(ids) == 1:
            key = aliases.get(ids[0], ids[0])
        elif len(ids) == 2 and "Unclear identifier pairing" not in row["issues"]:
            first, second = ids
            if second in pairs.get(first, set()):
                if first in aliases:
                    key = aliases[first]
                else:
                    row["issues"].append("Conflicting identifier pairing")
        group = groups.setdefault(key, {"id": key, "title": row["title"], "references": []})
        if group["title"].startswith(("arxiv:", "doi:")):
            group["title"] = row["title"]
        group["references"].append(row)
    for group in groups.values():
        # One source may serve several roles. Separate entries with differing
        # declarations need review, while one explicit multi-role field is valid.
        declarations: dict[str, set[tuple[str, ...]]] = defaultdict(set)
        for row in group["references"]:
            if row["roles"]:
                declarations[row["experiment_id"]].add(tuple(row["roles"]))
        for row in group["references"]:
            if len(declarations[row["experiment_id"]]) > 1:
                row["issues"].append("Different declarations for this paper in one experiment")
            if row["issues"]:
                row["status"] = "review"
                row["roles"] = []
            else:
                row["status"] = "explicit" if row["roles"] else "unspecified"
    return sorted(groups.values(), key=lambda item: (item["title"].casefold(), item["id"]))


def literature(repo: ResearchRepository, alias: str | None = None) -> dict[str, Any]:
    """Read each tip and each pinned parent from Git, without any network lookups."""
    graph = repo.get_graph()
    rows: list[dict[str, Any]] = []
    problems = []
    used = 0
    incomplete = False

    @cache
    def bibliography(commit: str) -> tuple[list[Block], str]:
        nonlocal used
        entry = repo._git.ls_tree_entry(commit, "references.md")
        if entry is None:
            return [], "Missing references.md"
        mode, kind, oid, size = entry
        if kind != "blob" or mode not in {"100644", "100755"}:
            return [], "Unsupported references.md"
        if size > MAX_PREVIEW_BYTES or used + size > MAX_BYTES:
            return [], "Bibliography exceeds scan budget"
        used += size
        try:
            text = repo._git.cat_file_bytes("blob", oid).decode("utf-8")
        except UnicodeDecodeError:
            return [], "Unsupported references.md"
        if "\x00" in text or any(len(line) > MAX_LINE for line in text.split("\n")):
            return [], "Binary or oversized bibliography line"
        return _blocks(text), ""

    @lru_cache(maxsize=8)
    def inventory(commit: str) -> dict[str, str] | None:
        try:
            return {
                f.path: oid
                for f, oid in repo._tree_entries(commit)
                if f.kind == FileKind.FILE and _local(f.path) == f.path
            }
        except (ListingLimitError, UnsupportedPathError):
            return None

    for node in graph.nodes:
        if len(rows) >= MAX_ENTRIES:
            incomplete = True
            break
        experiment = node.manifest.id
        commit = node.commit
        source = {"experiment_id": experiment, "commit": commit}
        blocks, problem = bibliography(commit)
        if problem:
            problems.append({**source, "reason": problem})
            incomplete |= problem != "Missing references.md"
        files = inventory(commit)
        if files is None:
            problems.append({**source, "reason": "File inventory unavailable"})
            incomplete = True
            files = {}
        inherited = set()
        parent_roles = set()
        uncertain = False
        for parent in node.manifest.parents:
            previous, error = bibliography(parent.commit)
            if error and error != "Missing references.md":
                uncertain = incomplete = True
            for block in previous:
                text = " ".join(block.lines)
                inherited.add(" ".join(text.split()))
                roles = _roles(block, [])
                if not roles:
                    continue
                keys = set(block.identifiers())
                # Compare by blob even when the child renamed a paper or edited the citation.
                if ".pdf" in text.lower():
                    parent_files = inventory(parent.commit)
                    if parent_files is None:
                        uncertain = incomplete = True
                    else:
                        keys.update(
                            "pdf:" + parent_files[path]
                            for path in _linked_pdfs(block, parent_files, [])
                        )
                parent_roles.update((key, role) for key in keys for role in roles)
        counts = Counter(b.label for b in blocks if b.label)
        linked = set()
        for block in blocks:
            if len(rows) >= MAX_ENTRIES:
                incomplete = True
                break
            row = _occurrence(block, files, inherited, parent_roles, counts[block.label] > 1)
            if uncertain and row["roles"]:
                row["issues"].append("Pinned parent bibliography or file inventory unavailable")
            linked.update(row["pdfs"])
            rows.append(
                {
                    **source,
                    **row,
                    "url": file_link(experiment, commit, "references.md", block.line, alias),
                }
            )
        for path, oid in files.items():
            if (
                not path.startswith("papers/")
                or not path.lower().endswith(".pdf")
                or path in linked
            ):
                continue
            if len(rows) >= MAX_ENTRIES:
                incomplete = True
                break
            rows.append(
                {
                    **source,
                    "title": path.rsplit("/", 1)[-1],
                    "label": "",
                    "line": None,
                    "url": None,
                    "identifiers": ["pdf:" + oid],
                    "links": [],
                    "pdfs": [path],
                    "excerpt": path,
                    "issues": [],
                    "roles": [],
                }
            )

    papers = _group(rows)
    statuses = Counter(row["status"] for row in rows)
    return {
        "papers": papers,
        "problems": problems,
        "incomplete": incomplete,
        "counts": {
            "experiments": len(graph.nodes),
            "papers": len(papers),
            "references": len(rows),
            "explicit": statuses["explicit"],
            "unspecified": statuses["unspecified"],
            "review": statuses["review"],
            "missing": sum(p["reason"] == "Missing references.md" for p in problems),
        },
    }
