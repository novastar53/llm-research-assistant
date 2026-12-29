"""Exercise the actual Makefile and change detection without installing dependencies."""

import os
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
    for path in ("Makefile", "macos/dev_build.py"):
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

    tool("uname", "echo Darwin")
    tool("uv", "echo sync >> log; mkdir -p .venv/bin; touch .venv/bin/python")
    tool(
        "npm",
        """
case "$1" in
  ci) echo ci >> log; mkdir -p frontend/node_modules/.bin; touch frontend/node_modules/.bin/vite ;;
  run) echo web >> log; mkdir -p frontend/dist; touch frontend/dist/index.html; test ! -f fail ;;
  *) exit 1 ;;
esac""",
    )
    tool("open", 'test -d "$1"; echo open >> log')
    tool("xcrun", "echo stop >> log; test ! -f busy")
    (root / "macos/install.sh").write_text("""
set -eu
test "$*" = "--monitor-runs --output-dir build"
echo swift >> log
mkdir -p "build/Research Explorer.app/Contents/MacOS"
touch "build/Research Explorer.app/Contents/MacOS/ResearchExplorer"
""")
    return root


def make(root, *targets, fail=False):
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
