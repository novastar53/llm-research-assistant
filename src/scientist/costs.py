"""Runpod quotes and explicit billing sync. The Explorer reads only local summaries."""

import json
import re
from collections import defaultdict
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlencode

from .models import HEX_PATTERN, ID_PATTERN
from .runpod import _account, _save, digest
from .runpod_api import RunpodError, require

LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,78}")


def _money(value):
    amount = Decimal(str(value))
    require(
        amount.is_finite() and 0 <= amount <= 10**12 and amount.as_tuple().exponent >= -18,
        "Invalid USD amount",
    )
    return amount


def _time(value):
    parsed = datetime.fromisoformat(value)
    require(parsed.tzinfo is not None, "Missing billing timezone")
    return parsed.astimezone(UTC)


def _sync(api, rentals, cache, single):
    # One account query even for a large sweep. Retain no unrelated billing records.
    owner = _account(api)
    selected = {pod: data for (account, pod), data in rentals.items() if account == owner}
    if not selected:
        require(not rentals, "No matching rentals in this Runpod account")
        return
    now = datetime.now(UTC)
    first = min(data["created"] for data in selected.values())
    params = {"bucketSize": "day", "lastN": (now.date() - first.date()).days + 1}
    if single:
        params["podId"] = next(iter(selected))
    payload = api.request("/billing/pods?" + urlencode(params))
    records = payload["records"]
    metadata = payload["metadata"]
    require(
        isinstance(records, list) and metadata["recordCount"] == len(records),
        "Incomplete billing history",
    )
    query = metadata["query"]
    require(
        query["bucketSize"] == "day"
        and _time(query["startTime"]) <= first
        and now <= _time(query["endTime"]),
        "Incomplete billing window",
    )
    totals = defaultdict(Decimal)
    seen = set()
    for record in records:
        pod = record["podId"]
        if pod not in selected:
            continue
        start, end = _time(record["startTime"]), _time(record["endTime"])
        require(
            (pod, start) not in seen
            and start < end
            and start <= now
            and end > selected[pod]["created"],
            "Unexpected Pod billing bucket",
        )
        seen.add((pod, start))
        totals[pod] += _money(record["totalAmount"])
    cache.mkdir(exist_ok=True, mode=0o700)
    require(not cache.is_symlink() and not cache.stat().st_mode & 0o077, "Unsafe billing cache")
    for pod, total in totals.items():
        _save(cache / selected[pod]["key"], {}, billed_usd=str(total), synced_at=now.isoformat())


def _totals(rows):
    billed = [row["billed_usd"] for row in rows if row["billed_usd"] is not None]
    return {
        "rentals": len(rows),
        "billed_count": len(billed),
        "estimated_usd": str(sum((Decimal(r["estimated_usd"]) for r in rows), Decimal(0))),
        "billed_usd": str(sum(map(Decimal, billed))) if billed else None,
    }


def report(root: Path, identity=None, api=None, run_id=None):
    """Only allocated reservations have costs. Keep released Pod receipts in history."""
    rentals = {}
    conflicts = defaultdict(int)
    skipped = 0
    cache = root / "billing"
    errors = (
        TypeError,
        ValueError,
        KeyError,
        AttributeError,
        OSError,
        InvalidOperation,
        RunpodError,
        RecursionError,
        OverflowError,
    )
    try:
        require(
            not root.is_symlink() and (not root.exists() or not root.stat().st_mode & 0o077),
            "Unsafe rental directory",
        )
        for path in sorted(root.glob("*.json")):
            try:
                require(path.is_file() and not path.is_symlink(), "Invalid receipt")
                receipt = json.loads(path.read_bytes())
                plan = receipt["plan"]
                if "rental" not in plan or "pod_id" not in receipt:
                    continue
                rental = plan["rental"]
                pod = receipt["pod_id"]
                account = rental["account"]
                project = plan.get("project", "unassigned")
                require(
                    path.stem == plan["run_id"]
                    and LABEL.fullmatch(path.stem)
                    and LABEL.fullmatch(project)
                    and ID_PATTERN.fullmatch(plan["experiment_id"])
                    and HEX_PATTERN.fullmatch(plan["source_commit"])
                    and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", pod)
                    and isinstance(account, str)
                    and account
                    and isinstance(plan["repository"], str),
                    "Invalid cost identity",
                )
                key = (account, pod)
                if key in rentals:
                    conflicts[key] += 1
                    continue
                created = _time(receipt["created_at"])
                estimate = _money(rental["offer"]["estimated_window_usd"])
                row = {
                    "experiment_id": plan["experiment_id"],
                    "run_id": path.stem,
                    "project": project,
                    "source_commit": plan["source_commit"],
                    "estimated_usd": str(estimate),
                    "billed_usd": None,
                    "synced_at": None,
                }
                rentals[key] = {
                    "created": created,
                    "repository": plan["repository"],
                    "row": row,
                    "key": digest([account, pod, receipt["created_at"]]) + ".json",
                }
            except errors:
                skipped += 1
        for key, count in conflicts.items():
            del rentals[key]
            skipped += 1 + count
        if run_id is not None:
            require(LABEL.fullmatch(run_id), "Invalid run ID")
            rentals = {k: v for k, v in rentals.items() if v["row"]["run_id"] == run_id}
        if identity is not None:
            rentals = {k: v for k, v in rentals.items() if v["repository"] == identity}
        require(run_id is None or rentals, "No matching rental")
        if api is not None:
            _sync(api, rentals, cache, run_id)
        groups = {k: defaultdict(list) for k in ("project", "repository", "experiment")}
        rows = []
        for data in rentals.values():
            row = data["row"]
            path = cache / data["key"]
            if not cache.is_symlink() and not path.is_symlink() and path.is_file():
                try:
                    actual = json.loads(path.read_bytes())
                    row.update(
                        billed_usd=str(_money(actual["billed_usd"])),
                        synced_at=_time(actual["synced_at"]).isoformat(),
                    )
                except errors:
                    skipped += 1
            repository = data["repository"] if identity is None else "current"
            row["repository"] = repository
            rows.append(row)
            groups["repository"][repository].append(row)
            groups["experiment"][(repository, row["experiment_id"])].append(row)
            groups["project"][row["project"]].append(row)
        return {
            "runs": rows,
            "totals": _totals(rows),
            "skipped": skipped,
            "projects": [
                {"project": key, **_totals(items)} for key, items in groups["project"].items()
            ],
            "repositories": [
                {"repository": key, **_totals(items)} for key, items in groups["repository"].items()
            ],
            "experiments": [
                {"repository": repo, "experiment_id": exp, **_totals(items)}
                for (repo, exp), items in groups["experiment"].items()
            ],
        }
    except RunpodError:
        raise
    except errors:
        raise RunpodError("Cannot read rental or billing records") from None
