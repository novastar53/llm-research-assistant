# Local-model evaluation suite for the read-only copilot

This directory contains a reusable, self-contained evaluation harness for the
Phase 1 explorer copilot. It is kept separate from the application package:
the copilot has no knowledge of these questions, and no benchmark-specific
behavior is hardcoded in `src/scientist/`.

## What it runs

1. `fixture.py` builds a deterministic disposable diamond Git repository in a
   temporary directory (`baseline` -> `double-q`, `gaussian` -> `joint-study`)
   with known returns, overestimation biases, pinned parent commits, and
   arXiv bibliography entries. After `double-q` and `gaussian` are created
   (pinning `baseline` at 182.4 return / 0.41 bias), `experiments/baseline` is
   advanced with a revised 5-seed sweep (190.0 return / 5.8 std / 0.38 bias) so
   historical-revision questions distinguish pinned evidence from current HEAD.
   Nothing is written to any real repository.
2. `run_eval.py` runs the 35 questions in `questions.json` through
   `scientist.chat.run_chat` against the configured OpenAI-compatible local
   endpoint (default: Ollama `http://127.0.0.1:11434/v1`).

| Category | Questions | Focus |
| --- | --- | --- |
| `numerical_evidence` | 6 | Returns, biases, deltas read from journals and `results/summary.json` |
| `historical_revisions` | 6 | Manifest-only initial commits, pinned parent commits vs. advanced HEAD, merge lineage |
| `sibling_comparisons` | 6 | Comparing `double-q` and `gaussian` from shared parent `baseline` |
| `repo_wide_synthesis` | 6 | Cross-branch progression, frontier nodes, open follow-ups, scope limits |
| `literature_discovery` | 6 | Finding arXiv IDs, authors, years, reference labels, and read-vs-cited limits |
| `missing_evidence` | 5 | Unreported metrics, absent result files, inaccessible PDFs |

## Metrics

- **Typed correctness:** each question defines deterministic `numeric` (digit
  boundaries, rejecting substring false positives such as `14.7` or `214.75`),
  `text` (case-insensitive word boundaries), or `regex` checks. A question is
  `correct` only when every typed check passes.
- **Response rate vs. task completion:** `response_rate` measures non-empty
  answers without transport/API errors; `task_completion_rate` additionally
  requires `incomplete == false` and all typed checks passing.
- **Citation accuracy:** mean precision and recall of verified
  `(experiment_id, commit, path)` citations using the **exact 40-character
  commit SHA** on both expected and observed sources, plus dropped-citation
  counts. Questions answerable from `get_graph` or file listings also declare
  `expected_tools` so graph/manifest and missing-file checks are not unfairly
  penalized for skipping a redundant file read.
- **Tool-call validity and coverage:** `tool_validity` (fraction of calls with
  `ok == true`) is reported as `null` (undefined) for questions with no tool
  calls and averaged only over tool-using questions, alongside
  `tool_use_coverage` and micro-averaged `tool_call_micro_validity`.
- **Latency:** per-question wall time (mean, median, p95, min, max, total).
- **Token usage:** prompt, completion, and total tokens reported by the provider.
- **Sampled memory:** resident set size (MiB) of local `ollama` processes
  sampled before and after each question (not continuous; brief inter-question
  peaks may be missed), plus model disk footprint, digest, quantization, and
  parameter details from Ollama's `/api/tags` and `/api/show`.
- **Reproducibility:** the report records model digest, quantization,
  context length, Ollama version, inference parameters (`temperature`,
  `max_output_tokens`, `max_steps`, timeouts, context budgets), and the full
  raw `ChatResponse` per question.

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

Full run on Ollama 0.40.23 (MacBook Pro Mac15,7, Apple Silicon, 18 GB RAM);
raw per-question answers in [`results/qwen2.5_3b.json`](results/qwen2.5_3b.json):

| Metric | Result |
| --- | --- |
| Correctness (all expected facts) | **57.1%** (20 / 35); mean fact score 65.7% |
| Completion rate | **100%** (35 / 35 non-empty, no step-limit exhaustion) |
| Citation precision / recall | 21.0% / 22.9% (4 dropped citations) |
| Tool-call validity | 60.6% (many failures are guessed missing paths or wrong argument types) |
| Latency | mean 13.52 s · median 10.39 s · p95 25.27 s · range 2.28–60.16 s · total 473.0 s |
| Token usage | 184,952 prompt + 21,231 completion = **206,183 total** (~5,891 / question) |
| Memory / disk | Model 1,840.5 MiB on disk; Ollama RSS 2,044.4 MiB before → **2,235.7 MiB peak** |

| Category | Correctness | Citation recall | Tool validity | Mean latency |
| --- | --- | --- | --- | --- |
| `numerical_evidence` | 16.7% | 16.7% | 28.1% | 19.92 s |
| `historical_revisions` | 66.7% | 16.7% | 38.9% | 12.56 s |
| `sibling_comparisons` | 33.3% | 16.7% | 69.6% | 18.25 s |
| `repo_wide_synthesis` | 66.7% | 33.3% | 100% | 10.43 s |
| `literature_discovery` | 83.3% | 33.3% | 100% | 9.28 s |
| `missing_evidence` | 80.0% | 20.0% | 20.0% | 10.07 s |

**Takeaways:** `qwen2.5:3b` handles single-file lookups, manifest inspection,
literature-label lookups, and explicit missing-evidence checks well, but often
guesses result filenames instead of calling `list_files` first, stops early on
multi-experiment numerical comparisons, or reports numbers from memory without
emitting the trailing `sources` block. Larger local tool-calling models can be
benchmarked with the same command (`--model <tag>`) for comparison.
