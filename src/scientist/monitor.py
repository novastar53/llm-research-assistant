"""Bounded, read-only Explorer queries against the local rex controller."""

from __future__ import annotations

import hashlib
import json
import os
import signal
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from dataclasses import dataclass
from itertools import zip_longest
from pathlib import Path
from typing import Any

from . import runner
from .errors import InvalidArgumentError
from .recent import RecentCache
from .repository import ResearchRepository


def _query(deadline: float, executable: str, *args: str) -> Any:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise runner.RunnerError("Inspection budget exhausted")
    try:
        with subprocess.Popen(
            [executable, *args],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            env={k: v for k, v in os.environ.items() if k != "RUNPOD_API_KEY"},
        ) as process:
            try:
                data, _ = process.communicate(timeout=min(remaining, 8))
            except subprocess.TimeoutExpired as exc:
                # An SSH child can otherwise survive a controller timeout.
                if os.name == "posix":
                    with suppress(ProcessLookupError):
                        os.killpg(process.pid, signal.SIGKILL)
                else:
                    process.kill()
                raise runner.RunnerError("Worker timeout") from exc
            if process.returncode:
                raise runner.RunnerError("Inspection failed")
            return json.loads(data)
    except (OSError, ValueError, RecursionError) as exc:
        raise runner.RunnerError("Cannot read rex response") from exc


MAX_RECORDS = 10_000
BATCH = 20
POLL_SECONDS = 30
FINAL = {"completed", "failed", "interrupted"}


@dataclass
class _Record:
    fingerprint: bytes
    row: dict[str, Any] | None = None
    due: float = 0
    failures: int = 0
    pending: bool = True


def _summary(row: dict[str, Any]) -> dict[str, Any]:
    # Never retain raw worker diagnostics, repository URLs, workload config or logs.
    summary = {"experiment_id": row["experiment_id"]}
    for key in ("run_id", "source_commit", "host", "state", "start_at", "finish_at"):
        value = row[key]
        summary[key] = value if isinstance(value, str) and len(value) <= 256 else None
    code = row["exit_status"]
    summary["exit_status"] = code if type(code) is int else None
    return summary


class RunCache:
    """One bounded snapshot per configured checkout, under the server inspection lock."""

    def __init__(self) -> None:
        self.records: dict[str, _Record] = {}
        self.pins: dict[tuple[str, str, str], bool] = {}

    def _sync(self, candidates: dict[str, dict[str, Any]], executable: str) -> list[str]:
        # Forget removed registrations and invalidate changed targets, including reused IDs.
        for key in self.records.keys() - candidates.keys():
            del self.records[key]
        added = []
        for key, entry in candidates.items():
            previous = self.records.get(key)
            if previous is None and len(self.records) >= MAX_RECORDS:
                continue
            data = json.dumps([executable, entry], sort_keys=True).encode()
            fingerprint = hashlib.sha256(data).digest()
            if previous is None or previous.fingerprint != fingerprint:
                self.records[key] = _Record(fingerprint)
                added.append(key)
        return added

    def _schedule(self, added: list[str], recheck: list[str]) -> list[str]:
        now = time.monotonic()
        # Give new arrivals a turn even during initial discovery. The registry has no dates.
        waiting = [key for key, item in self.records.items() if item.pending]
        unseen = list(dict.fromkeys(added[: BATCH // 2] + waiting))[:BATCH]
        due = sorted(
            (key for key, item in self.records.items() if not item.pending and item.due <= now),
            key=lambda key: self.records[key].due,
        )
        # Reserve the visible page first. If the deadline expires, even deferred
        # terminal rows must be marked stale and eligible for the next automatic poll.
        queue = {}
        for key in recheck[:BATCH]:
            item = self.records.get(key)
            if item and item.row:
                item.due = min(item.due, now)
                queue[key] = None
        # Share the remaining slots between due jobs and discovery.
        for group in zip_longest(due[: 2 * BATCH], unseen):
            for key in group:
                if key is not None:
                    queue[key] = None
                    if len(queue) == 2 * BATCH:
                        return list(queue)
        return list(queue)

    def _check(self, deadline: float, executable: str, identity: str, key: str) -> None:
        if time.monotonic() >= deadline:
            return  # Queued but never attempted. Keep its priority for the next request.
        item = self.records[key]
        try:
            result = _query(deadline, executable, "inspect", "--json", "--", key)
            row = runner.run_summary(result, key, identity)
        except runner.RunnerError:
            item.row = None
            item.failures = min(6, item.failures + 1)
            item.due = time.monotonic() + min(900, POLL_SECONDS * 2**item.failures)
        else:
            item.failures = 0
            item.row = _summary(row) if row else None
            if item.row is None or item.row["state"] in FINAL:
                item.due = float("inf")
            else:
                item.due = time.monotonic() + POLL_SECONDS
        item.pending = False

    def _verified(
        self, repo: ResearchRepository, experiment_id: str | None
    ) -> list[dict[str, Any]]:
        heads = repo.experiment_heads()
        pins = {}
        rows = []
        for item in self.records.values():
            if not item.row:
                continue
            row = item.row
            linked = row["experiment_id"]
            commit = row["source_commit"]
            if linked not in heads:
                continue
            # A rewritten branch can invalidate a formerly reachable source. Check each
            # distinct pin once per tip, including when several runs share the same SHA.
            pin = (linked, heads[linked], commit)
            if pin not in pins:
                if pin in self.pins:
                    pins[pin] = self.pins[pin]
                else:
                    try:
                        repo.resolve_revision(linked, commit=commit)
                        pins[pin] = True
                    except InvalidArgumentError:
                        pins[pin] = False
            if not pins[pin] or (experiment_id is not None and linked != experiment_id):
                continue
            summary = row.copy()
            if experiment_id is not None:
                del summary["experiment_id"]
            if item.due <= time.monotonic():
                summary["stale"] = True
            rows.append(summary)
        self.pins = pins
        return rows

    def read(self, path: Path, experiment_id: str | None, recheck: list[str]) -> dict[str, Any]:
        repo = ResearchRepository(path, use_replace_refs=False)
        if experiment_id is not None:
            repo.get_experiment(experiment_id)
        deadline = time.monotonic() + 30
        executable = runner._executable(None)
        identity = runner._repository_identity(repo.remote_url("origin"))
        entries = _query(deadline, executable, "list", "--json")
        candidates = runner.run_candidates(entries, identity)
        added = self._sync(candidates, executable)
        queue = self._schedule(added, recheck)

        def check(key: str) -> None:
            self._check(deadline, executable, identity, key)

        if queue:
            with ThreadPoolExecutor(max_workers=4) as pool:
                list(pool.map(check, queue))
        return {
            "runs": self._verified(repo, experiment_id),
            "unverified_count": sum(item.failures > 0 for item in self.records.values()),
            "pending_count": sum(item.pending for item in self.records.values()),
            "overflow_count": len(candidates) - len(self.records),
        }


class RunCaches:
    """Share a registration budget across checkouts under the API inspection lock."""

    def __init__(self) -> None:
        self._recent = RecentCache[Path, RunCache](4, budget=MAX_RECORDS)

    def expire(self) -> None:
        self._recent.expire()

    def read(self, path: Path, experiment_id: str | None, recheck: list[str]) -> dict[str, Any]:
        # Check out the mutable snapshot for this request. Its record count
        # can change even if inspection fails, so reweigh it on every return.
        cache = self._recent.pop(path) or RunCache()
        try:
            return cache.read(path, experiment_id, recheck)
        finally:
            if cache.records:
                self._recent.put(path, cache, len(cache.records))
