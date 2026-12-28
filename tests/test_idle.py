"""Cache budget, inactivity and long-session regressions."""

import gc
import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock
from weakref import ref

import pytest
from conftest import add_experiment, advance_branch
from fastapi.testclient import TestClient

from scientist import monitor, recent
from scientist.api import create_app
from scientist.audit import audit
from scientist.graph_cache import GraphCache
from scientist.repository import ResearchRepository
from scientist.timeline import TimelineQuery, timeline


def test_expiry_respects_access_order_and_releases_weight(monkeypatch):
    now = 0
    monkeypatch.setattr(recent, "monotonic", lambda: now)
    cache = recent.RecentCache(3, budget=10)
    cache.put("a", "first", 5)
    cache.put("b", "second", 5)
    now += 60
    assert cache.get("a") == "first"
    now = recent.IDLE_SECONDS
    cache.expire()
    assert cache.get("b") is None
    assert cache.put("c", "third", 5)
    assert cache.get("a") == "first"
    assert not cache.put("a", "oversized", 11)
    assert cache.get("a") is None
    assert cache.pop("c") == "third"
    assert cache.get("c") is None


def test_monitor_budget_reweighs_snapshots_and_evicts_whole_checkouts(monkeypatch):
    now = 0
    monkeypatch.setattr(recent, "monotonic", lambda: now)
    monkeypatch.setattr(monitor, "MAX_RECORDS", 3)
    caches = monitor.RunCaches()

    def read(self, path, experiment_id, recheck):
        previous = list(self.records)
        self._sync({key: {} for key in recheck}, "rex")
        if experiment_id == "fail":
            raise RuntimeError
        return previous

    monkeypatch.setattr(monitor.RunCache, "read", read)
    a, b, c = map(Path, "abc")
    assert caches.read(a, None, ["a"]) == []
    assert caches.read(b, None, ["b"]) == []
    assert caches.read(a, None, ["a"]) == ["a"]
    assert caches.read(c, None, ["c", "d"]) == []
    assert caches.read(a, None, ["a"]) == ["a"]
    assert caches.read(b, None, ["b"]) == []
    with pytest.raises(RuntimeError):
        caches.read(b, "fail", ["b", "e", "f"])
    assert caches.read(b, None, ["b"]) == ["b", "e", "f"]
    assert caches.read(a, None, ["a"]) == []
    now += recent.IDLE_SECONDS
    assert caches.read(a, None, ["a"]) == []


def test_head_checks_release_idle_snapshots_and_next_access_rebuilds(repo, monkeypatch):
    now = recent.monotonic()
    monkeypatch.setattr(recent, "monotonic", lambda: now)
    add_experiment(repo, "one")
    app = create_app(repo)
    research = app.state.repo
    with TestClient(app) as client:
        graph = client.get("/api/graph").json()
        snapshot = ref(research._graph_cache.get(research._git))
        assert snapshot() is not None
        now += recent.IDLE_SECONDS
        client.get("/api/heads").raise_for_status()
        assert snapshot() is None
        assert client.get("/api/graph").json() == graph
        now += recent.IDLE_SECONDS
        new = advance_branch(repo, "experiments/one", "notes.txt", "updated")
        assert client.get("/api/graph").json()["nodes"][0]["commit"] == new


def test_audit_and_timeline_do_not_keep_closed_repositories_alive(repo):
    add_experiment(repo, "one")
    research = ResearchRepository(repo, graph_cache=GraphCache())
    reference = ref(research)
    audit(research)
    timeline(research, TimelineQuery())
    del research
    gc.collect()
    assert reference() is None


def test_cached_reads_expire_and_do_not_remember_errors(monkeypatch):
    now = 0
    monkeypatch.setattr(recent, "monotonic", lambda: now)
    cache = recent.RepositoryReads(1)
    repo = GraphCache()
    read = Mock(side_effect=[ValueError(), ("one",), ("two",)])
    cached = cache.memoize(read)
    with pytest.raises(ValueError):
        cached(repo)
    assert cached(repo) == cached(repo) == ("one",)
    now += recent.IDLE_SECONDS
    assert cached(repo) == ("two",)


def test_session_benchmark_reports_each_cycle():
    script = Path(__file__).resolve().parents[1] / "benchmarks/git_reads/session.py"
    report = json.loads(
        subprocess.check_output(
            [sys.executable, str(script), "--nodes", "3", "--repos", "5", "--rounds", "2"],
            timeout=60,
        )
    )
    runs = report["synthetic_runs"]
    assert runs["separate"]["registrations"] == 15000
    assert runs["shared"]["registrations"] == 9000
    assert len(report["rounds"]) == 2
    for sample in [report["warmup"], *report["rounds"]]:
        assert 0 < sample["retained_bytes"] <= sample["peak_bytes"]
    assert report["growth_bytes"] == (
        report["rounds"][-1]["retained_bytes"] - report["warmup"]["retained_bytes"]
    )
