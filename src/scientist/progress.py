"""Sample one verified rex worker on demand. Never accept a worker or path from HTTP."""

import json
import re
import shlex
import sys
import time
from pathlib import Path

from . import _sample, monitor, runner
from .repository import ResearchRepository
from .runpod_api import require


def _gpus(selected, devices):
    rows = []
    for index, uuid in enumerate(selected):
        values = devices.get(uuid)
        if (
            isinstance(values, list)
            and len(values) == 3
            and all(type(x) is int and 0 <= x <= 10**9 for x in values)
        ):
            percent, used, total = values
            if percent <= 100 and used <= total and total:
                rows.append(dict(index=index, utilization=percent, used_mib=used, total_mib=total))
    return rows


def read(path, run_id):
    try:
        require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,78}", run_id), "Invalid run ID")
        repo = ResearchRepository(path, use_replace_refs=False)
        identity = runner._repository_identity(repo.remote_url("origin"))
        deadline = time.monotonic() + 15
        binary = runner._executable(None, resources=True)
        target = monitor._query(deadline, binary, "pull", run_id, "--dry-run", "--json")["target"]
        host, root = target["host"], target["root"]
        require(
            target["run_id"] == run_id
            and runner._repository_identity(target["repository"]) == identity
            and re.fullmatch(r"(?:[a-zA-Z0-9_][a-zA-Z0-9_.-]*@)?[a-zA-Z0-9][a-zA-Z0-9_.-]*", host)
            and re.fullmatch(r"~?/[a-zA-Z0-9_./-]+", root)
            and ".." not in root.split("/"),
            "Invalid registered target",
        )
        inspection = monitor._query(deadline, binary, "inspect", run_id, "--json")
        row = runner.run_summary(inspection, run_id, identity)
        manifest = inspection["manifest"]
        require(
            row and row["host"] == host and inspection["status"]["run_id"] == run_id,
            "Run identity changed",
        )
        repo.resolve_revision(row["experiment_id"], commit=row["source_commit"])
        selected = []
        if row["state"] == "running":
            selected = manifest.get("hardware", {}).get("selected_gpu_uuids", [])
            require(
                isinstance(selected, list)
                and len(selected) <= 64
                and all(re.fullmatch(r"GPU-[a-fA-F0-9-]{1,64}", u) for u in selected),
                "Invalid GPU IDs",
            )
        expected = {
            k: manifest[k] for k in ("run_id", "host", "resolved_commit", "configuration_hash")
        }
        args = [
            "-I",
            "-S",
            "-c",
            Path(_sample.__file__).read_text(),
            json.dumps([root, expected, selected]),
        ]
        if host == "local":
            response = monitor._query(deadline, sys.executable, *args)
        else:
            response = monitor._query(
                deadline,
                "ssh",
                "-T",
                "-o",
                "BatchMode=yes",
                "-o",
                "ConnectTimeout=4",
                "--",
                host,
                shlex.join(["python3", *args]),
            )
        samples = []
        for point in response["samples"][-200:]:
            if isinstance(point, dict):
                values = _sample.clean(point)
                if "step" in values and len(values) > 1:
                    samples.append(values)
        return dict(
            run_id=run_id,
            source_commit=row["source_commit"],
            experiment_id=row["experiment_id"],
            running=row["state"] not in monitor.FINAL,
            samples=samples,
            gpus=_gpus(selected, response["devices"]),
        )
    except (
        KeyError,
        TypeError,
        ValueError,
        AttributeError,
        OSError,
        RecursionError,
        OverflowError,
    ):
        raise runner.RunnerError("Worker sample unavailable") from None
