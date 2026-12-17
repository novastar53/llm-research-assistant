#!/usr/bin/env python3
"""Reusable local-model evaluation suite for the Phase 1 read-only copilot.

Builds a deterministic disposable diamond repository, runs 35 questions
spanning six categories through ``run_chat``, and scores correctness,
completion rate, citation accuracy, tool-call validity, latency, token usage,
and Ollama process memory. No benchmark-specific logic lives in the app.

Usage:
    uv run python benchmarks/copilot/run_eval.py --model qwen2.5:3b
"""

from __future__ import annotations

import argparse
import json
import platform
import statistics
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any

from fixture import build_fixture

from scientist.chat import ChatConfig, ChatRequest, run_chat
from scientist.chat_provider import OpenAICompatibleProvider
from scientist.repository import ResearchRepository

HERE = Path(__file__).resolve().parent


def _ollama_rss_mb() -> float | None:
    """Best-effort resident memory (MiB) of local Ollama processes."""
    try:
        if platform.system() == "Linux":
            total = 0
            for status in Path("/proc").glob("[0-9]*/status"):
                try:
                    comm = (status.parent / "comm").read_text().strip()
                    if "ollama" in comm:
                        for line in status.read_text().splitlines():
                            if line.startswith("VmRSS:"):
                                total += int(line.split()[1])
                except OSError:
                    continue
            return round(total / 1024, 1) if total else None
        out = subprocess.run(
            ["ps", "-axo", "rss=,comm="], capture_output=True, text=True, check=True
        ).stdout
        total_kb = sum(
            int(line.split()[0])
            for line in out.splitlines()
            if len(line.split()) >= 2 and "ollama" in line.split()[-1].lower()
        )
        return round(total_kb / 1024, 1) if total_kb else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def _model_disk_mb(endpoint: str, model: str) -> float | None:
    """Query Ollama's native API for the model's on-disk footprint."""
    base = endpoint.rstrip("/")
    if base.endswith("/v1"):
        base = base[:-3]
    try:
        req = urllib.request.Request(
            f"{base}/api/show",
            data=json.dumps({"model": model}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.load(resp)
        size = data.get("size")
        return round(size / (1024 * 1024), 1) if isinstance(size, int) else None
    except (OSError, ValueError, urllib.error.URLError):
        return None


def _score_item(item: dict[str, Any], response: Any) -> dict[str, Any]:
    answer = response.answer.lower()
    facts = item["expected_facts"]
    matched = [fact for fact in facts if fact.lower() in answer]
    fact_score = len(matched) / len(facts) if facts else 1.0

    expected = {(s["experiment_id"], s["path"]) for s in item["expected_sources"]}
    cited = {(s.experiment_id, s.path) for s in response.sources}
    citation_precision = (
        len(cited & expected) / len(cited) if cited else (1.0 if not expected else 0.0)
    )
    citation_recall = len(cited & expected) / len(expected) if expected else 1.0

    calls = response.tool_calls
    valid_calls = sum(1 for call in calls if call.ok)
    tool_validity = valid_calls / len(calls) if calls else 1.0

    return {
        "id": item["id"],
        "category": item["category"],
        "correct": fact_score == 1.0,
        "fact_score": round(fact_score, 3),
        "matched_facts": matched,
        "missing_facts": [f for f in facts if f not in matched],
        "completed": not response.incomplete and bool(response.answer.strip()),
        "incomplete": response.incomplete,
        "steps": response.steps,
        "citation_precision": round(citation_precision, 3),
        "citation_recall": round(citation_recall, 3),
        "cited_sources": sorted([f"{e}:{p}" for e, p in cited]),
        "dropped_citations": len(response.dropped_sources),
        "tool_calls": len(calls),
        "tool_validity": round(tool_validity, 3),
        "failed_tools": [c.name for c in calls if not c.ok],
        "usage": response.usage.model_dump() if response.usage else None,
        "warnings": response.warnings,
        "answer": response.answer,
    }


def _summarize(results: list[dict[str, Any]]) -> dict[str, Any]:
    latencies = sorted(r["latency_s"] for r in results)
    p95_index = min(len(latencies) - 1, max(0, int(len(latencies) * 0.95) - 1))
    usages = [r["usage"] for r in results if r["usage"] and r["usage"]["reported"]]
    by_category: dict[str, dict[str, Any]] = {}
    for category in sorted({r["category"] for r in results}):
        subset = [r for r in results if r["category"] == category]
        by_category[category] = {
            "n": len(subset),
            "correctness": round(sum(r["correct"] for r in subset) / len(subset), 3),
            "completion_rate": round(sum(r["completed"] for r in subset) / len(subset), 3),
            "citation_recall": round(sum(r["citation_recall"] for r in subset) / len(subset), 3),
            "tool_validity": round(sum(r["tool_validity"] for r in subset) / len(subset), 3),
            "mean_latency_s": round(statistics.mean(r["latency_s"] for r in subset), 2),
        }
    n = len(results)
    return {
        "n": n,
        "correctness": round(sum(r["correct"] for r in results) / n, 3),
        "mean_fact_score": round(statistics.mean(r["fact_score"] for r in results), 3),
        "completion_rate": round(sum(r["completed"] for r in results) / n, 3),
        "citation_precision": round(statistics.mean(r["citation_precision"] for r in results), 3),
        "citation_recall": round(statistics.mean(r["citation_recall"] for r in results), 3),
        "tool_validity": round(statistics.mean(r["tool_validity"] for r in results), 3),
        "dropped_citations": sum(r["dropped_citations"] for r in results),
        "latency_s": {
            "mean": round(statistics.mean(latencies), 2),
            "median": round(statistics.median(latencies), 2),
            "p95": latencies[p95_index],
            "min": latencies[0],
            "max": latencies[-1],
            "total": round(sum(latencies), 1),
        },
        "tokens": {
            "prompt_total": sum(u["prompt_tokens"] for u in usages),
            "completion_total": sum(u["completion_tokens"] for u in usages),
            "total": sum(u["total_tokens"] for u in usages),
            "mean_per_question": round(statistics.mean(u["total_tokens"] for u in usages), 1)
            if usages
            else None,
        },
        "by_category": by_category,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", default="qwen2.5:3b")
    parser.add_argument("--endpoint", default="http://127.0.0.1:11434/v1")
    parser.add_argument("--max-steps", type=int, default=6)
    parser.add_argument("--limit", type=int, default=None, help="run only the first N questions")
    parser.add_argument("--questions", type=Path, default=HERE / "questions.json")
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()

    questions = json.loads(args.questions.read_text(encoding="utf-8"))
    if args.limit:
        questions = questions[: args.limit]

    config = ChatConfig(
        base_url=args.endpoint, model=args.model, max_steps=args.max_steps, timeout_seconds=120
    )
    provider = OpenAICompatibleProvider(
        config.base_url, config.model, timeout_seconds=config.timeout_seconds
    )

    rss_before = _ollama_rss_mb()
    peak_rss = rss_before or 0.0
    results: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="copilot-eval-") as tmp:
        fixture = build_fixture(Path(tmp))
        repo = ResearchRepository(fixture.repo_path)
        for item in questions:
            commit = (
                fixture.commits[item["revision"]]
                if item["revision"] and item["revision"] != "head"
                else None
            )
            request = ChatRequest(
                messages=[{"role": "user", "content": item["question"]}],
                experiment_id=item["experiment_id"],
                commit=commit,
            )
            start = time.monotonic()
            try:
                response = run_chat(repo, config, request, provider=provider)
                scored = _score_item(item, response)
            except Exception as exc:  # keep the suite running on a failed item
                scored = {
                    "id": item["id"],
                    "category": item["category"],
                    "correct": False,
                    "fact_score": 0.0,
                    "completed": False,
                    "citation_precision": 0.0,
                    "citation_recall": 0.0,
                    "tool_calls": 0,
                    "tool_validity": 0.0,
                    "dropped_citations": 0,
                    "usage": None,
                    "error": f"{type(exc).__name__}: {exc}",
                    "answer": "",
                }
            scored["latency_s"] = round(time.monotonic() - start, 2)
            rss = _ollama_rss_mb()
            if rss is not None:
                peak_rss = max(peak_rss, rss)
            scored["ollama_rss_mb"] = rss
            results.append(scored)
            status = "PASS" if scored["correct"] else "FAIL"
            print(
                f"[{scored['id']}] {status} ({scored['latency_s']}s) facts={scored['fact_score']}",
                flush=True,
            )

    summary = _summarize(results)
    report = {
        "model": args.model,
        "endpoint": args.endpoint,
        "platform": f"{platform.system()} {platform.release()} ({platform.machine()})",
        "ollama_version": subprocess.run(
            ["ollama", "--version"], capture_output=True, text=True, check=False
        ).stdout.strip(),
        "model_disk_mb": _model_disk_mb(args.endpoint, args.model),
        "ollama_rss_mb": {"before": rss_before, "peak": peak_rss or None},
        "summary": summary,
        "results": results,
    }
    output = (
        args.output or HERE / "results" / f"{args.model.replace(':', '_').replace('/', '_')}.json"
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print("\n" + json.dumps(summary, indent=2))
    print(f"Wrote {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
