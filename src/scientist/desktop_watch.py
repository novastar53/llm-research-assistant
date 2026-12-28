"""Opt-in desktop run activity. Only bounded, verified summaries cross the app pipe."""

import json
import re
import threading
import time
from pathlib import Path

from . import monitor
from .errors import ScientistError

ACTIVE = {"preparing", "launching", "running"}
MENU_LIMIT = 12


def unavailable() -> dict:
    return {
        "count": 0,
        "active": [],
        "finished": [],
        "completed": 0,
        "failed": 0,
        "partial": True,
        "unavailable": True,
    }


class RunWatch:
    def __init__(self, paths: dict[str, Path], caches: monitor.RunCaches) -> None:
        self.paths = list(paths.items())
        self.caches = caches
        self.cursor = 0
        self.observed: dict[str, tuple] = {}

    def poll(self) -> dict | None:
        if not self.caches.inspection.acquire(blocking=False):
            return None  # An interactive check has priority. Retry shortly.
        try:
            batch = monitor.InspectionBatch(set(self.observed))
            return self._collect(batch)
        except (ScientistError, OSError, ValueError):
            return unavailable()
        finally:
            self.caches.inspection.release()

    def _collect(self, batch: monitor.InspectionBatch) -> dict:
        result = unavailable()
        result["partial"] = False
        seen = set()
        # Rotate first access to the shared inspection budget on large installations.
        paths = self.paths[self.cursor :] + self.paths[: self.cursor]
        self.cursor = (self.cursor + 1) % len(paths)
        for alias, path in paths:
            if time.monotonic() >= batch.deadline:
                result["partial"] = True
                break
            try:
                page = self.caches.read(path, None, [], batch=batch)
            except (ScientistError, OSError, ValueError):
                result["partial"] = True
                continue
            result["unavailable"] = False
            if any(page[key] for key in ("pending_count", "overflow_count", "unverified_count")):
                result["partial"] = True
            for row in page["runs"]:
                key = row["run_id"]
                state = row["state"]
                if (
                    row.get("stale")
                    or state not in ACTIVE | monitor.FINAL
                    or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", key or "")
                ):
                    result["partial"] = True
                    continue
                if key in seen:
                    continue  # Multiple local clones can verify the same rex run.
                seen.add(key)
                item = {k: row[k] for k in ("experiment_id", "source_commit", "run_id", "state")}
                item["alias"] = alias
                identity = (
                    row["_registration"],
                    row["experiment_id"],
                    row["source_commit"],
                    row["host"],
                )
                if state in ACTIVE:
                    result["count"] += 1
                    if len(result["active"]) < MENU_LIMIT:
                        result["active"].append(item)
                    self.observed[key] = (identity, row["start_at"])
                else:
                    previous = self.observed.pop(key, None)
                    if (
                        state != "interrupted"
                        and previous
                        and previous[0] == identity
                        and previous[1] in (None, row["start_at"])
                    ):
                        result[state] += 1
                        if len(result["finished"]) < MENU_LIMIT:
                            result["finished"].append(item)

        # Keep observations across transient worker failures, never across removal.
        if isinstance(batch.entries, list):
            registered = {
                e["run_id"]
                for e in batch.entries
                if isinstance(e, dict) and isinstance(e.get("run_id"), str)
            }
            for key in self.observed.keys() - registered:
                del self.observed[key]
        while len(self.observed) > monitor.MAX_RECORDS:
            del self.observed[next(iter(self.observed))]
        return result

    def run(self, stop: threading.Event) -> None:
        while not stop.is_set():
            snapshot = self.poll()
            if snapshot is not None and not stop.is_set():
                try:
                    print(json.dumps(snapshot), flush=True)
                except OSError:
                    return
            stop.wait(monitor.POLL_SECONDS if snapshot is not None else 3)
