"""Best-effort local process evidence, never proof that a checkout is unused."""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Activity:
    paths: frozenset[Path] = frozenset()
    complete: bool = False

    def status(self, checkout: Path) -> str:
        if any(path.is_relative_to(checkout) for path in self.paths):
            return "in_use"
        return "no_activity_detected" if self.complete else "unknown"


def local_activity() -> Activity:
    # One bounded scan per preview, not a recursive lsof +D for each checkout.
    # Use a system binary rather than running arbitrary software on PATH.
    executable = next(
        (path for path in ("/usr/sbin/lsof", "/usr/bin/lsof") if os.access(path, os.X_OK)),
        None,
    )
    if executable is None:
        return Activity()
    try:
        result = subprocess.run(
            [executable, "-nP", "-a", "-u", str(os.getuid()), "-F0n"],
            capture_output=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return Activity()
    paths = set()
    for field in result.stdout.split(b"\0"):
        field = field.lstrip(b"\n")
        if field.startswith(b"n/"):
            paths.add(Path(os.fsdecode(field[1:])))
    return Activity(frozenset(paths), result.returncode == 0 and not result.stderr)
