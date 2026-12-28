# Running experiments with rex

LLM Scientist discovers experiment branches and their scientific lineage. The
optional Remote Experiment Runner (`rex`) fetches an exact commit, prepares the
environment, runs the workload, and verifies downloaded snapshots on the
controller. The web explorer continues to serve committed research files.

## Installation

Install the supported runner in its own environment on the controller:

```bash
uv tool install \
  'remote-experiment-runner @ git+https://github.com/novastar53/remote-experiment-runner.git@8f2d16ee3016d424cc691642f61b9ced82a0a551'
rex doctor
```

Use the pinned rex 0.2.0 build at
`8f2d16ee3016d424cc691642f61b9ced82a0a551` for resource queries.
The older 0.1.0 release at `91c7bbd23e6d62a22911398701ed000177127829`
remains supported for its existing launch, listing and monitoring commands.
Scientist checks `rex --version` before invoking those operations. When rex reports its Git source revision in
a launch plan or requirements response, Scientist checks that revision too. Builds without Git metadata
can only be checked by version. Scientist finds `rex` on `PATH`, or accepts
`--rex /path/to/rex` and `SCIENTIST_REX`. The graph and explorer
work independently of this installation. Use `local` for local CPU runs or
an authorized, configured SSH alias. The worker needs its own Git access.

## Choose a worker

Keep hardware requirements in the experiment's committed `remote.toml`
alongside the project and workload tables. Each experiment can change
them independently. The graph manifest needs no new fields.

```toml
[resources]
gpu_count = 1
gpu_models = ["NVIDIA A100-SXM4-80GB", "NVIDIA H100 80GB HBM3"]
min_vram_gib = 64
min_cpu_cores = 8
min_ram_gib = 64
min_disk_gib = 150
requires_cuda = true
require_idle_gpus = true
```

Omit `gpu_models` to accept any GPU meeting the other constraints. Use
complete NVIDIA model names. VRAM is free memory per GPU. CPU capacity
counts usable logical CPUs. RAM and disk refer to available space.
For a CPU-only experiment omit GPU and CUDA requirements.

```bash
scientist --repo "$research" run "$experiment" --revision "$revision" --requirements
scientist --repo "$research" run "$experiment" --revision "$revision" --match --host gpu-server
```

- Both commands resolve the same selected revision and configuration source
  as launch. A configured Git remote is required for local identity checks.
  The output includes `source_commit`, `config_source`, `rex.resources`,
  `rex.required_gpu_count` and `rex.deferred_checks`. Keep any explicit
  `--profile` or external `--config` consistent across commands.
- Requirements runs offline. Without a host it omits host overrides.
  Supply `--host` to include those overrides while staying offline.
- Match checks the repository and revision before contacting the named
  worker. Inspect `rex.hardware.passed`, `errors`, per-device rejections
  and selected GPU UUIDs. A mismatch prints JSON and exits 2. A worker
  communication failure prints an error and exits 1.
- Neither query takes a run ID, creates a run or executes project commands.
  Matching does not reserve capacity. Review host overrides and approve
  costs separately before renting a Pod. Launch still needs its own dry
  run for `--expect-plan`. The runner repeats the hardware checks and runs
  project checks after setup. Use `rex inspect RUN_ID --json` to compare
  `manifest.configuration.resources` with `manifest.hardware`.

## Prepare, run, and inspect

1. Discover the experiment with `scientist --repo <repo> graph`. Inspect its
   manifest, pinned ancestors, journal, and literature map as described in
   the [agent workflow](../AGENTS.md). Choose the commit that contains the code
   and inputs for the hypothesis you intend to test.
