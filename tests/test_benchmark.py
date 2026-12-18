"""Mocked tests for the reusable copilot evaluation harness (no Ollama needed)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "benchmarks" / "copilot"))

from fixture import build_fixture
from run_eval import _check_answer, _score_item, _summarize

from scientist.chat import ChatResponse, ChatSource, ChatToolCallInfo, ChatUsage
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

    # Parent HEAD advanced after children pinned the earlier baseline commit.
    baseline_pinned = info.commits["baseline_pinned"]
    baseline_head = info.commits["baseline_head"]
    double_q = repo.get_experiment("double-q")
    gaussian = repo.get_experiment("gaussian")
    assert double_q.manifest.parents[0].commit == baseline_pinned
    assert gaussian.manifest.parents[0].commit == baseline_pinned
    assert baseline_head != baseline_pinned
    assert "0.41" in repo.read_text("baseline", "experiment.md", commit=baseline_pinned).content
    assert "0.38" in repo.read_text("baseline", "experiment.md", commit=baseline_head).content
    with pytest.raises(NotFoundError):
        repo.read_text("baseline", "experiment.md", commit=info.commits["baseline_initial"])
    for missing in ("gaussian", "joint-study"):
        with pytest.raises(NotFoundError):
            repo.read_text(missing, "results/summary.json")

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
        for source in q["expected_sources"]:
            for entry in source.get("any_of", [source]):
                assert entry["commit"] == "head" or entry["commit"] in info.commits


def test_typed_checks_reject_substring_false_positives() -> None:
    assert _check_answer({"type": "numeric", "value": 214.7}, "return 214.7.") is True
    assert _check_answer({"type": "numeric", "value": 214.7}, "return 1214.75") is False
    assert _check_answer({"type": "numeric", "value": 4}, "return 214.7 across 4 nodes") is True
    assert _check_answer({"type": "numeric", "value": 4}, "return 241.9") is False
    assert _check_answer({"type": "text", "value": "baseline"}, "Baseline improved") is True
    assert _check_answer({"type": "text", "value": "baseline"}, "baselines improved") is False
    assert _check_answer({"type": "regex", "value": r"\bno\b"}, "No, there is no file") is True
    assert _check_answer({"type": "regex", "value": r"\bno\b"}, "notable gains") is False


def test_signed_numeric_matching_and_case_insensitive_negative_checks() -> None:
    check = {"type": "numeric", "value": 0.18}
    assert _check_answer(check, "bias 0.18 (+0.18)") is True
    assert _check_answer(check, "bias -0.18") is False
    assert _check_answer(check, "bias \u22120.18") is False
    assert _check_answer({"type": "numeric", "value": -0.18}, "bias \u22120.18") is True
    assert _check_answer({"type": "numeric", "value": -0.18}, "bias 0.18") is False

    # Negative-answer regex checks are case-insensitive by default.
    assert _check_answer({"type": "regex", "value": r"\bno\b"}, "NO") is True
    assert _check_answer({"type": "regex", "value": r"\byes\b"}, "YES") is True
    assert (
        _check_answer({"type": "regex", "value": r"\bno\b", "case_sensitive": True}, "NO") is False
    )


def test_expected_tool_evidence_required_for_task_completion() -> None:
    commits = {"gaussian_head": "d" * 40}
    item = {
        "id": "miss-x",
        "category": "missing_evidence",
        "checks": [{"type": "regex", "value": r"\bno\b"}],
        "expected_sources": [],
        "expected_tools": [["list_files", "read_file"]],
    }
    base = ChatResponse(
        answer="No, results/summary.json is not committed.",
        sources=[],
        steps=2,
    )
    without_tools = _score_item(item, base, commits)
    assert without_tools["correct"] is True
    assert without_tools["tool_evidence_met"] is False
    assert without_tools["task_completed"] is False

    with_tools = base.model_copy(
        update={
            "tool_calls": [
                ChatToolCallInfo(name="list_files", ok=True, experiment_id="gaussian"),
                ChatToolCallInfo(name="read_file", ok=False, path="results/summary.json"),
            ]
        }
    )
    scored = _score_item(item, with_tools, commits)
    assert scored["tool_evidence_met"] is True
    assert scored["task_completed"] is True


def test_score_item_and_summarize() -> None:
    commits = {
        "double-q_head": "a" * 40,
        "baseline_head": "b" * 40,
        "baseline_initial": "c" * 40,
    }
    item = {
        "id": "q1",
        "category": "numerical_evidence",
        "expected_facts": ["214.7", "0.18"],
        "checks": [{"type": "numeric", "value": 214.7}, {"type": "numeric", "value": 0.18}],
        "expected_sources": [
            {"experiment_id": "double-q", "commit": "head", "path": "experiment.md"}
        ],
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
    scored = _score_item(item, response, commits)
    assert scored["correct"] is True
    assert scored["responded"] is True
    assert scored["task_completed"] is True
    assert scored["citation_precision"] == 0.5
    assert scored["citation_recall"] == 1.0
    assert scored["cited_sources"] == [
        "baseline@bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb:blog.md",
        "double-q@aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa:experiment.md",
    ]
    assert scored["raw_response"]["answer"] == response.answer
    assert scored["tool_validity"] is None  # no tools called -> undefined
    assert scored["used_tools"] is False
    scored["latency_s"] = 4.2
    summary = _summarize([scored])
    assert summary["response_rate"] == 1.0
    assert summary["task_completion_rate"] == 1.0
    assert summary["tool_use_coverage"] == 0.0
    assert summary["tool_validity"] is None
    assert summary["tokens"]["total"] == 120

    # A correct-looking answer at the wrong commit or with incomplete=True
    # must not count as task-completed or full citation recall.
    wrong_commit = response.model_copy(
        update={
            "incomplete": True,
            "sources": [
                ChatSource(experiment_id="double-q", commit="f" * 40, path="experiment.md")
            ],
        }
    )
    mismatched = _score_item(item, wrong_commit, commits)
    assert mismatched["responded"] is True
    assert mismatched["task_completed"] is False
    assert mismatched["citation_recall"] == 0.0
