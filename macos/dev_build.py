"""Run a development build step only when its inputs change or its output is missing."""

import hashlib
import os
import subprocess
import sys
from pathlib import Path


def main(stamp, output, *args):
    split = args.index("--")
    inputs, command = args[:split], args[split + 1 :]
    digest = hashlib.sha256()
    # The app embeds the checkout path. Include names to detect removals and renames.
    for value in (os.getcwd(), *command):
        digest.update(os.fsencode(value) + b"\0")
    for root in map(Path, inputs):
        for path in sorted(root.rglob("*")) if root.is_dir() else [root]:
            if path.is_file():
                digest.update(os.fsencode(path) + b"\0")
                digest.update(hashlib.sha256(path.read_bytes()).digest())
    key = digest.hexdigest()
    marker = Path(stamp)
    if Path(output).is_file() and marker.is_file() and marker.read_text() == key:
        return
    # A failed build may already have modified the output. Never reuse its old stamp.
    marker.unlink(missing_ok=True)
    print("+", *command, flush=True)
    subprocess.run(command, check=True)
    if not Path(output).is_file():
        raise SystemExit(f"Missing build output: {output}")
    marker.write_text(key)


if __name__ == "__main__":
    main(*sys.argv[1:])
