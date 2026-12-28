"""Browser benchmark contracts that need neither Playwright nor an installed browser."""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from scientist.api import create_app


@pytest.fixture
def benchmark(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from benchmarks.explorer import browser

    return browser


def test_browser_fixture_serves_distinct_journals_at_sibling_tips(tmp_path, benchmark):
    repo = tmp_path / "lab"
    pair = benchmark.fixture(repo, 10)
    with TestClient(create_app(repo)) as client:
        graph = client.get("/api/graph").json()
        nodes = {n["manifest"]["id"]: n for n in graph["nodes"]}
        assert len(nodes) == 10
        assert nodes[pair[0]]["manifest"]["parents"] == nodes[pair[1]]["manifest"]["parents"]
        for name in pair:
            node = nodes[name]
            assert node["manifest"]["description"] == "Paired trial"
            file = client.get(
                f"/api/experiments/{name}/file",
                params={"path": "experiment.md", "commit": node["commit"]},
            ).json()
            assert file["commit"] == node["commit"]
            assert file["content"].startswith(f"# Journal for {name}\n")


def test_browser_report_uses_elapsed_frames_and_escapes_inline_data(tmp_path, benchmark):
    data = {
        "startup": 432,
        "selection": [17, 50, 19, 25],
        "pan": [10, 30],
        "zoom": [5, 15],
        "idle": {"cpu": 0.2},
        "heap": [{"seconds": 0.5, "mib": 20}, {"seconds": 30.75, "mib": 18}],
        "platform": "</script><script>unsafe()</script>",
    }
    page = benchmark.save_report(data, tmp_path)
    assert data["platform"] not in page.read_text()
    raw = json.loads((tmp_path / "results.json").read_text())
    assert raw["platform"] == data["platform"]
    assert raw["summary"] == {
        "startup_ms": 432,
        "selection_ms": 22,
        "pan_fps": 50,
        "zoom_fps": 100,
        "idle_cpu_percent": 0.2,
        "heap_mib": 20,
        "growth_mib": -2,
        "elapsed_seconds": 30.25,
    }
