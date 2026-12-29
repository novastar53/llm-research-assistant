"""Exercise the local DMG command with real Git and stand-ins for Mac tooling."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest
from conftest import init_repo, run_git


@pytest.fixture
def local_mac(tmp_path, monkeypatch):
    repo = init_repo(tmp_path / "research explorer")
    scripts = repo / "macos"
    scripts.mkdir()
    wrapper = scripts / "build-local-arm64.sh"
    shutil.copyfile(Path(__file__).parents[1] / "macos" / wrapper.name, wrapper)
    tools = tmp_path / "tools"
    tools.mkdir()
    for name, body in {
        "uname": 'if [ "$1" = -s ]; then echo Darwin; else echo "${ARCH:-arm64}"; fi',
        "npm": 'test "$*" = "ci --prefix frontend" && touch npm-done',
        "lsof": 'exit "${PORT_FREE:-1}"',
        "xcrun": 'test "$*" = "--find swiftc"',
        "uv": ":",
        "hdiutil": ":",
        "codesign": ":",
    }.items():
        tool = tools / name
        tool.write_text("#!/bin/sh\n" + body + "\n")
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", str(tools) + os.pathsep + os.environ["PATH"])
    scratch = tmp_path / "temp dir"
    scratch.mkdir()
    monkeypatch.setenv("TMPDIR", str(scratch))
    (scripts / "package.sh").write_text("""set -eu
test -f npm-done
mkdir dist
cp README.md dist/Research-Explorer-arm64.dmg
cd dist
shasum -a 256 Research-Explorer-arm64.dmg > Research-Explorer-arm64.dmg.sha256
""")
    (scripts / "verify-dmg.sh").write_text("""set -eu
case "${VERIFY:-ok}" in
  fail) exit 42 ;;
  corrupt) echo bad >> dist/Research-Explorer-arm64.dmg ;;
esac
""")
    run_git(repo, "add", "macos")
    run_git(repo, "commit", "-qm", "buildable")
    sha = run_git(repo, "rev-parse", "HEAD").strip()

    def build(*args, **env):
        return subprocess.run(
            ["bash", str(wrapper), *args],
            cwd=tmp_path,
            text=True,
            capture_output=True,
            env={**os.environ, **env},
            timeout=20,
        )

    return repo, sha, build, scratch


def test_local_dmg_is_pinned_and_repeatable(local_mac):
    repo, sha, build, scratch = local_mac
    readme = repo / "README.md"
    readme.write_text("new commit")
    run_git(repo, "commit", "-qam", "advance HEAD")
    readme.write_text("unsaved work")
    for _ in range(2):
        result = build(sha)
        assert result.returncode == 0, result.stderr
    builds = list((repo / "dist").iterdir())
    assert len(builds) == 2
    for folder in builds:
        assert (folder / "source-commit.txt").read_text().strip() == sha
        assert (folder / "Research-Explorer-arm64.dmg").read_text() == "# research\n"
    assert readme.read_text() == "unsaved work"
    assert not (repo / "npm-done").exists()
    assert not list(scratch.iterdir())


@pytest.mark.parametrize(
    "env", [{"ARCH": "x86_64"}, {"PORT_FREE": "0"}, {"VERIFY": "fail"}, {"VERIFY": "corrupt"}]
)
def test_failed_local_dmg_is_never_exported(local_mac, env):
    repo, _, build, scratch = local_mac
    assert build(**env).returncode != 0
    assert not (repo / "dist").exists()
    assert not list(scratch.iterdir())
