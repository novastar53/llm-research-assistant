"""Run a development build step only when its inputs change or its output is missing."""

import hashlib
import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path
from xml.parsers.expat import ExpatError


def check_app():
    app = Path("build/Research Explorer.app")
    plist = app / "Contents/Info.plist"
    if (
        app.parent.is_symlink()
        or app.is_symlink()
        or plist.is_symlink()
        or plist.parent.is_symlink()
    ):
        raise SystemExit("Refusing to modify a symlinked app")
    if not app.exists():
        return
    try:
        info = plistlib.loads(plist.read_bytes())
        if not isinstance(info, dict):
            raise ValueError
    except (OSError, ValueError, plistlib.InvalidFileException, ExpatError, OverflowError) as exc:
        raise SystemExit(
            f"Cannot verify {plist}. Quit the app, move '{app}' out of build "
            "to a safe location, then rerun make. The bundle has been preserved."
        ) from exc
    if (
        info.get("CFBundleIdentifier") != "com.vikrampawar.ResearchExplorer"
        or info.get("ScientistCheckout") != os.getcwd()
    ):
        raise SystemExit("Refusing to modify an app outside this checkout's development build")
    return app


def main(stamp, output, *args, tree=None):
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

    def fingerprint():
        if tree is None:
            return key
        # Check nested resources without rehashing the compiled binaries.
        inventory = digest.copy()
        for path in sorted(tree.rglob("*")):
            if path != marker and path.is_file():
                inventory.update(os.fsencode(path) + b"\0")
                inventory.update(str(path.stat().st_size).encode() + b"\0")
        return inventory.hexdigest()

    if Path(output).is_file() and marker.is_file() and marker.read_text() == fingerprint():
        if tree == Path("build/Research Explorer.app"):
            check_app()
        return
    # A failed build may already have modified the output. Never reuse its old stamp.
    marker.unlink(missing_ok=True)
    print("+", *command, flush=True)
    status = subprocess.run(command, check=False).returncode
    if status:
        raise SystemExit(status)
    if not Path(output).is_file():
        raise SystemExit(f"Missing build output: {output}")
    marker.write_text(fingerprint())


if __name__ == "__main__":
    if sys.argv[1:] == ["--check-app"]:
        check_app()
    elif sys.argv[1:] == ["--clean-app"]:
        if app := check_app():
            shutil.rmtree(app)
    elif sys.argv[1] == "--tree":
        main(*sys.argv[3:], tree=Path(sys.argv[2]))
    else:
        main(*sys.argv[1:])
