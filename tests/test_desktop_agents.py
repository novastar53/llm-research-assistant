"""Exercise the private preferences helper in disposable homes, without a real installer."""

import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import add_experiment

from scientist import desktop_agents, desktop_cli

ROOT = Path(__file__).resolve().parents[1]


def script(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\nset -eu\n" + body + "\n")
    path.chmod(0o755)


@pytest.fixture
def tools(monkeypatch, tmp_path, repo):
    home = tmp_path / "test home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("SCIENTIST_REX", raising=False)
    monkeypatch.setenv("PATH", f"{home}/.local/bin:/usr/bin:/bin")
    resources = tmp_path / "Researcher's $App.app/Contents/Resources"
    agent = resources / "Agent"
    skill = agent / "research-explorer"
    (skill / "references").mkdir(parents=True)
    shutil.copy(ROOT / "AGENTS.md", skill / "references/AGENTS.md")
    shutil.copy(ROOT / "macos/agent-instructions.md", skill / "SKILL.md")
    shutil.copy(ROOT / "macos/agent-cli.sh", agent / "scientist")
    (agent / "scientist").chmod(0o755)
    # The actual interpreter comes from the disk image in the two native CI jobs.
    script(resources / "Runtime/bin/python3.12", f'exec {shlex.quote(sys.executable)} "$@"')
    config = home / ".config/scientist/repos.toml"
    config.parent.mkdir(parents=True)
    config.write_text(f'[repositories]\nlab = "{repo}"\n')
    return desktop_agents.AgentTools(resources, config, "")


def test_links_in_an_unrelated_working_directory(tools, tmp_path, repo, monkeypatch):
    add_experiment(repo, "trial")
    before = tools.config.read_bytes()
    monkeypatch.chdir(tmp_path)
    assert set(tools.run({"action": "status"})["links"].values()) == {"missing"}
    for key in tools.links:
        for _ in range(2):
            result = tools.run({"action": "install", "target": key})
            assert result["links"][key] == "linked"
    for key in ("codex", "claude"):
        link, _ = tools.links[key]
        assert (link / "SKILL.md").read_text().startswith("---\nname: research-explorer\n")
        assert (link / "references/AGENTS.md").is_file()

    # Isolated Python imports the installed package. This fixture also works in
    # a source-only test environment by using a tiny substitute entry point.
    interpreter = tools.resources / "Runtime/bin/python3.12"
    script(
        interpreter,
        f'''test "$1" = -IB && test "$2" = -m && test "$3" = scientist.desktop_cli
shift 3
exec {shlex.quote(sys.executable)} -B -m scientist.desktop_cli "$@"''',
    )
    monkeypatch.setenv("PYTHONPATH", str(ROOT / "src"))
    graph = json.loads(subprocess.check_output(["scientist", "--repo", "@lab", "graph"]))
    assert graph["nodes"][0]["manifest"]["id"] == "trial"
    assert (
        "CLI verified. Readable Git repositories: 1." in tools.run({"action": "verify"})["checks"]
    )
    for key, (link, target) in tools.links.items():
        tools.run({"action": "remove", "target": key})
        assert not link.is_symlink() and target.exists()
    assert tools.config.read_bytes() == before


@pytest.mark.parametrize("key", ["cli", "codex", "claude"])
@pytest.mark.parametrize("existing", ["file", "directory", "broken-link"])
def test_custom_files_are_never_overwritten_or_removed(tools, key, existing):
    path, _ = tools.links[key]
    path.parent.mkdir(parents=True)
    if existing == "file":
        path.write_text("custom")
    elif existing == "directory":
        path.mkdir()
    else:
        path.symlink_to("/missing")
    assert tools.run({"action": "status"})["links"][key] == "conflict"
    for action in ("install", "remove"):
        with pytest.raises(ValueError, match="untouched"):
            tools.run({"action": action, "target": key})
    assert os.path.lexists(path)


def test_verification_detects_stale_linked_cli(tools):
    tools.run({"action": "install", "target": "cli"})
    script(tools.links["cli"][1], 'if [ "$1" = repos ]; then echo "{}"; else exit 2; fi')
    assert any("lacks workspace migration" in s for s in tools.run({"action": "verify"})["checks"])


def test_fixed_destinations_only(tools, tmp_path):
    with pytest.raises(ValueError):
        tools.run({"action": "install", "target": "../anything"})
    outside = tmp_path / "outside"
    outside.mkdir()
    (Path.home() / ".agents").symlink_to(outside)
    with pytest.raises(ValueError, match="outside"):
        tools.run({"action": "install", "target": "codex"})
    assert not list(outside.iterdir())


def test_rex_is_optional_pinned_and_never_installed_implicitly(tools, monkeypatch):
    record = Path.home() / "install.txt"
    monkeypatch.setenv("RUNPOD_API_KEY", "private")
    monkeypatch.setenv("PATH", f"{tools.resources}/Runtime/bin:{os.environ['PATH']}")
    script(
        tools.bin / "uv",
        """test -z "${RUNPOD_API_KEY-}"
test "$GIT_TERMINAL_PROMPT" = 0
printf '%s\\n' "$@" "$PATH" > "$HOME/install.txt"
printf '#!/bin/sh\\ntest "$1" = --version || exit 5\\necho rex 0.2.0\\n' > "$UV_TOOL_BIN_DIR/rex"
chmod +x "$UV_TOOL_BIN_DIR/rex" """,
    )
    for action in ("verify", "status"):
        assert tools.run({"action": action})["canInstall"]
    assert not record.exists()
    result = tools.run({"action": "install-rex"})
    assert "Detected rex 0.2.0." in result["checks"]
    assert not result["canInstall"]
    lines = record.read_text().splitlines()
    assert lines[:-1] == desktop_agents.INSTALL
    assert lines[-2].endswith("@8f2d16ee3016d424cc691642f61b9ced82a0a551")
    assert str(tools.resources) not in lines[-1]
    with pytest.raises(ValueError):
        tools.run({"action": "install-rex"})


def test_verification_does_not_expose_credential_errors(tools):
    script(tools.bin / "rex", "echo SECRET >&2; exit 42")
    assert "SECRET" not in json.dumps(tools.run({"action": "verify"}))
    assert "rex version check failed." in tools.run({"action": "verify"})["checks"]


def test_cli_keeps_the_rex_environment_separate(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "prefix", str(tmp_path / "Runtime"))
    monkeypatch.setenv("PATH", "/system/bin")
    monkeypatch.setattr(desktop_cli.git, "_SAFE_ENV", {})

    def main(*, static_dir):
        assert static_dir == tmp_path / "Web"
        assert str(tmp_path / "Runtime/bin") not in os.environ["PATH"]
        assert desktop_cli.git._SAFE_ENV["PATH"].startswith(str(tmp_path / "Runtime/bin"))
        return 7

    monkeypatch.setattr(desktop_cli.cli, "main", main)
    assert desktop_cli.main() == 7
