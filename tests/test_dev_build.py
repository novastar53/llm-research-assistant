"""Exercise the actual Makefile and change detection without installing dependencies."""

import os
import plistlib
import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.fixture
def checkout(tmp_path):
    source = Path(__file__).resolve().parents[1]
    root = tmp_path / "research checkout"
    (root / "macos").mkdir(parents=True)
    (root / "frontend/src").mkdir(parents=True)
    (root / "bin").mkdir()
    (root / "frontend/benchmarks").mkdir()
    (root / "dev.plist").write_bytes(
        plistlib.dumps(
            {
                "CFBundleIdentifier": "com.vikrampawar.ResearchExplorer",
                "ScientistCheckout": str(root.resolve()),
            }
        )
    )
    for path in ("Makefile", "macos/dev_build.py", "macos/install.sh"):
        shutil.copy(source / path, root / path)
    for path in (
        "macos/main.swift",
        "frontend/src/index.ts",
        "uv.lock",
        "frontend/package-lock.json",
    ):
        (root / path).write_text("original")

    def tool(name, script):
        path = root / "bin" / name
        path.write_text("#!/bin/sh\nset -e\n" + script + "\n")
        path.chmod(0o755)

    tool("stub", "exit 0")
    tool("uname", "echo Darwin")
    tool("uv", "echo sync >> log; mkdir -p .venv/bin; cp bin/stub .venv/bin/python")
    tool(
        "npm",
        """
case "$1" in
  ci) echo ci >> log; mkdir -p frontend/node_modules/.bin; touch frontend/node_modules/.bin/vite ;;
  run) echo web >> log; mkdir -p frontend/dist/assets;
       touch frontend/dist/index.html frontend/dist/assets/app.js; test ! -f fail ;;
  *) exit 1 ;;
esac""",
    )
    tool("open", 'test -d "$1"; echo open >> log')
    tool("xcrun", 'if [ "$1" = "--find" ]; then exit 0; fi; echo stop >> log; test ! -f busy')
    # Exercise the actual installer and stub only compilation and signing.
    (root / "macos/build-app.sh").write_text("""
set -eu
test "$3" = development
test "$4" = true
echo swift >> log
mkdir -p "$2/Contents/MacOS" "$2/Contents/Resources"
cp dev.plist "$2/Contents/Info.plist"
touch "$2/Contents/MacOS/ResearchExplorer" "$2/Contents/Resources/AppIcon.icns"
""")
    return root


def make(root, *targets, fail=False, error=None):
    log = root / "log"
    log.write_text("")
    result = subprocess.run(
        ["make", *targets],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=25,
        env={
            **os.environ,
            "PATH": str(root / "bin") + os.pathsep + os.environ["PATH"],
            "MAKEFLAGS": "",
        },
    )
    assert (result.returncode != 0) == fail, result.stdout + result.stderr
    if error:
        assert error in result.stderr
        assert "Traceback" not in result.stderr
    return log.read_text().splitlines()


def test_incremental_build(checkout):
    root = checkout
    assert make(root) == ["sync", "ci", "web", "swift"]
    assert make(root, "run") == ["open"]
    (root / "backend.py").touch()
    assert make(root, "restart") == ["stop", "open"]
    (root / "frontend/src/index.ts").write_text("edited")
    assert make(root) == ["web"]
    (root / "frontend/src/index.ts").unlink()
    assert make(root) == ["web"]
    (root / "macos/main.swift").write_text("edit")
    assert make(root) == ["swift"]
    (root / "AGENTS.md").write_text("instructions")
    assert make(root) == ["swift"]
    (root / "uv.lock").write_text("lock")
    assert make(root) == ["sync"]
    (root / "frontend/package-lock.json").write_text("lock")
    assert make(root) == ["ci", "web"]
    (root / "frontend/dist/index.html").unlink()
    assert make(root) == ["web"]
    (root / "build/other").touch()
    make(root, "clean")
    assert (root / "build/other").exists()
    assert make(root) == ["web", "swift"]


def test_restart_stops_on_error_and_retries_failed_build(checkout):
    root = checkout
    (root / "busy").touch()
    assert make(root, "restart", fail=True) == ["stop"]
    (root / "busy").unlink()
    make(root)
    (root / "fail").touch()
    path = root / "frontend/src/index.ts"
    path.write_text("bad")
    assert make(root, "run", fail=True) == ["web"]
    path.write_text("original")
    (root / "fail").unlink()
    assert make(root, "run") == ["web", "open"]


def test_missing_outputs_and_benchmark_sources(checkout):
    make(checkout)
    (checkout / "frontend/dist/assets/app.js").unlink()
    assert make(checkout) == ["web"]
    (checkout / "build/Research Explorer.app/Contents/Resources/AppIcon.icns").unlink()
    assert make(checkout) == ["swift"]
    (checkout / "frontend/benchmarks/example.ts").write_text("change")
    assert make(checkout) == ["web"]


@pytest.mark.parametrize("field", ["CFBundleIdentifier", "ScientistCheckout"])
def test_clean_refuses_foreign_app(checkout, field):
    make(checkout)
    plist = checkout / "build/Research Explorer.app/Contents/Info.plist"
    info = plistlib.loads(plist.read_bytes())
    info[field] = "foreign"
    plist.write_bytes(plistlib.dumps(info))
    make(checkout, "app", fail=True)
    make(checkout, "clean", fail=True)
    assert plist.exists()
    assert (checkout / "frontend/dist/index.html").exists()


@pytest.mark.parametrize("data", [None, b"broken", b"<?xml version='1.0'?><plist>"])
def test_damaged_bundle_is_preserved_until_moved(checkout, data):
    make(checkout)
    app = checkout / "build/Research Explorer.app"
    plist = app / "Contents/Info.plist"
    if data is None:
        plist.unlink()
    else:
        data = data.ljust(plist.stat().st_size)
        plist.write_bytes(data)
    for target in ("app", "clean"):
        make(checkout, target, fail=True, error="to a safe location")
        assert (app / "Contents/MacOS/ResearchExplorer").exists()
        assert not plist.exists() if data is None else plist.read_bytes() == data
    backup = checkout / "saved.app"
    app.rename(backup)
    assert make(checkout) == ["swift"]
    make(checkout, "clean")
    assert backup.exists()
    assert not app.exists()
