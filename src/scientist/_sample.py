"""Standalone read-only worker probe. Invoked under python3 -I -S, including over SSH."""

import json
import os
import stat
import subprocess
import sys
from contextlib import ExitStack

TAIL = 128 * 1024


def metrics(root, expected):
    with ExitStack() as stack:

        def directory(name, parent=None):
            fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            stack.callback(os.close, fd)
            return fd

        def read(parent, name, tail=False):
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise ValueError("Expected a regular file")
                if not tail:
                    return stream.read(4 * 1024 * 1024)
                start = max(0, info.st_size - TAIL)
                stream.seek(start)
                data = stream.read(TAIL)
                return data.partition(b"\n")[2] if start else data

        base = directory(os.path.expanduser(root))
        run = directory(expected["run_id"], directory("runs", base))
        manifest = json.loads(read(run, "manifest.json"))
        if any(manifest[k] != v for k, v in expected.items()):
            raise ValueError("Worker identity changed")
        try:
            raw = read(directory("artifacts", run), "metrics.jsonl", True)
        except FileNotFoundError:
            return []
        rows = []
        for line in raw.split(b"\n")[:-1][-200:]:
            if len(line) > 8192:
                continue
            try:
                row = json.loads(line)
                if isinstance(row, dict):
                    rows.append(clean(row))
            except (ValueError, RecursionError):
                continue
        return rows


def clean(row):
    return {
        key: value
        for key, value in list(row.items())[:32]
        if isinstance(key, str)
        and 0 < len(key) <= 64
        and key.isascii()
        and key.isprintable()
        and type(value) in (int, float)
        and abs(value) <= 1e100
    }


def devices(selected):
    if not selected:
        return {}
    try:
        response = subprocess.check_output(
            [
                "nvidia-smi",
                "--query-gpu=uuid,utilization.gpu,memory.used,memory.total",
                "--format=csv,noheader,nounits",
            ],
            timeout=2,
            text=True,
            stderr=subprocess.DEVNULL,
        )
        result = {}
        for line in response.splitlines():
            uuid, *stats = map(str.strip, line.split(","))
            if uuid in selected and len(stats) == 3 and all(v.isdecimal() for v in stats):
                result[uuid] = list(map(int, stats))
        return result
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}


if __name__ == "__main__":
    root, expected, selected = json.loads(sys.argv[1])
    print(
        json.dumps(
            {"samples": metrics(root, expected), "devices": devices(selected)}, allow_nan=False
        )
    )
