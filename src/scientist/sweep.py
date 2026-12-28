"""Controller-local queue of reviewed rex profiles, with no background daemon."""

import fcntl
import json
import re
import time
from contextlib import contextmanager
from decimal import Decimal
from types import SimpleNamespace

from . import runner, runpod
from .costs import _money
from .errors import ScientistError
from .repository import ResearchRepository
from .runpod_api import RunpodError, require


@contextmanager
def _lock(path):
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def _estimate(trials):
    return sum(
        (_money(t["rental"]["offer"]["estimated_window_usd"]) for t in trials if "rental" in t),
        Decimal(0),
    )


def _preview(repo, args, api, path):
    require(not path.exists(), "Sweep already planned. Use a fresh ID")
    require(
        1 <= len(args.profiles) <= 32 and len(set(args.profiles)) == len(args.profiles),
        "Choose 1-32 distinct rex profiles",
    )
    require(1 <= args.max_parallel <= 32, "Choose 1-32 parallel runs")
    budget = _money(args.budget_usd)
    require(args.worker or args.policy, "Supply an authorized --worker or --policy")
    pin = args.revision or repo.get_experiment(args.id).commit
    trials = []
    previews = []
    for index, profile in enumerate(args.profiles, 1):
        run_id = f"{args.sweep_id}-{index:02}"
        require(not (path.parent.parent / (run_id + ".json")).exists(), "Run ID already planned")
        options = SimpleNamespace(**vars(args))
        options.profile, options.run_id, options.revision = profile, run_id, pin
        if args.worker:
            offset = (index - 1) % len(args.worker)
            options.worker = args.worker[offset:] + args.worker[:offset]
        review = runpod.preview_plan(repo, options, api)
        trials.append(dict(review["plan"], sweep_id=args.sweep_id))
        previews.append(review["dry_run"])
    estimate = _estimate(trials)
    require(estimate <= budget, f"Combined estimate {estimate} USD exceeds the sweep budget")
    plan = dict(
        sweep_id=args.sweep_id,
        repository=trials[0]["repository"],
        remote=args.remote,
        max_parallel=args.max_parallel,
        budget_usd=str(budget),
        estimated_usd=str(estimate),
        trials=trials,
    )
    require(all(t["repository"] == plan["repository"] for t in trials), "Repository changed")
    runpod._save(path, {}, plan=plan)
    return {"plan": plan, "plan_sha256": runpod.digest(plan), "dry_runs": previews}


def _read(path, trial):
    if not path.exists():
        return {"plan": trial, "phase": "queued"}
    receipt = json.loads(path.read_bytes())
    require(receipt["plan"] == trial, "Run ID belongs to another plan")
    return receipt


def _tick(repo, args, api, root, plan):
    rows = []
    occupied = 0
    ready = []
    for trial in plan["trials"]:
        path = root / (trial["run_id"] + ".json")
        receipt = _read(path, trial)
        row = dict(runpod._summary(receipt), profile=trial["profile"])
        rows.append(row)
        phase = receipt["phase"]
        if phase in ("queued", "planned", "creating", "allocated"):
            ready.append((path, trial, row))
        if phase in ("queued", "planned", "released"):
            continue
        occupied += 1
        if phase in ("launching", "launched"):
            try:
                status = SimpleNamespace(action="status", rex=args.rex)
                row.update(runpod._monitor(status, api, path, receipt))
                if "rental" not in trial and row["run"]["state"] in runpod.TERMINAL:
                    occupied -= 1
            except (ScientistError, KeyError, TypeError, ValueError, OSError):
                row["state"] = "unknown"  # Never recycle an ambiguous slot.
    if args.action == "start":
        for path, trial, row in ready:
            reserved = row["phase"] in ("creating", "allocated")
            if not reserved and occupied >= plan["max_parallel"]:
                continue
            with _lock(path):
                receipt = _read(path, trial)
                require(receipt["phase"] == row["phase"], "Run changed. Check sweep status")
                if receipt["phase"] == "queued":
                    runpod._save(path, receipt, phase="planned")
                launch = SimpleNamespace(
                    run_id=trial["run_id"],
                    rex=args.rex,
                    approve=runpod.digest(trial),
                    prepare_only=False,
                )
                try:
                    row.update(runpod._start(repo, launch, api, path, receipt))
                except ScientistError as exc:
                    warning = " Check Runpod for possible charges." if "rental" in trial else ""
                    raise RunpodError(f"{launch.run_id}: {exc.message}.{warning}") from None
                if not reserved:
                    occupied += 1
    return dict(
        sweep_id=args.sweep_id,
        estimated_usd=plan["estimated_usd"],
        budget_usd=plan["budget_usd"],
        max_parallel=plan["max_parallel"],
        occupied=occupied,
        queued=sum(r["phase"] in ("queued", "planned") for r in rows),
        trials=rows,
    )


def sweep(repo_path, args, api, root):
    require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,60}", args.sweep_id), "Invalid sweep ID")
    repo = ResearchRepository(repo_path, use_replace_refs=False)
    directory = root / "sweeps"
    directory.mkdir(mode=0o700, exist_ok=True)
    require(
        not directory.is_symlink() and not directory.stat().st_mode & 0o077,
        "Use a private sweep directory",
    )
    path = directory / (args.sweep_id + ".json")
    with _lock(path):
        if args.action == "plan":
            return _preview(repo, args, api, path)
        require(path.is_file() and not path.is_symlink(), "No such sweep")
        plan = json.loads(path.read_bytes())["plan"]
        require(
            args.sweep_id == plan["sweep_id"]
            and runner._repository_identity(repo.remote_url(plan["remote"])) == plan["repository"]
            and all(
                t["run_id"] == f"{args.sweep_id}-{i:02}" and t["repository"] == plan["repository"]
                for i, t in enumerate(plan["trials"], 1)
            ),
            "Sweep identity mismatch",
        )
        if args.action == "start":
            require(
                args.approve == runpod.digest(plan),
                "Approval must match the reviewed sweep plan_sha256",
            )
            require(_estimate(plan["trials"]) <= _money(plan["budget_usd"]), "Sweep over budget")
            require(0 <= args.wait_seconds <= 86400, "Choose 0-86400 seconds to wait")
        deadline = time.monotonic() + getattr(args, "wait_seconds", 0)
        while True:
            result = _tick(repo, args, api, root, plan)
            remaining = deadline - time.monotonic()
            if not result["queued"] or remaining <= 0:
                return result
            time.sleep(min(2, remaining))
