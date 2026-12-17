# Local-model evaluation suite for the read-only copilot

This directory contains a reusable, self-contained evaluation harness for the
Phase 1 explorer copilot. It is kept separate from the application package:
the copilot has no knowledge of these questions, and no benchmark-specific
behavior is hardcoded in `src/scientist/`.

## What it runs

1. `fixture.py` builds a deterministic disposable diamond Git repository in a
   temporary directory (`baseline` -> `double-q`, `gaussian` -> `joint-study`)
   with known returns, overestimation biases, pinned parent commits, and
   arXiv bibliography entries. Nothing is written to any real repository.
2. `run_eval.py` runs the 35 questions in `questions.json` through
   `scientist.chat.run_chat` against the configured OpenAI-compatible local
   endpoint (default: Ollama `http://127.0.0.1:11434/v1`).

| Category | Questions | Focus |
| --- | --- | --- |
| `numerical_evidence` | 6 | Returns, biases, deltas read from journals and `results/summary.json` |
| `historical_revisions` | 6 | Manifest-only initial commits, pinned parent commits vs. HEAD, merge lineage |
| `sibling_comparisons` | 6 | Comparing `double-q` and `gaussian` from shared parent `baseline` |
| `repo_wide_synthesis` | 6 | Cross-branch progression, frontier nodes, open follow-ups, scope limits |
| `literature_discovery` | 6 | Finding arXiv IDs, authors, years, reference labels, and read-vs-cited limits |
| `missing_evidence` | 5 | Unreported metrics, absent result files, inaccessible PDFs |

## Metrics

- **Correctness:** fraction of questions containing every expected ground-truth
  fact (plus mean fact-level recall).
- **Completion rate:** fraction of turns finishing with a non-empty answer and
  `incomplete == false` (no step-budget exhaustion or errors).
- **Citation accuracy:** mean precision and recall of verified `(experiment_id,
  path)` sources against the expected evidence, plus dropped-citation counts.
- **Tool-call validity:** fraction of tool calls accepted by schema and path
  validation (`ok == true`).
- **Latency:** per-question wall time (mean, median, p95, min, max, total).
- **Token usage:** prompt, completion, and total tokens reported by the provider.
- **Memory:** resident set size (MiB) of local `ollama` processes before and at
  peak during the run, plus model disk footprint from Ollama's `/api/show`.

## Usage

With Ollama running and a tool-capable model pulled:

```bash
ollama pull qwen2.5:3b
uv run python benchmarks/copilot/run_eval.py --model qwen2.5:3b
# Quick smoke check:
uv run python benchmarks/copilot/run_eval.py --model qwen2.5:3b --limit 3 --output /tmp/smoke.json
```

Raw per-question answers and aggregate metrics are written to
`benchmarks/copilot/results/<model>.json`.

## Recorded baseline: `qwen2.5:3b`

See [`results/qwen2.5_3b.json`](results/qwen2.5_3b.json) for the full run on
Ollama 0.40.23 (MacBook Pro, Apple Silicon, 18 GB RAM). Summary results are
recorded below after the full 35-question run.
