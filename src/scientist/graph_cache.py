"""Bounded, process-local snapshots for the read-only Explorer."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field
from itertools import chain
from threading import Lock

from .git import Git
from .models import ExperimentGraph


def detached(graph: ExperimentGraph) -> ExperimentGraph:
    """Isolate mutable API results without a graph-sized deepcopy memo."""
    return ExperimentGraph(
        nodes=[node.model_copy(deep=True) for node in graph.nodes],
        edges=[edge.model_copy(deep=True) for edge in graph.edges],
    )


@dataclass
class Snapshot:
    graph: ExperimentGraph
    weight: int
    dates: dict[str, str] = field(default_factory=dict)


class GraphCache:
    """Keep one successful snapshot per repository, shared budget per server.

    The key is the repository's Git adapter, isolated even for two aliases of
    one path. A repository serializes its own refreshes. Never hold this
    shared lock during Git I/O or while measuring a snapshot.
    """

    def __init__(self, *, max_repos: int = 4, max_bytes: int = 4 * 1024 * 1024) -> None:
        if max_repos < 1 or max_bytes < 1:
            raise ValueError("graph cache limits must be positive")
        self._max_repos = max_repos
        self._max_bytes = max_bytes
        self._lock = Lock()
        self._recent: OrderedDict[Git, Snapshot] = OrderedDict()

    def get(self, key: Git) -> Snapshot | None:
        with self._lock:
            snapshot = self._recent.get(key)
            if snapshot is not None:
                self._recent.move_to_end(key)
            return snapshot

    def discard(self, key: Git) -> None:
        with self._lock:
            self._recent.pop(key, None)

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
        with self._lock:
            self._recent.pop(key, None)
            self._recent[key] = Snapshot(graph, weight, retained)
            while (
                len(self._recent) > self._max_repos
                or sum(item.weight for item in self._recent.values()) > self._max_bytes
            ):
                self._recent.popitem(last=False)
        return True
