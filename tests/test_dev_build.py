"""Exercise the actual Makefile and change detection without installing dependencies."""

import os
import plistlib
import runpy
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
    (root / "test home").mkdir()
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
agent="$2/Contents/Resources/Agent"
mkdir -p "$agent/research-explorer/references"
printf '#!/bin/sh\\nexec "%s/.venv/bin/python" "$@"\\n' "$PWD" > "$agent/scientist"
chmod +x "$agent/scientist"
echo skill > "$agent/research-explorer/SKILL.md"
echo instructions > "$agent/research-explorer/references/AGENTS.md"
if test -e incomplete; then chmod -x "$agent/scientist"; fi
""")
    return root


def make(root, *targets, fail=False, error=None, message=None):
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
            "HOME": str(root / "test home"),
        },
    )
    assert (result.returncode != 0) == fail, result.stdout + result.stderr
    if message:
        assert message in result.stdout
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


@pytest.fixture
def links(checkout):
    home = checkout / "test home"
    return [
        home / ".local/bin/scientist",
        home / ".agents/skills/research-explorer",
        home / ".claude/skills/research-explorer",
    ]


def test_links_build_once_and_follow_restart(checkout, links):
    assert make(checkout, "links") == ["sync", "ci", "web", "swift"]
    agent = checkout.resolve() / "build/Research Explorer.app/Contents/Resources/Agent"
    assert [link.readlink() for link in links] == [agent / link.name for link in links]
    before = [link.lstat() for link in links]
    assert make(checkout, "links") == []
    (checkout / "AGENTS.md").write_text("new")
    assert make(checkout, "restart") == ["stop", "swift", "open"]
    assert all(os.path.samestat(old, link.lstat()) for old, link in zip(before, links, strict=True))
    assert os.access(links[0], os.X_OK)
    assert all((link / "SKILL.md").is_file() for link in links[1:])


def test_links_migrate_installed_copies_only_on_request(checkout, links):
    # Cover both a dangling link and a live link to an existing skill directory.
    home = checkout / "test home"
    resources = Path("Research Explorer.app/Contents/Resources/Agent")
    installed = home / "Applications" / resources / "research-explorer"
    installed.mkdir(parents=True)
    (installed / "SKILL.md").write_text("original")
    for link in links[:2]:
        link.parent.mkdir(parents=True)
    old = Path("/Applications") / resources / "scientist"
    links[0].symlink_to(old)
    links[1].symlink_to(installed)
    make(checkout, "restart", message="Run make links")
    assert links[0].readlink() == old and links[1].readlink() == installed
    assert not links[2].is_symlink()
    assert make(checkout, "links") == []
    assert (installed / "SKILL.md").read_text() == "original"
    assert [link.readlink() for link in links] == [
        checkout.resolve() / "build" / resources / link.name for link in links
    ]


@pytest.mark.parametrize("kind", ["file", "directory", "broken", "other checkout", "escape"])
def test_links_preflight_every_destination(checkout, links, kind):
    first, missing, last = links
    first.parent.mkdir(parents=True)
    old = Path("/Applications/Research Explorer.app/Contents/Resources/Agent/scientist")
    first.symlink_to(old)
    outside = checkout / "elsewhere"
    outside.mkdir()
    if kind == "escape":
        last.parent.parent.symlink_to(outside)
    else:
        last.parent.mkdir(parents=True)
        if kind == "file":
            last.write_text("user file")
        elif kind == "directory":
            last.mkdir()
            (last / "SKILL.md").write_text("custom skill")
        elif kind == "other checkout":
            last.symlink_to(
                outside / "build/Research Explorer.app/Contents/Resources/Agent/research-explorer"
            )
        else:
            last.symlink_to("unrelated")
        original = last.lstat()
    make(
        checkout, "links", fail=True, error="outside your home" if kind == "escape" else "Conflict"
    )
    assert not list(outside.iterdir())
    assert first.readlink() == old
    assert not missing.parent.exists()
    if kind != "escape":
        assert os.path.samestat(original, last.lstat())


def test_shared_skill_folder(checkout, links):
    _, codex, claude = links
    codex.parent.mkdir(parents=True)
    claude.parent.parent.mkdir()
    claude.parent.symlink_to(codex.parent)
    make(checkout, "links")
    assert codex.readlink() == claude.readlink()
    assert (claude / "SKILL.md").is_file()


def test_links_reject_incomplete_app(checkout, links):
    (checkout / "incomplete").touch()
    make(checkout, "links", fail=True, error="not executable")
    assert not any(link.is_symlink() for link in links)


@pytest.fixture
def installed_links(links):
    base = Path("/Applications/Research Explorer.app/Contents/Resources/Agent")
    for link in links:
        link.parent.mkdir(parents=True)
        link.symlink_to(base / link.name)
    return {link: link.readlink() for link in links}


def test_links_check_cached_launcher_before_migration(checkout, installed_links):
    make(checkout)
    python = checkout / ".venv/bin/python"
    assert not python.is_symlink()
    python.chmod(0o644)
    make(checkout, "links", fail=True, error="Cannot run development Scientist")
    for link, old in installed_links.items():
        assert link.readlink() == old


@pytest.mark.skipif(os.geteuid() == 0, reason="root bypasses directory permissions")
def test_links_stage_every_destination_before_migration(checkout, links, installed_links):
    before = [link.lstat() for link in links]
    folder = links[-1].parent
    folder.chmod(0o555)
    try:
        make(checkout, "links", fail=True, error="Permission denied")
    finally:
        folder.chmod(0o755)
    for link, original in zip(links, before, strict=True):
        assert os.path.samestat(link.lstat(), original)
        assert link.readlink() == installed_links[link]
        assert list(link.parent.iterdir()) == [link]


def test_links_undo_replacements_and_creations_on_late_failure(
    checkout, links, installed_links, monkeypatch
):
    make(checkout)
    cli, codex, claude = links
    codex.unlink()
    monkeypatch.chdir(checkout)
    monkeypatch.setenv("HOME", str(checkout / "test home"))
    replace = Path.replace

    def fail_last(path, dest):
        if dest == claude:
            assert cli.readlink() != installed_links[cli]
            assert codex.is_symlink()
            raise OSError("late failure")
        return replace(path, dest)

    monkeypatch.setattr(Path, "replace", fail_last)
    with pytest.raises(OSError, match="late failure"):
        runpy.run_path("macos/dev_build.py")["agent_links"]()
    assert cli.readlink() == installed_links[cli]
    assert not list(codex.parent.iterdir())
    assert claude.readlink() == installed_links[claude]
