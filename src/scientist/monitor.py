"""Bounded, read-only Explorer queries against the local rex controller."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import time
from contextlib import suppress
from pathlib import Path
from typing import Any

from . import runner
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


def read_runs(path: Path, experiment_id: str | None) -> dict[str, Any]:
    repo = ResearchRepository(path, use_replace_refs=False)
    deadline = time.monotonic() + 30

    def query(executable: str, *args: str) -> Any:
        return _query(deadline, executable, *args)

    result = runner.list_runs(
        repo, experiment_id, revision=None, remote="origin", executable=None, query=query
    )
    # Never expose raw worker diagnostics, repository URLs, workload config or logs.
    runs = []
    for record in result["runs"]:
        summary = {}
        if experiment_id is None:
            summary["experiment_id"] = record["experiment_id"]
        for key in ("run_id", "source_commit", "host", "state", "start_at", "finish_at"):
            value = record[key]
            summary[key] = value if isinstance(value, str) and len(value) <= 256 else None
        code = record["exit_status"]
        summary["exit_status"] = code if type(code) is int else None
        runs.append(summary)
    return {"runs": runs, "unverified_count": len(result["unverified"])}
