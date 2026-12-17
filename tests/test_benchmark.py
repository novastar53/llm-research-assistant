"""Mocked tests for the reusable copilot evaluation harness (no Ollama needed)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "benchmarks" / "copilot"))

from fixture import build_fixture
from run_eval import _score_item, _summarize

from scientist.chat import ChatResponse, ChatSource, ChatUsage
from scientist.errors import NotFoundError
from scientist.repository import ResearchRepository

QUESTIONS_PATH = (
    Path(__file__).resolve().parent.parent / "benchmarks" / "copilot" / "questions.json"
)


def test_fixture_and_35_question_dataset(tmp_path: Path) -> None:
    info = build_fixture(tmp_path)
    repo = ResearchRepository(info.repo_path)
    graph = repo.get_graph()
    assert {n.manifest.id for n in graph.nodes} == {
        "baseline",
        "double-q",
        "gaussian",
        "joint-study",
    }
    joint = repo.get_experiment("joint-study")
    assert {p.id for p in joint.manifest.parents} == {"double-q", "gaussian"}
    with pytest.raises(NotFoundError):
        repo.read_text("baseline", "experiment.md", commit=info.commits["baseline_initial"])

    questions = json.loads(QUESTIONS_PATH.read_text(encoding="utf-8"))
    assert len(questions) == 35
    assert len({q["id"] for q in questions}) == 35
    categories = {q["category"] for q in questions}
    assert categories == {
        "numerical_evidence",
        "historical_revisions",
        "sibling_comparisons",
        "repo_wide_synthesis",
        "literature_discovery",
        "missing_evidence",
    }
    for q in questions:
        if q["revision"] and q["revision"] != "head":
            assert q["revision"] in info.commits


def test_score_item_and_summarize() -> None:
    item = {
        "id": "q1",
        "category": "numerical_evidence",
        "expected_facts": ["214.7", "0.18"],
        "expected_sources": [{"experiment_id": "double-q", "path": "experiment.md"}],
    }
    response = ChatResponse(
        answer="Mean return 214.7 with bias 0.18.",
        sources=[
            ChatSource(experiment_id="double-q", commit="a" * 40, path="experiment.md"),
            ChatSource(experiment_id="baseline", commit="b" * 40, path="blog.md"),
        ],
        steps=2,
        usage=ChatUsage(prompt_tokens=100, completion_tokens=20, total_tokens=120),
    )
    scored = _score_item(item, response)
    assert scored["correct"] is True
    assert scored["citation_precision"] == 0.5
    assert scored["citation_recall"] == 1.0
    scored["latency_s"] = 4.2
    summary = _summarize([scored])
    assert summary["completion_rate"] == 1.0
    assert summary["tokens"]["total"] == 120
