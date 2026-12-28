"""Bounded, process-local snapshots for the read-only Explorer."""

from __future__ import annotations

from dataclasses import dataclass, field
from itertools import chain

from .git import Git
from .models import ExperimentGraph
from .recent import RecentCache


def detached(graph: ExperimentGraph) -> ExperimentGraph:
    """Isolate mutable API results without a graph-sized deepcopy memo."""
    return ExperimentGraph(
        nodes=[node.model_copy(deep=True) for node in graph.nodes],
        edges=[edge.model_copy(deep=True) for edge in graph.edges],
    )


@dataclass
class Snapshot:
    graph: ExperimentGraph
    dates: dict[str, str] = field(default_factory=dict)


class GraphCache:
    """Keep one successful snapshot per repository, shared budget per server.

    The key is the repository's Git adapter, isolated even for two aliases of
    one path. A repository serializes its own refreshes. Never hold this
    shared lock during Git I/O or while measuring a snapshot.
    """

    def __init__(self, *, max_repos: int = 4, max_bytes: int = 4 * 1024 * 1024) -> None:
        self._max_bytes = max_bytes
        self._recent = RecentCache[Git, Snapshot](max_repos, budget=max_bytes)

    def get(self, key: Git) -> Snapshot | None:
        return self._recent.get(key)

    def expire(self) -> None:
        self._recent.expire()

    def discard(self, key: Git) -> None:
        self._recent.pop(key)

    def store(self, key: Git, graph: ExperimentGraph, previous: Snapshot | None) -> bool:
        # Use serialized metadata as a size proxy. Stop before serializing a
        # whole oversized graph. Reserve space for commit IDs and dates.
        weight = 128 * len(graph.nodes)
        for item in chain(graph.nodes, graph.edges):
            weight += len(item.model_dump_json().encode())
            if weight > self._max_bytes:
                self.discard(key)
                return False
        dates = previous.dates if previous else {}
        retained = {n.commit: dates[n.commit] for n in graph.nodes if n.commit in dates}
        return self._recent.put(key, Snapshot(graph, retained), weight)
