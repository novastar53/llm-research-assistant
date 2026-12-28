"""Read a snapshot of selected local graphs and resolve their explicit citations."""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Any

from pydantic import BaseModel, ConfigDict

from .errors import InvalidArgumentError, ScientistError
from .models import Experiment
from .repository import ResearchRepository


class CanvasQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    aliases: list[str]


def github_url(repo: ResearchRepository) -> str | None:
    """Expose only canonical GitHub paths, never raw remote URLs or credentials."""
    try:
        remote = repo.remote_url("origin")
    except InvalidArgumentError:
        return None
    match = re.fullmatch(
        r"(?:https://github[.]com/|git@github[.]com:|ssh://git@github[.]com/)"
        r"([a-zA-Z0-9-]+)/([a-zA-Z0-9_.-]+?)(?:[.]git)?/?",
        remote,
    )
    if not match or match[2] in {".", ".."}:
        return None
    return f"https://github.com/{match[1]}/{match[2]}"


def check_aliases(aliases: list[str], configured: dict) -> None:
    if len(aliases) < 2 or len(set(aliases)) != len(aliases):
        raise InvalidArgumentError("select at least two distinct repository aliases")
    if any(alias not in configured for alias in aliases):
        raise InvalidArgumentError("unknown repository alias")


def canvas(repositories: dict[str, ResearchRepository], aliases: list[str]) -> dict[str, Any]:
    """Only read selected aliases. Never follow a repository name from a manifest."""
    check_aliases(aliases, repositories)
    regions = []
    origins: dict[str, list[str]] = defaultdict(list)
    nodes: dict[str, dict[str, Experiment]] = {}
    for alias in aliases:
        repo = repositories[alias]
        origins["@" + alias].append(alias)
        try:
            origin = github_url(repo)
            if origin:
                origins[origin.removeprefix("https://").lower()].append(alias)
            graph = repo.get_graph()
        except ScientistError as exc:
            regions.append({"alias": alias, "error": exc.code})
            continue
        nodes[alias] = {node.manifest.id: node for node in graph.nodes}
        regions.append({"alias": alias, "graph": graph.model_dump(mode="json")})

    verified: dict[tuple[str, str, str], str] = {}

    def resolve(source: str, target: str, experiment: str, commit: str) -> str:
        if repositories[source].path == repositories[target].path:
            return "same_repository"
        if target not in nodes:
            return "unavailable"
        node = nodes[target].get(experiment)
        if node is None:
            return "missing_experiment"
        key = (target, experiment, commit)
        if key not in verified:
            try:
                repositories[target].verify_pin(node, commit)
            except InvalidArgumentError:
                verified[key] = "invalid_revision"
            except ScientistError:
                verified[key] = "unavailable"
            else:
                verified[key] = "verified"
        return verified[key]

    links = []
    for alias, experiments in nodes.items():
        for name, node in experiments.items():
            for ref in node.manifest.external_references:
                candidates = origins.get(ref.repository, [])
                target = candidates[0] if len(candidates) == 1 else None
                if target is None:
                    status = "ambiguous" if candidates else "unmatched"
                else:
                    status = resolve(alias, target, ref.experiment, ref.commit)
                links.append(
                    {
                        **ref.model_dump(),
                        "from_alias": alias,
                        "from_id": name,
                        "from_commit": node.commit,
                        "target_alias": target,
                        "status": status,
                    }
                )
    return {"repositories": regions, "links": links}
