#!/usr/bin/env python3
"""Reusable local-model evaluation suite for the Phase 1 read-only copilot.

Builds a deterministic disposable diamond repository, runs 35 questions
spanning six categories through ``run_chat``, and scores typed correctness
checks, task completion vs. response rate, commit-qualified citation accuracy,
tool-call validity and coverage, latency, token usage, and sampled Ollama
process memory. No benchmark-specific logic lives in the app.

Usage:
    uv run python benchmarks/copilot/run_eval.py --model qwen2.5:3b
"""

from __future__ import annotations

import argparse
import json
import platform
import re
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

RSS_SAMPLING_NOTE = (
    "Sampled via ps//proc before and after each question (not continuous); "
    "short-lived peaks between samples may be missed."
)


def _sample_ollama_rss_mb() -> float | None:
    """Best-effort sampled resident memory (MiB) of local Ollama processes."""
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


def _ollama_api(endpoint: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    base = endpoint.rstrip("/")
    if base.endswith("/v1"):
        base = base[:-3]
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        f"{base}{path}",
        data=data,
        headers={"Content-Type": "application/json"} if data is not None else {},
        method="POST" if data is not None else "GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            decoded = json.load(resp)
            return decoded if isinstance(decoded, dict) else {}
    except (OSError, ValueError, urllib.error.URLError):
        return {}


def _model_metadata(endpoint: str, model: str) -> dict[str, Any]:
    """Collect model digest, quantization, and parameter details from Ollama."""
    tags = _ollama_api(endpoint, "/api/tags").get("models", [])
    entry = next((m for m in tags if m.get("name") == model or m.get("model") == model), {})
    show = _ollama_api(endpoint, "/api/show", {"name": model})
    details = show.get("details") or entry.get("details") or {}
    info = show.get("model_info") or {}
    size = entry.get("size")
    return {
        "digest": entry.get("digest"),
        "size_disk_mb": round(size / (1024 * 1024), 1) if isinstance(size, int) else None,
        "format": details.get("format"),
        "family": details.get("family"),
        "parameter_size": details.get("parameter_size"),
        "quantization": details.get("quantization_level"),
        "context_length": details.get("context_length")
        or info.get("qwen2.context_length")
        or info.get(f"{details.get('family', '')}.context_length"),
        "capabilities": show.get("capabilities") or entry.get("capabilities"),
    }


def _check_answer(check: dict[str, Any], answer: str) -> bool:
    """Evaluate one typed deterministic check against the model's answer."""
    kind = check["type"]
    value = check["value"]
    if kind == "numeric":
        # Normalize Unicode minus/dashes (\u2212, \u2013) so "-0.18" is never
        # credited as positive 0.18; reject 14.7, 214.75, or 214.7.1 while
        # allowing an explicit "+" sign and sentence-ending periods.
        normalized = answer.replace("\u2212", "-").replace("\u2013", "-")
        number = float(value)
        digits = re.escape(str(abs(number)) if number < 0 else str(value))
        sign = "-" if number < 0 else r"\+?"
        pattern = rf"(?<![\d+-]){sign}{digits}(?!\d|\.\d)"
        return re.search(pattern, normalized) is not None
    if kind == "text":
        pattern = rf"(?<!\w){re.escape(str(value))}(?!\w)"
        return re.search(pattern, answer, flags=re.IGNORECASE) is not None
    if kind == "regex":
        flags = 0 if check.get("case_sensitive") else re.IGNORECASE
        return re.search(str(value), answer, flags=flags) is not None
    raise ValueError(f"unknown check type: {kind!r}")


def _resolve_source(source: dict[str, Any], commits: dict[str, str]) -> tuple[str, str, str]:
    commit_key = source["commit"]
    exp_id = source["experiment_id"]
    commit = commits[f"{exp_id}_head"] if commit_key == "head" else commits[commit_key]
    return (exp_id, commit, source["path"])


def _score_item(
    item: dict[str, Any], response: Any, commits: dict[str, str] | None = None
) -> dict[str, Any]:
    commits = commits or {}
    answer = response.answer
    responded = bool(answer.strip())
    checks = item.get("checks") or [
        {"type": "text", "value": fact} for fact in item.get("expected_facts", [])
    ]
    check_results = [_check_answer(check, answer) for check in checks]
    correct = responded and all(check_results)
    fact_score = sum(check_results) / len(checks) if checks else 1.0

    # Citation identities include the exact 40-character commit SHA.
    required_groups: list[set[tuple[str, str, str]]] = []
    for source in item.get("expected_sources", []):
        alternatives = source.get("any_of", [source])
        required_groups.append({_resolve_source(s, commits) for s in alternatives})
    acceptable = set().union(*required_groups) if required_groups else set()
    cited = {(s.experiment_id, s.commit, s.path) for s in response.sources}
    matched_groups = sum(1 for group in required_groups if cited & group)
    citation_precision = (
        len(cited & acceptable) / len(cited) if cited else (1.0 if not acceptable else 0.0)
    )
    citation_recall = matched_groups / len(required_groups) if required_groups else 1.0

    calls = response.tool_calls
    valid_calls = sum(1 for call in calls if call.ok)
    # Undefined when no tools were called; reported alongside tool-use coverage.
    tool_validity = round(valid_calls / len(calls), 3) if calls else None
    tool_groups = item.get("expected_tools") or []
    tool_evidence_met = all(any(c.ok and c.name in group for c in calls) for group in tool_groups)

    return {
        "id": item["id"],
        "category": item["category"],
        "responded": responded,
        "correct": correct,
        "task_completed": (responded and not response.incomplete and correct and tool_evidence_met),
        "fact_score": round(fact_score, 3),
        "check_results": check_results,
        "matched_facts": [c["value"] for c, ok in zip(checks, check_results, strict=True) if ok],
        "missing_facts": [
            c["value"] for c, ok in zip(checks, check_results, strict=True) if not ok
        ],
        "incomplete": response.incomplete,
        "steps": response.steps,
        "citation_precision": round(citation_precision, 3),
        "citation_recall": round(citation_recall, 3),
        "cited_sources": sorted([f"{e}@{sha}:{p}" for e, sha, p in cited]),
        "dropped_citations": len(response.dropped_sources),
        "used_tools": bool(calls),
        "tool_calls": len(calls),
        "valid_tool_calls": valid_calls,
        "tool_validity": tool_validity,
        "tool_evidence_met": tool_evidence_met,
        "failed_tools": [c.name for c in calls if not c.ok],
        "usage": response.usage.model_dump() if response.usage else None,
        "warnings": response.warnings,
        "answer": answer,
        "raw_response": response.model_dump(mode="json"),
    }


def _summarize(results: list[dict[str, Any]]) -> dict[str, Any]:
    latencies = sorted(r["latency_s"] for r in results)
    p95_index = min(len(latencies) - 1, max(0, int(len(latencies) * 0.95) - 1))
    usages = [r["usage"] for r in results if r["usage"] and r["usage"]["reported"]]
    defined_validity = [r["tool_validity"] for r in results if r["tool_validity"] is not None]
    total_calls = sum(r["tool_calls"] for r in results)
    total_valid_calls = sum(r["valid_tool_calls"] for r in results)

    by_category: dict[str, dict[str, Any]] = {}
    for category in sorted({r["category"] for r in results}):
        subset = [r for r in results if r["category"] == category]
        cat_validity = [r["tool_validity"] for r in subset if r["tool_validity"] is not None]
        by_category[category] = {
            "n": len(subset),
            "correctness": round(sum(r["correct"] for r in subset) / len(subset), 3),
            "task_completion_rate": round(
                sum(r["task_completed"] for r in subset) / len(subset), 3
            ),
            "citation_recall": round(sum(r["citation_recall"] for r in subset) / len(subset), 3),
            "tool_use_coverage": round(sum(r["used_tools"] for r in subset) / len(subset), 3),
            "tool_validity": (round(statistics.mean(cat_validity), 3) if cat_validity else None),
            "mean_latency_s": round(statistics.mean(r["latency_s"] for r in subset), 2),
        }
    n = len(results)
    return {
        "n": n,
        "correctness": round(sum(r["correct"] for r in results) / n, 3),
        "mean_fact_score": round(statistics.mean(r["fact_score"] for r in results), 3),
        "response_rate": round(sum(r["responded"] for r in results) / n, 3),
        "task_completion_rate": round(sum(r["task_completed"] for r in results) / n, 3),
        "citation_precision": round(statistics.mean(r["citation_precision"] for r in results), 3),
        "citation_recall": round(statistics.mean(r["citation_recall"] for r in results), 3),
        "tool_use_coverage": round(sum(r["used_tools"] for r in results) / n, 3),
        "tool_validity": (
            round(statistics.mean(defined_validity), 3) if defined_validity else None
        ),
        "tool_call_micro_validity": (
            round(total_valid_calls / total_calls, 3) if total_calls else None
        ),
        "tool_evidence_met_rate": round(sum(r["tool_evidence_met"] for r in results) / n, 3),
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

    rss_before = _sample_ollama_rss_mb()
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
                scored = _score_item(item, response, fixture.commits)
            except Exception as exc:  # keep the suite running on a failed item
                scored = {
                    "id": item["id"],
                    "category": item["category"],
                    "responded": False,
                    "correct": False,
                    "task_completed": False,
                    "fact_score": 0.0,
                    "citation_precision": 0.0,
                    "citation_recall": 0.0,
                    "used_tools": False,
                    "tool_calls": 0,
                    "valid_tool_calls": 0,
                    "tool_validity": None,
                    "tool_evidence_met": False,
                    "dropped_citations": 0,
                    "usage": None,
                    "error": f"{type(exc).__name__}: {exc}",
                    "answer": "",
                    "raw_response": None,
                }
            scored["latency_s"] = round(time.monotonic() - start, 2)
            rss = _sample_ollama_rss_mb()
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
        "model_metadata": _model_metadata(args.endpoint, args.model),
        "inference_config": {
            "temperature": config.temperature,
            "max_output_tokens": config.max_output_tokens,
            "max_steps": config.max_steps,
            "timeout_seconds": config.timeout_seconds,
            "max_context_chars": config.max_context_chars,
            "max_tool_chars": config.max_tool_chars,
            "max_total_tool_chars": config.max_total_tool_chars,
        },
        "sampled_ollama_rss_mb": {
            "note": RSS_SAMPLING_NOTE,
            "before": rss_before,
            "peak_sampled": peak_rss or None,
        },
        "summary": summary,
        "fixture_commits": fixture.commits,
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
