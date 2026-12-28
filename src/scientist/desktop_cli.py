"""Entry point for the DMG's launcher, including in shells without Git on PATH."""

import os
import sys
from pathlib import Path

from . import cli, git


def main() -> int:
    runtime = Path(sys.prefix)
    # Only Scientist's local Git adapter should prefer the stripped-down Git.
    # rex may need a full Git installation for HTTPS/SSH deployment.
    path = os.environ.get("PATH", os.defpath)
    os.environ["PATH"] = os.pathsep.join((path, str(Path.home() / ".local/bin")))
    git._SAFE_ENV["PATH"] = os.pathsep.join((str(runtime / "bin"), path))
    return cli.main(static_dir=runtime.parent / "Web")


if __name__ == "__main__":
    sys.exit(main())
