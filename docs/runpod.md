# Run a pinned experiment on Runpod

Use the Scientist CLI on the machine that runs [rex 0.2.0](rex.md#installation).
The Explorer remains read-only. No provider SDK, background service or
additional experiment metadata is required.

## Try existing workers first

Run from the research repository. Keep the same working directory, controller,
Git remote and rex installation for the life of the run.

```bash
revision=$(git rev-parse refs/heads/experiments/baseline)
scientist run baseline --revision "$revision" --requirements
scientist runpod plan baseline --run-id lab-001 --revision "$revision" --worker lab-gpu
```

Supply only authorized workers, repeating `--worker` in preference order.
Use `--worker local` for an authorized local workload. This path needs no
Runpod credentials. The first compatible worker wins. An unreachable worker
aborts planning. Without a compatible worker or a policy, planning stops.
An existing worker is never provisioned or terminated by Scientist.

## Configure optional paid capacity

1. Commit your project and workload in [remote.toml](rex.md#choose-a-worker)
   on the experiment branch. Include a writable root on the persistent volume
   and hardware requirements. For example, add these tables or put the
   overrides in a rex profile and select it with `--profile`.

   ```toml
   [remote]
   root = "/workspace/rex"

   [resources]
   gpu_count = 1
   gpu_models = ["NVIDIA GeForce RTX 4090", "NVIDIA GeForce RTX 5090"]
   min_vram_gib = 20
   min_cpu_cores = 8
   min_ram_gib = 24
   min_disk_gib = 60
   requires_cuda = true
   ```

2. Set `RUNPOD_API_KEY` in the controller environment via your secret manager.
   Planning uses `account:read` and `catalog:read`. The paid lifecycle needs
   `pods:read` and `pods:write` too. Keep secrets out of Git, CLI arguments,
   images and rex configuration. The Runpod command removes this variable
   from its subprocess environment. Use a dedicated trusted controller.
3. Set up OpenSSH, Git, rsync 3 and rex on the controller. Check `rex doctor`.
   Put this line **before** other settings in `~/.ssh/config` so ordinary
   rex and Explorer processes can resolve per-Pod aliases.

   ```sshconfig
   Include ~/.ssh/scientist-runpod/*.conf
   ```

4. Use a trusted worker image that accepts `PUBLIC_KEY`, generates fresh
   Ed25519 host keys and starts OpenSSH on port 22 as root. It needs
   Python 3.11+, Git, tmux, rsync 3, uv, GPU driver visibility and writable
   `/workspace`. An [example Dockerfile](../examples/runpod/Dockerfile)
   uses [this startup script](../examples/runpod/start.sh). Build from
   `examples/runpod/` and test your image before use. Supply CUDA user-space
   libraries in the image or the experiment environment as appropriate.
   Use a trusted immutable image reference when available.
5. Create the controller file `~/.config/scientist/runpod.toml` outside the
   repository. Replace the example image, site, storage and budget. The
   private key must have a matching `.pub` file. Unlock it in your local SSH
   agent if needed. Scientist sends only the Ed25519 public key to Runpod.

   ```toml
   image = "example/rex-worker:v1"
   data_center = "US-KS-2"
   identity = "~/.ssh/id_ed25519"
   disk_gb = 30
   volume_gb = 100
   minutes = 60
   max_hourly_usd = 1.25

   # Optional provider SKU to exact nvidia-smi name, verified by the operator
   [gpu_names]
   "NVIDIA H100 80GB HBM3" = "NVIDIA H100 80GB HBM3"
   ```

## Review, approve and launch

```bash
scientist runpod plan baseline --revision "$revision" --run-id gpu-001 \
  --worker lab-gpu --policy ~/.config/scientist/runpod.toml
```

For an existing pilot tied to a source revision, supply an external Rex TOML
with `plan --config PATH` to retain that revision. Review its command and
resources. Keep the file outside the repository and unchanged through launch.
Scientist records its absolute path and SHA-256 in the plan.

Omit `--worker` to request a quote directly. Inspect the exact rex dry run,
including command, setup, source commit, profile and artifact inclusion rules.
Review the selected GPU, quantity, location, image, disk, account, estimated
cost, stop time and cleanup responsibilities with the owner of the budget.
A plan creates a private local receipt and cannot rent a Pod.

Scientist ranks compatible on-demand Secure Cloud NVIDIA offers from the
[GPU catalog](https://docs.runpod.io/api-reference-v2/catalog/list-gpu-types)
by estimated running cost in the chosen data center. CPU and RAM minimums
are rounded up per GPU. Allow headroom for free VRAM and disk. Catalog
capacity is indicative. Actual free resources, CUDA, masks and exact allowed
models are checked by rex. CPU-only configurations cannot rent GPUs.

The hourly estimate includes compute for all cards and running
[disk charges](https://docs.runpod.io/api-reference-v2/catalog/get-a-data-center)
using 720 hours per month. The window estimate covers the full requested
duration. **The hourly limit filters quotes. It cannot cap the provider's
bill.** Prices can change during creation. The fixed stop time counts from
planning, including review and startup. A stopped volume can still cost money.

Only after explicit approval, use the outer `plan_sha256` from the reviewed
plan. Do not automatically pipe output into a launch.

```bash
scientist runpod start gpu-001 --approve "$approved_sha256"
```

For private Git access, first run the same approved start with
`--prepare-only`. **This rents the Pod and starts billing.** Use the returned
SSH alias to configure a scoped read-only deploy credential and trusted Git
host keys. Never forward the controller agent. Repeat the command without
`--prepare-only` to deploy to the same Pod. Revoke the credential after use.

Before creation Scientist rechecks the quote, owner, controller, Git pin
and previously rejected workers. Rental approval expires within ten minutes.
A changed plan requires fresh review with a new run ID. Scientist requests a
[scheduled stop](https://docs.runpod.io/api-reference-v2/pods/create-a-pod)
and persists the Pod ID before polling. It pins the SSH host key via
[authenticated Pod exec](https://docs.runpod.io/api-reference-v2/pods/run-a-command-in-a-pod)
and checks SSH tools, real hardware, Git access and the reviewed rex plan.

## Monitor, collect and release

```bash
scientist runpod status gpu-001
rex stream gpu-001
scientist runpod collect gpu-001 --destination ~/research-downloads
```

Use the existing Explorer run dashboard with `--monitor-runs` on this
controller. For progress, collect a partial snapshot. Collect again after
completion, before the stop deadline. Check `snapshot.final`, run state,
exit status and actual outputs. Final failed or interrupted runs can contain
useful diagnostics. Only files covered by rex's artifact rules and metadata
are retrieved. Scientist checks the final download against the artifact
inventory recorded at run completion. If an artifact was skipped, changed
or lost, preserve the worker and investigate before cleanup. Preserve the raw download. Review and commit selected results
separately. For a rental, after confirming that nothing else needs saving and
obtaining permission to destroy the Pod and volume, run

```bash
scientist runpod release gpu-001 --confirm-pod "$pod_id"
```

Release checks account and Pod identity, verifies the saved final snapshot
again, and confirms termination before removing the SSH alias. Before launch,
an unused allocation can also be released explicitly. There is no automatic
delete on failure. After termination, live rex monitoring may show unknown.
The local receipt and snapshots remain available.

## Check for unreleased Pods

After losing a session or before leaving a worker unattended, run a scan
from the controller that launched the experiment.

```bash
scientist runpod orphans
scientist --repo ./research runpod orphans --grace-minutes 30
scientist runpod orphans --check
```

The first command works outside a Git checkout. It checks the signed-in
Runpod account across repositories. The second limits results to receipts
matching a repository's Git remote (default `origin`, override with
`--remote`). An invalid receipt that cannot be scoped still generates a
warning. The scan uses `RUNPOD_API_KEY` with `account:read` and `pods:read`.
It makes GET requests only and follows the [Pod inventory](https://docs.runpod.io/api-reference-v2/pods/list-pods)
through up to 100 pages of 50 Pods. Unrelated Pods and existing workers
are excluded. Missing local receipts can prevent attribution. An exact
Scientist-style Pod name alone appears as `unknown` in the account scan.

For a running rental, Scientist checks the account, Pod ID, creation time
and configuration against the private receipt before contacting rex. It
checks the registered target locally with `rex pull --dry-run`, then uses
`rex inspect` to verify the manifest, commit and job state. Both the
manifest and the status record must identify the planned run. During
inspection rex can record an interrupted job if its supervisor disappeared.
Use `--no-ssh` for provider and receipt checks only. Launched jobs then
have unknown status. Worker inspection has a shared 30-second budget.
Use `--rex` for a trusted executable outside PATH. The scan transfers no
artifacts, leaves receipts untouched and never stops or deletes Pods.

The JSON report sorts rows requiring attention first. Each row includes
a reason and a suggested next step. `compute_hourly_usd` is a rate for a
running Pod. It excludes storage and does not measure total spend.

| Status | Meaning |
| --- | --- |
| `candidate` | A verified job completed, failed or was interrupted, and the Pod is still running. |
| `review` | Check retained storage, a changed or missed stop, a provider error, unconfirmed release or delayed launch. |
| `unknown` | Evidence is missing, ambiguous or inaccessible. Check the console and controller before acting. |
| `pending` | Startup or an unused allocation is within the grace period (15 minutes from Pod creation by default). |
| `active` | rex reports a job in progress. Losing an agent session alone does not establish abandonment. |

Use the run ID to check `scientist runpod status RUN_ID` in the matching
repository. Collect any outstanding results. `final_recorded` only reports
a prior final download. The separate release command rechecks the files
and requires the exact Pod ID. Never connect a scan directly to deletion.

This is a one-time scan. No background service is installed. With `--check`,
exit status 2 means at least one candidate, review or unknown row. A
successful scan otherwise exits 0. Provider or inventory failures exit 1
without returning a misleading partial report.

## Recovery and checks

- Receipts live under `~/.local/state/scientist/runpod/`. Keep this directory
  private. Use a unique rex run ID for each new plan. Avoid parallel controllers.
- For an uncertain creation, check the console for the unique planned name.
  Within the approval window retry the same command and ID. The create uses
  a stable idempotency key. Never request a replacement until the original
  is accounted for. After allocation, retrying start reuses the Pod until
  dispatch. An ambiguous dispatch requires status and manual inspection.
- If SSH, collection or deletion fails, check the provider console immediately.
  Verify the scheduled stop. Preserve any evidence before manual recovery.
  `rex stop` interrupts a workload and leaves the Pod billable. Scientist
  does not restart a stopped Pod or extend a deadline.
- Run `pytest -q tests/test_runpod.py` for simulated provider tests. For the
  disposable local CPU lifecycle with rex 0.2.0 and rsync 3, set
  `SCIENTIST_TEST_RUNPOD_REX` to the executable path and run
  `pytest -q tests/test_runpod_local.py`. Neither test rents hardware.

## Sweep several profiles

Define named rex 0.2.0 profiles in the experiment's committed `remote.toml`.
For example, if the existing command accepts a learning rate, add these tables.

```toml
[profiles.slow.run]
command = ["python3", "train.py", "--lr", "0.001"]

[profiles.fast.run]
command = ["python3", "train.py", "--lr", "0.01"]
```

Preview both profiles on an authorized local worker. No rental is possible
with this example. Review the commit, commands, worker and per-run resources.

```bash
scientist --repo . sweep plan baseline --sweep-id rates-01 \
  --profile slow --profile fast --worker local --max-parallel 1 \
  --project learning-rates --budget-usd 0
```

After authorization, use the top-level `plan_sha256` from that preview.

```bash
scientist --repo . sweep start rates-01 --approve "$reviewed_sha" --wait-seconds 60
scientist --repo . sweep status rates-01
```

- Each of 1–32 distinct profiles runs at the same commit, with IDs such as
  `rates-01-01` and `rates-01-02`. Supply `--revision FULL_SHA` for an older pin.
  An external `--config` is bound by digest as in a single run.
- Launches are sequential and jobs are detached. Up to `--max-parallel`
  jobs can overlap within this sweep (default one). Repeated `--worker`
  aliases rotate in priority across trials. Each trial uses the first match.
  Workers can be shared. Check that they have capacity for concurrent jobs.
- By default start fills available slots and returns. The optional wait
  keeps checking for slots while trials are queued. Individual operations
  can extend beyond the wait. No daemon runs after exit. Resume with the
  same approved start command. An ambiguous dispatch holds a slot until
  verified. Never delete receipts to force a retry.
- Adding the controller `--policy` allows quoting a Pod for any trial
  without a matching worker. A nonzero budget alone never authorizes
  payment. Approve the exact combined plan, including each stop time,
  before starting. The budget limits the **sum of quoted rental windows**.
  Actual charges may differ and persistent storage continues to accrue.
  Existing workers contribute zero additional Runpod rental spend.
- Rental slots remain occupied until explicit release. Use the individual
  `scientist runpod status`, `collect` and `release` commands above with
  each child run ID. Quotes expire within ten minutes of planning, even for
  queued trials. For expired trials, review a fresh sweep of only the
  outstanding profiles. No automatic renewal, cleanup or replacement occurs.
  Plans live under `~/.local/state/scientist/runpod/sweeps/` on the controller.

## Track Runpod costs

```bash
scientist runpod costs
scientist --repo . runpod costs --sync
scientist --repo . runpod costs --run-id rates-01-01
```

The first command groups allocated rentals recorded on this controller,
including released Pods, by repository, experiment, project and run.
An experiment ID in two repositories stays separate. Use the same
`--project` on single or sweep plans to combine a research project across
repositories. The default is the rex project name. Legacy entries use
`unassigned`. Unallocated quotes and existing workers are excluded.

Only `--sync` contacts Runpod. It requires `RUNPOD_API_KEY` with
`account:read` and `billing:read` and uses the current account's
[Pod billing history](https://docs.runpod.io/api-reference-v2/billing/get-pod-billing-history).
Scientist sums provider totals for matching Pods and caches each amount
and timestamp in the private controller directory under `runpod/billing/`.
A scoped sync can still request the account's daily records. Use
`--run-id` to narrow a large response to one Pod. Unrelated records are discarded.

The estimate covers the quoted running window. Billed amounts include
reported storage and may lag. Missing records preserve the previous
timestamp and value, or remain unknown if never reported. Check
`billed_count` against `rentals` before interpreting totals. The Explorer
shows this repository's share of each project under **Runs → Costs**.
Select **Run** for individual sync times. No billing key is needed by the UI.

## Show live progress

Start the Explorer with `--monitor-runs` on the trusted rex controller.
Append one newline-terminated JSON object per sample in the job.

```python
import json
import os
from pathlib import Path

metrics = Path(os.environ["REX_ARTIFACTS"]) / "metrics.jsonl"
with metrics.open("a", encoding="utf-8") as stream:
    for step, loss in enumerate(losses):
        print(json.dumps({"step": step, "loss": float(loss)}), file=stream, flush=True)
```

Choose **Runs → Progress** on a verified run, then select a metric.
The probe reads up to 128 KiB from the tail and considers the last 200
complete lines. Keep lines under 8 KiB, with a numeric `step` and at least
one finite numeric metric among the first 32 fields. Use short printable
ASCII names. Avoid sensitive data. Incomplete or malformed lines are skipped.
Progress is provisional. Preserve final evidence with a verified pull.

The Explorer checks the registered target with `rex pull --dry-run` and
verifies its manifest and reachable Git pin with `rex inspect`. A fixed
Python 3 probe runs locally or via noninteractive SSH. It reads only the
run manifest and the fixed metrics path. While running, NVIDIA devices
assigned by rex can report instantaneous utilization and memory through
`nvidia-smi`. These are device-wide readings. Missing readings stay blank.
The tab checks again five seconds after a successful active sample and backs
off after errors. It stores no telemetry history. A released or unreachable
worker may no longer serve progress.
