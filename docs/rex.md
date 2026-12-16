# Running experiments with rex

LLM Scientist discovers experiment branches and their scientific lineage. The
optional Remote Experiment Runner (`rex`) fetches an exact commit, prepares the
environment, runs the workload, and verifies downloaded snapshots on the
controller. The web explorer continues to serve committed research files.

## Installation

Install the supported runner in its own environment on the controller:

```bash
uv tool install \
  'remote-experiment-runner @ git+https://github.com/novastar53/remote-experiment-runner.git@v0.1.0'
rex doctor
```

This integration targets `rex v0.1.0` at
`91c7bbd23e6d62a22911398701ed000177127829`. Scientist finds `rex` on `PATH`,
or accepts `--rex /path/to/rex` and `SCIENTIST_REX`. The graph and explorer
work independently of this installation. Use `local` for local CPU runs or
an authorized, configured SSH alias. The worker needs its own Git access.

## Prepare, run, and inspect

1. Discover the experiment with `scientist --repo <repo> graph`. Inspect its
   manifest, ancestors and journal. Choose the commit that contains the
   code and inputs for the hypothesis you intend to test.
2. Commit an optional `remote.toml` on the experiment branch or provide an
   external file with `--config`. Use the runner's
   [configuration format](https://github.com/novastar53/remote-experiment-runner/blob/v0.1.0/docs/configuration.md).
   Review the workload command, setup, profile, resources and artifacts.
   Keep credentials in the controller's and worker's existing Git and SSH
   configuration. Each research repository can use its own configuration.
3. Ensure that the revision is accessible to the worker. Scientist compares
   the resolved workload URL to the selected Git remote (`origin` unless
   `--remote` is set). Pass the full commit SHA to `--revision` for a
   historical run. Omitting it selects the experiment's current tip once.
   Omit `project.ref` for reusable configs, or supply the exact SHA. The
   experiment's branch name is accepted when selecting its captured tip.
4. Check the host and review the `rex` plan. Use the same explicit revision
   when launching, especially if another process may advance the branch.

```bash
rex preflight --host local --json
scientist --repo "$research" run "$experiment" --revision "$revision" \
  --host local --profile cpu --run-id cpu-001 --dry-run
scientist --repo "$research" run "$experiment" --revision "$revision" \
  --host local --profile cpu --run-id cpu-001
```

The dry run resolves the configuration offline and prints the requested SHA,
command, provenance, and resource requirements. It cannot establish worker Git
access. At launch `rex` checks access from the controller and the worker fetches
and verifies that SHA before any setup command or workload runs. A fetch failure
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
HTTPS and SSH URLs with the same hostname and repository path are equivalent
using their default ports and the conventional `git` SSH user. Use matching
hostnames for SSH aliases or select the corresponding Git remote. Nonstandard
ports and SSH users remain part of the identity. `rex v0.1.0` executes SHA-1
Git repositories.

`rex pull --json` reports the verified snapshot `directory` and the snapshot's
`state`, `final` and `skipped` fields. An active run's snapshot is partial. A
terminal run can yield a final snapshot with state `completed`, `failed` or
`interrupted`. A pull that fails verification returns an error and does not
publish a verified snapshot directory. Inspect `rex inspect` for exit status
and the worker manifest before interpreting results. Copy selected evidence
and the analysis into Git when appropriate, and record the original source
SHA independently of the analysis commit. Large outputs can stay in the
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
git -C "$research" add estimate.py remote.toml
git -C "$research" commit -m 'Configure four-term baseline'
scientist --repo "$research" extend baseline eight-terms --title 'Eight square terms'
git -C "$research" switch experiments/eight-terms
python3 - "$research/remote.toml" <<'PY'
from pathlib import Path
import sys

path = Path(sys.argv[1])
path.write_text(path.read_text() + '\n[profiles.cpu.run]\ncommand = ["python3", "estimate.py", "8"]\n')
PY
git -C "$research" commit -am 'Configure eight-term CPU profile'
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
(research / 'analysis.md').write_text(
    f'# Analysis\n\nSource revision `{sys.argv[3]}` produced {expected} for eight terms. '
    'The closed-form sum agrees for this deterministic smoke case.\n'
)
PY
git -C "$research" add result.json analysis.md
git -C "$research" commit -m 'Record verified CPU evidence and analysis'
scientist --repo "$research" serve
```

With the frontend built, open the explorer at `http://127.0.0.1:8000`, select
`eight-terms`, and open `analysis.md` or `result.json`. The graph still has two
experiment nodes. The analysis commit and the run's source commit are distinct.

Automated coverage of this workflow and the runner's failure and interruption
paths is available in `tests/test_runner_e2e.py`:

```bash
SCIENTIST_TEST_REX="$(command -v rex)" uv run pytest tests/test_runner_e2e.py -q
```

To exercise the same test over SSH, use a disposable authorized Linux CPU worker
with an empty shared directory visible at the same absolute path on both sides.
Set `SCIENTIST_TEST_REX_HOST` to its SSH alias and `SCIENTIST_TEST_PUBLISHED` to
that directory. The fixture writes `demo.git` there and uses
`~/scientist-integration` on the worker. GPU execution requires a separate,
authorized hardware test.
