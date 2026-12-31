"""Isolated stdlib helper. Hold a session lock until the original process exits."""

import fcntl
import os
import select
import sys
from pathlib import Path


def watch(pid: int, lock: int, marker: Path):
    # Subscribe before claiming ownership. Both kernels track a specific
    # process, even if the PID is recycled before we wake up.
    if sys.platform == "darwin":
        queue = select.kqueue()
        event = select.kevent(
            pid, filter=select.KQ_FILTER_PROC, flags=select.KQ_EV_ADD, fflags=select.KQ_NOTE_EXIT
        )
        queue.control([event], 0, 0)
    else:
        handle = os.pidfd_open(pid)
    fcntl.lockf(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    os.write(1, b"+")
    # The CLI verifies the ancestor again and publishes the binding under
    # the store lock. EOF before confirmation aborts this handoff.
    if os.read(0, 1) != b"+":
        return
    os.close(0)
    os.close(1)
    if sys.platform == "darwin":
        queue.control(None, 1)
    else:
        select.select([handle], [], [])
    marker.unlink(missing_ok=True)
    # No fallback lookup is needed after a confirmed process exit.
    os.ftruncate(lock, 0)


if __name__ == "__main__":
    watch(int(sys.argv[1]), int(sys.argv[2]), Path(sys.argv[3]))
