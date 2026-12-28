"""On-demand reconciliation of Pod inventory, private receipts and rex evidence."""

import fcntl
import json
import math
import re
import subprocess
import time
from datetime import UTC, datetime
from functools import partial
from urllib.parse import urlencode

from . import monitor, runner
from .errors import ScientistError
from .models import HEX_PATTERN, ID_PATTERN
from .runpod import TERMINAL, _inspect, _verify_pod
from .runpod_api import RunpodError, require

ALIAS = re.compile(r"scientist-[a-f0-9]{20}")
POD_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
BAD_RECORD = (
    OSError,
    KeyError,
    TypeError,
    ValueError,
    AttributeError,
    RecursionError,
    OverflowError,
    subprocess.SubprocessError,
    ScientistError,
)


def _inventory(api):
    # Keep the cursor opaque and refuse an incomplete scan rather than issuing an all-clear.
    params = {"limit": 50}
    seen = set()
    for _ in range(100):
        page = api.request("/pods?" + urlencode(params))
        require(isinstance(page["pods"], list), "Invalid Runpod inventory")
        yield from page["pods"]
        pagination = page["pagination"]
        if pagination["hasNextPage"] is False:
            return
        cursor = pagination.get("nextCursor")
        require(
            pagination["hasNextPage"] is True
            and isinstance(cursor, str)
            and cursor
            and cursor not in seen,
            "Incomplete Runpod inventory: invalid pagination",
        )
        seen.add(cursor)
        params["cursor"] = cursor
    raise RunpodError("Runpod inventory page limit exceeded")


def _result(row, status, reason, action):
    return {**row, "status": status, "reason": reason, "next_step": action}


def _receipts(root, account, identity):
    by_id, creating, issues = {}, {}, []
    if not root.exists():
        return by_id, creating, issues
    for path in sorted(root.iterdir()):
        if path.suffix != ".json":
            continue
        try:
            require(not path.is_symlink() and path.is_file(), "Unsafe receipt")
            state = json.loads(path.read_bytes())
            plan = state["plan"]
            require(isinstance(plan, dict), "Invalid receipt")
            if "rental" not in plan or state["phase"] in ("planned", "released"):
                continue
            if plan["rental"]["account"] != account:
                continue
            if identity is not None and plan["repository"] != identity:
                continue
            require(
                plan["run_id"] == path.stem
                and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,78}", path.stem)
                and ID_PATTERN.fullmatch(plan["experiment_id"])
                and HEX_PATTERN.fullmatch(plan["source_commit"])
                and isinstance(plan["repository"], str)
                and state["phase"]
                in ("creating", "allocated", "launching", "launched", "releasing")
                and ALIAS.fullmatch(plan["host"])
                and plan["host"] == plan["rental"]["pod"]["name"],
                "Invalid rental receipt",
            )
            if state["phase"] == "creating":
                creating[plan["host"]] = state
                continue
            require(POD_ID.fullmatch(state["pod_id"]), "Invalid Pod ID")
            # Conflicting receipts must never select an arbitrary SSH target.
            key = state["pod_id"]
            by_id[key] = state if key not in by_id else None
        except BAD_RECORD:
            issues.append(
                _result({"receipt": path.name}, "unknown", "invalid_receipt", "check_receipt")
            )
    return by_id, creating, issues


def _timestamp(value):
    parsed = datetime.fromisoformat(value)
    require(parsed.tzinfo is not None, "Missing time zone")
    return parsed.astimezone(UTC)