2. Commit an optional `remote.toml` on the experiment branch or provide an
   external file with `--config`. Use the runner's
   [configuration format](https://github.com/novastar53/remote-experiment-runner/blob/8f2d16ee3016d424cc691642f61b9ced82a0a551/docs/configuration.md).
   Review the workload command, setup, profile, resources and artifacts.
   Keep credentials in the controller's and worker's existing Git and SSH
   configuration. Each research repository can use its own configuration.
3. Ensure that the revision is accessible to the worker. Scientist compares
   the resolved workload URL to the selected Git remote (`origin` unless
   `--remote` is set). Pass the full commit SHA to `--revision` for a
   historical run. Omitting it selects the experiment's current tip once.
   Omit `project.ref` for reusable configs, or supply the exact SHA. The
   experiment's branch name is also accepted. The selected SHA always takes
   precedence, including for historical revisions.
4. Check the host and review the `rex` plan. Pass the preview's `plan_sha256`
   as `--expect-plan` at launch to reject an intervening change in the resolved
   plan. Use the same explicit revision so branch advancement cannot change
   your selection.

```bash
scientist --repo "$research" run "$experiment" --revision "$revision" \
  --profile cpu --requirements
scientist --repo "$research" run "$experiment" --revision "$revision" \
  --profile cpu --match --host local
plan_file=$(mktemp)
scientist --repo "$research" run "$experiment" --revision "$revision" \
  --host local --profile cpu --run-id cpu-001 --dry-run > "$plan_file"
cat "$plan_file"
plan_sha256=$(python3 -c 'import json, sys; print(json.load(sys.stdin)["plan_sha256"])' < "$plan_file")
scientist --repo "$research" run "$experiment" --revision "$revision" \
  --host local --profile cpu --run-id cpu-001 --expect-plan "$plan_sha256"
```

The dry run resolves the configuration offline and prints the requested SHA,
command, provenance, and resource requirements. The optional plan fingerprint
covers the resolved rex request and target, including the runner metadata and
profile. Each launch resolves and validates a fresh plan. Supplying the
fingerprint compares it with the earlier preview before calling rex to launch.
A matching plan does not establish worker Git access or reserve resources.
At launch `rex` checks access from the controller and the worker fetches and
verifies that SHA before any setup command or workload runs. A fetch failure
may leave a failed preparation record in rex. If the revision is unpublished
or inaccessible, publish it to an authorized remote or restore the worker's Git
access before choosing a fresh run ID. Scientist reads only committed source and
leaves local modifications and Git refs alone.

```bash
rex status cpu-001 --json
rex list --refresh --json
rex stream cpu-001
rex inspect cpu-001 --json
scientist --repo "$research" runs "$experiment" --revision "$revision"
rex pull cpu-001 --json
# To interrupt a running workload while retaining existing results:
rex stop cpu-001
```

`scientist runs` reads the controller's existing rex registry and uses worker
manifests to confirm repository, experiment, branch and source commit. Without
`--revision` it includes verified revisions still in the experiment's history.
If a worker or run record is unavailable, the matching-repository registry
entry appears as `unknown` in `unverified` because its experiment association
cannot be established. `rex` is also the source of timestamps and exit status.
Scientist matches the standard GitHub.com HTTPS and `git` SSH clone URLs for
the same owner and repository. For other servers it preserves transport, path,
SSH user and explicit port. An SSH path relative to a login directory is distinct
from an absolute path. For a self-hosted repository or an SSH alias, select a Git
remote whose URL matches the runner configuration. `rex` executes SHA-1
Git repositories.

`rex pull --json` reports the verified snapshot `directory` and the snapshot's
`state`, `final` and `skipped` fields. An active run's snapshot is partial. A
terminal run can yield a final snapshot with state `completed`, `failed` or
`interrupted`. A pull that fails verification returns an error and does not
publish a verified snapshot directory. Inspect `rex inspect` for exit status
and the worker manifest before interpreting results. Update the experiment's
journal, blog, and literature map as appropriate after checking the evidence.
Commit selected evidence and record the original source SHA independently
of the analysis commit. Large outputs can stay in the
snapshot location. Repeat a run with a new run ID.

## Disposable CPU walkthrough

From the Scientist checkout, after installing `scientist` and the pinned
`rex`, create a temporary research repository and publish it to a local bare
Git repository. This example compares sums of the first four and eight squares.
It never contacts an SSH host or provisions compute.

```bash
project=$PWD
scratch=$(mktemp -d /tmp/scientist-rex-demo.XXXXXX)
scratch=$(cd "$scratch" && pwd -P)
research="$scratch/research"
export REX_STATE_DIR="$scratch/registry"
cd "$scratch"

write_notes() {
  python3 - "$research" "$1" "$2" <<'PYTHON'
from datetime import date
from pathlib import Path
import sys

repo, experiment, terms = Path(sys.argv[1]), sys.argv[2], int(sys.argv[3])
(repo / 'experiment.md').write_text(f"""---
id: exp-{experiment}
title: Sum of the first {terms} squares
created: {date.today().isoformat()}
status: planned
tags: [cpu, smoke-test]
---

# 1. Motivation
Check that the runner returns a known result from a pinned workload.
# 2. Research question
Does direct summation agree with the formula for the first {terms} squares?
# 3. Hypothesis
The direct sum equals n(n + 1)(2n + 1) / 6 for n = {terms}.
# 4. Experimental design
Use the [CPU script](estimate.py) and compare its JSON output to the formula.
# 5. Results
Pending execution and verification.
# 6. Analysis
Pending execution and verification.
# 7. Conclusion
Pending execution and verification.
# 8. Limitations
One deterministic check of the workflow.
# 9. Follow-up experiments
Repeat with another term count.
# 10. References
See [references.md](references.md).
""", encoding='utf-8')
(repo / 'blog.md').write_text(
    f'# Adding the first {terms} squares\n\n'
    'We can add the squares one by one or evaluate a formula. '
    'This planned run compares the two approaches. See the [journal](experiment.md).\n',
    encoding='utf-8',
)
(repo / 'references.md').write_text(
    '# References\n\nNo references identified yet.\n', encoding='utf-8',
)
PYTHON
}

git init -b main "$research"
git -C "$research" config user.name 'Scientist Demo'
git -C "$research" config user.email 'demo@example.invalid'
git -C "$research" commit --allow-empty -m 'Initialize demo'
scientist --repo "$research" create baseline --title 'Four square terms' --base refs/heads/main
git -C "$research" switch experiments/baseline
cp "$project/examples/rex-cpu/estimate.py" "$research/estimate.py"
cat > "$research/remote.toml" <<EOF
schema_version = 1
[project]
name = "sum-of-squares"
repository = "file://$scratch/published.git"
[remote]
root = "$scratch/worker"
[run]
command = ["python3", "estimate.py", "4"]
EOF
write_notes baseline 4
git -C "$research" add estimate.py remote.toml experiment.md blog.md references.md
git -C "$research" commit -m 'Configure and document the four-term baseline'
scientist --repo "$research" extend baseline eight-terms --title 'Eight square terms'
git -C "$research" switch experiments/eight-terms
write_notes eight-terms 8
python3 - "$research/remote.toml" <<'PY'
from pathlib import Path
import sys

path = Path(sys.argv[1])
path.write_text(path.read_text() + '\n[profiles.cpu.run]\ncommand = ["python3", "estimate.py", "8"]\n')
PY
git -C "$research" commit -am 'Configure and document the eight-term child'
revision=$(git -C "$research" rev-parse HEAD)
git clone --bare "$research" "$scratch/published.git"
git -C "$research" remote add origin "file://$scratch/published.git"
experiment=eight-terms
scientist --repo "$research" graph
```

Run the previous section's preflight, dry run and launch commands. Once `rex
status cpu-001 --json` reports `completed`, pull the snapshot to its own
location and compare the output with the closed-form sum.

```bash
rex pull cpu-001 --json > "$scratch/pull.json"
python3 - "$scratch/pull.json" "$research" "$revision" <<'PY'
from pathlib import Path
import json
import sys

pull = json.loads(Path(sys.argv[1]).read_text())
assert pull['snapshot']['final'] and pull['snapshot']['state'] == 'completed'
artifact = Path(pull['directory']) / 'artifacts/result.json'
result = json.loads(artifact.read_text())
n = result['terms']
expected = n * (n + 1) * (2 * n + 1) // 6
assert n == 8 and result['sum_of_squares'] == expected == 204
research = Path(sys.argv[2])
(research / 'result.json').write_bytes(artifact.read_bytes())
journal = research / 'experiment.md'
text = journal.read_text().replace('status: planned', 'status: completed', 1)
for heading, finding in {
    'Results': f'Source revision `{sys.argv[3]}` produced [{expected}](result.json).',
    'Analysis': 'The direct sum agrees with the closed-form value for eight terms.',
    'Conclusion': 'The workload passed this deterministic smoke case.',
}.items():
    text = text.replace(f'{heading}\nPending execution and verification.', f'{heading}\n{finding}')
journal.write_text(text)
(research / 'blog.md').write_text(
    f'# Adding the first eight squares\n\nThe two approaches both gave {expected} for eight terms. '
    'This checks one arithmetic case and the runner workflow. See the [journal](experiment.md).\n'
)
PY
git -C "$research" add result.json experiment.md blog.md
git -C "$research" commit -m 'Record verified CPU evidence and analysis'
scientist --repo "$research" serve
```

With the frontend built, open the explorer at `http://127.0.0.1:8000`, select
`eight-terms`, and open `experiment.md`, `blog.md`, or `result.json`. The graph
still has two experiment nodes. The evidence commit and the run's source commit
are distinct. This arithmetic smoke test has no material papers to cite. For a
literature-backed study, see the [Double DQN example](../examples/literature-double-dqn.md).

Automated coverage of this workflow and the runner's failure and interruption
paths is available in `tests/test_runner_e2e.py`:

```bash
SCIENTIST_TEST_REX="$(command -v rex)" uv run pytest tests/test_runner_e2e.py -q
```

To exercise the same test over SSH, use a disposable authorized Linux CPU worker
with an empty shared directory visible at the same absolute path on both sides.
Set `SCIENTIST_TEST_REX_HOST` to its SSH alias and `SCIENTIST_TEST_PUBLISHED` to
that directory. The fixture writes `demo.git` there and uses
`~/scientist-integration` on the worker. Physical NVIDIA execution remains
unverified and requires a separate hardware acceptance exercise. The CPU
acceptance workflow has no GPU prerequisite.
