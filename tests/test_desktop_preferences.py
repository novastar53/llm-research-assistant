"""The native app and the CLI must agree on alias order and repository locations."""

import json
import subprocess
import sys
import tomllib

import pytest
from conftest import init_repo, run_git

from scientist import desktop_preferences as prefs
from scientist.cli import _configured_paths


def entry(alias, path):
    return {"alias": alias, "path": str(path)}


def test_private_helper_creates_and_reorders_the_cli_list(tmp_path, repo):
    config = tmp_path / "folder with spaces" / "repos.toml"
    other = init_repo(tmp_path / 'a "second" # study 测试')

    def request(action, **values):
        response = subprocess.run(
            [sys.executable, "-m", "scientist.desktop_preferences", str(config)],
            input=json.dumps(dict(action=action, **values)),
            text=True,
            capture_output=True,
            check=True,
        )
        return json.loads(response.stdout)

    assert request("load") == {"revision": "missing", "repositories": []}
    assert not config.parent.exists()
    rows = [entry("one", repo), entry("two", other)]
    assert request("save", revision="missing", repositories=rows) == {}
    assert config.stat().st_mode & 0o077 == 0
    saved = request("load")
    assert saved["repositories"] == rows
    assert request("save", revision=saved["revision"], repositories=rows[::-1]) == {}
    assert list(_configured_paths(config).items()) == [
        ("two", other.resolve()),
        ("one", repo.resolve()),
    ]
    revision = request("load")["revision"]
    assert request("save", revision=revision, repositories=[entry("renamed", repo)]) == {}
    assert _configured_paths(config) == {"renamed": repo.resolve()}
    assert run_git(other, "status", "--porcelain") == ""


def test_preserve_relative_paths_comments_and_other_tables(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    config = tmp_path / "repos.toml"
    first = init_repo(tmp_path / "r#1")
    other = init_repo(tmp_path / "r2")
    original = (
        "# my work\n[repositories] # visible\n# note\n"
        'one = "r#1" # keep\n'
        "two='~/r2' # also keep\n\n[editor]\nfont = 'System'\n"
    )
    config.write_bytes(original.replace("\n", "\r\n").encode())
    saved = prefs.load(config)
    prefs.save(config, saved["revision"], [saved["repositories"][1], entry("new", "r#1")])
    text = config.read_text()
    assert "two='~/r2' # also keep" in text
    assert all(comment in text for comment in ["# my work", "# visible", "# note", "# keep"])
    assert "\r\n" in config.read_bytes().decode()
    assert tomllib.loads(text)["editor"] == {"font": "System"}
    assert list(_configured_paths(config).items()) == [
        ("two", other.resolve()),
        ("new", first.resolve()),
    ]


@pytest.mark.parametrize("issue", ["empty", "duplicate", "alias", "path", "uncommitted", "long"])
def test_reject_invalid_changes_before_replacing_file(tmp_path, repo, issue):
    config = tmp_path / "repos.toml"
    config.write_text('[repositories]\nold = "missing"\n')
    before = config.read_bytes()
    items = [entry("valid", repo)]
    if issue == "empty":
        items = []
    if issue == "duplicate":
        items.append(entry("valid", repo))
    if issue == "alias":
        items.append(entry("unsafe.name", repo))
    if issue == "long":
        items.append(entry("a" * 65, repo))
    if issue == "path":
        items.append(entry("missing", tmp_path / "absent"))
    if issue == "uncommitted":
        items.append(entry("unborn", init_repo(tmp_path / "unborn.git", bare=True)))
    with pytest.raises(ValueError):
        prefs.save(config, prefs.load(config)["revision"], items)
    assert config.read_bytes() == before


def test_refuse_stale_changes_and_links(repo, tmp_path, monkeypatch):
    config = tmp_path / "repos.toml"
    config.write_text('[repositories]\nlab="old"\n')
    paths = [entry("fixed", repo)]
    with pytest.raises(ValueError, match="changed"):
        prefs.save(config, "missing", paths)
    alias = tmp_path / "alias.toml"
    alias.symlink_to(config)
    with pytest.raises(ValueError, match="symbolic link"):
        prefs.save(alias, prefs.load(alias)["revision"], paths)
    external = b'[repositories]\nmanual="elsewhere"\n'
    monkeypatch.setattr(prefs, "ResearchRepository", lambda _: config.write_bytes(external))
    with pytest.raises(ValueError, match="changed"):
        prefs.save(config, prefs.load(config)["revision"], paths)
    assert config.read_bytes() == external and alias.is_symlink()


def test_unsupported_layout_is_never_silently_rewritten(repo, tmp_path):
    config = tmp_path / "repos.toml"
    config.write_text('repositories = { lab="old" }\n')
    before = config.read_bytes()
    with pytest.raises(ValueError, match="one path per line"):
        prefs.save(config, prefs.load(config)["revision"], [entry("new", repo)])
    assert config.read_bytes() == before