def _assess(row, state, pod, now, grace, inspect):
    plan = state["plan"]
    _verify_pod(state, pod)
    status = pod["status"]
    # Expose only a display name, never a remote URL or controller path.
    name = plan["repository"].rstrip("/").rsplit("/", 1)[-1].removesuffix(".git")
    if re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", name):
        row["repository_name"] = name
    row.update(
        phase=state["phase"],
        experiment_id=plan["experiment_id"],
        source_commit=plan["source_commit"],
        final_recorded="final" in state,
    )
    if status == "EXITED":
        return _result(row, "review", "stopped_with_storage", "review_storage")
    if status == "ERROR":
        return _result(row, "review", "pod_error", "check_console")
    if status not in ("PROVISIONING", "STARTING", "RUNNING"):
        return _result(row, "unknown", "unknown_pod_state", "check_console")
    if state["phase"] == "releasing":
        return _result(row, "review", "release_unconfirmed", "check_console")

    created = _timestamp(pod["createdAt"])
    require(created <= now, "Invalid creation date")
    age = int((now - created).total_seconds())
    row["age_minutes"] = age // 60
    if status == "RUNNING":
        cost = pod["cost"]
        require(type(cost) in (int, float) and math.isfinite(cost) and cost >= 0, "Invalid rate")
        row["compute_hourly_usd"] = cost
    stop = _timestamp(pod["stopAt"]) if pod.get("stopAt") else None
    expected = _timestamp(plan["rental"]["pod"]["stopAt"])
    row["stop_at"] = stop.isoformat() if stop else None
    if not stop:
        row["deadline_warning"] = "missing_stop"
    elif min(stop, expected) <= now:
        row["deadline_warning"] = "overdue_stop"
    elif stop != expected:
        row["deadline_warning"] = "changed_stop"

    if status == "RUNNING" and state["phase"] in ("launching", "launched"):
        if inspect is None:
            return _result(row, "unknown", "inspection_skipped", "inspect_run")
        try:
            run = inspect(plan)
        except BAD_RECORD:
            return _result(row, "unknown", "unverified_run", "inspect_run")
        stage = run["state"]
        if stage in TERMINAL:
            row["run_state"] = stage
            action = "review_release" if row["final_recorded"] else "collect"
            return _result(row, "candidate", "run_finished", action)
        if stage not in ("created", "preparing", "ready", "launching", "running"):
            return _result(row, "unknown", "unknown_run_state", "inspect_run")
        row["run_state"] = stage
        if "deadline_warning" in row:
            return _result(row, "review", row["deadline_warning"], "check_console")
        if stage == "ready" and age >= grace:
            return _result(row, "review", "ready_without_launch", "inspect_run")
        return _result(row, "active", "run_in_progress", "monitor")

    if "deadline_warning" in row:
        return _result(row, "review", row["deadline_warning"], "check_console")
    if age >= grace:
        reason = "no_launch" if status == "RUNNING" else "slow_startup"
        return _result(row, "review", reason, "check_console")
    return _result(row, "pending", "startup_grace", "monitor")


def scan(root, api, account, identity, args):
    by_id, creating, rows = _receipts(root, account, identity)
    now = datetime.now(UTC)
    binary = None
    deadline = None

    def inspect(plan):
        nonlocal binary, deadline
        if deadline is None:
            deadline = time.monotonic() + 30
            # Use the operator's executable. Never run a binary named by a receipt.
            binary = runner._executable(args.rex, resources=True)
        require(binary, "rex unavailable")
        return _inspect(plan, binary, partial(monitor._query, deadline))

    seen = set()
    for pod in _inventory(api):
        key = pod["id"]
        require(POD_ID.fullmatch(key) and key not in seen, "Invalid or duplicate Pod ID")
        seen.add(key)
        if pod["status"] == "TERMINATED":
            by_id.pop(key, None)
            continue
        known_status = pod["status"] in ("PROVISIONING", "STARTING", "RUNNING", "EXITED", "ERROR")
        row = {"pod_id": key, "pod_status": pod["status"] if known_status else "UNKNOWN"}
        if key not in by_id:
            # An exact generated name can help recover a lost creation response,
            # but is never proof of ownership, even in the same account.
            pending = creating.pop(pod["name"], None)
            if pending:
                row["run_id"] = pending["plan"]["run_id"]
                rows.append(_result(row, "unknown", "creation_uncertain", "check_console"))
            elif identity is None and ALIAS.fullmatch(pod["name"]):
                rows.append(_result(row, "unknown", "unmatched_name", "check_console"))
            continue
        state = by_id.pop(key)
        if state is None:
            rows.append(_result(row, "unknown", "conflicting_receipts", "check_receipt"))
            continue
        row["run_id"] = state["plan"]["run_id"]
        try:
            # Only test for concurrent operations. Never hold a lock across network I/O.
            path = root / (row["run_id"] + ".json")
            lock_path = path.with_suffix(".lock")
            if lock_path.exists():
                require(not lock_path.is_symlink() and lock_path.is_file(), "Unsafe lock")
                with lock_path.open("rb") as lock:
                    fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
                    require(state == json.loads(path.read_bytes()), "Receipt changed")
            result = _assess(
                row, state, pod, now, args.grace_minutes * 60, None if args.no_ssh else inspect
            )
        except BlockingIOError:
            result = _result(row, "unknown", "operation_in_progress", "retry")
        except BAD_RECORD:
            result = _result(row, "unknown", "unverified_pod", "check_console")
        rows.append(result)
    for key, state in by_id.items():
        row = {"pod_id": key}
        if state:
            row["run_id"] = state["plan"]["run_id"]
        rows.append(_result(row, "unknown", "pod_not_listed", "check_console"))
    for state in creating.values():
        row = {"run_id": state["plan"]["run_id"]}
        rows.append(_result(row, "unknown", "creation_uncertain", "check_console"))

    priority = {"candidate": 0, "review": 1, "unknown": 2, "pending": 3, "active": 4}
    rows.sort(
        key=lambda row: (priority[row["status"]], row.get("pod_id", ""), row.get("run_id", ""))
    )
    return {
        "scope": "repository" if identity is not None else "account",
        "scanned_at": now.isoformat(),
        "attention_count": sum(row["status"] in ("candidate", "review", "unknown") for row in rows),
        "candidate_count": sum(row["status"] == "candidate" for row in rows),
        "pods": rows,
    }
