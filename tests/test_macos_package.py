"""Check packaging boundaries on every platform. macOS CI tests the real disk images."""

import json
from pathlib import Path

import pytest
from conftest import run_git


@pytest.fixture
def package(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "macos"))
    import prepare_runtime

    return prepare_runtime


def put(root: Path, relative: str, content: str = "test") -> Path:
    target = root / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content)
    return target


def test_runtime_stages_only_shippable_files(tmp_path, repo, monkeypatch, package):
    monkeypatch.setattr(package, "ROOT", repo)
    work = tmp_path / "working folder"
    resources = tmp_path / "Research Explorer.app/Contents/Resources"
    put(repo, "src/scientist/desktop.py")
    put(repo, "src/scientist/_sample.py")
    put(repo, "src/scientist/.env")
    put(repo, "LICENSE")
    run_git(repo, "add", "src")
    put(repo, "src/scientist/scratch.py")
    put(repo, ".venv/bin/rex")
    put(repo, "frontend/node_modules/example/LICENSE", "example notice")
    packages = {"node_modules/example": {"version": "1.0", "license": "MIT"}}
    put(repo, "frontend/package-lock.json", json.dumps({"packages": packages}))
    put(work, "python/bin/python3.12")
    put(work, "python/lib/python3.12/LICENSE.txt")
    put(work, "python/lib/python3.12/site-packages/pip/__init__.py")
    put(work, "python/lib/python3.12/os.py")
    put(work, "python/lib/libpython3.12.dylib")
    put(work, "git-src/COPYING")
    put(work, "git-src/git")
    put(work, "wheels/bin/uvicorn")
    put(work, "wheels/uvicorn/__init__.py")

    package.stage(work, resources)
    runtime = resources / "Runtime"
    assert {p.name for p in (runtime / "bin").iterdir()} == {"git", "python3.12"}
    site = runtime / "lib/python3.12/site-packages"
    assert {p.name for p in site.iterdir()} == {"uvicorn", "scientist"}
    assert {p.name for p in (site / "scientist").iterdir()} == {"desktop.py", "_sample.py"}
    assert "example notice" in (resources / "Licenses/Frontend.txt").read_text()


def test_source_cannot_link_outside_checkout(repo, tmp_path, package):
    path = repo / "src/scientist/linked.py"
    path.parent.mkdir(parents=True)
    path.symlink_to(put(tmp_path, "private"))
    run_git(repo, "add", "src")
    with pytest.raises(ValueError, match="source link"):
        package.copy_scientist(repo, tmp_path / "site")
