"""Exercise the exact Terminal launcher with disposable stand-in CLIs."""

import os
import shlex
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
from conftest import init_repo

from scientist.session_store import Research, Session, SessionStore


def executable(path, script):
    path.write_text("#!/bin/sh\n" + script + "\n")
    path.chmod(0o700)


@pytest.mark.parametrize("name", ["codex", "claude"])
@pytest.mark.parametrize("shell", ["/bin/sh", "/bin/bash"])
def test_open_agent(tmp_path, name, shell):
    root = tmp_path.resolve()
    repo = root / "Lab's $(touch unexpected) & $PATH; 雪"
    init_repo(repo)
    store = SessionStore()
    with store.locked():
        store.save(
            Session(
                version=1,
                id="a" * 32,
                name="Test",
                directory=str(repo),
                alias=None,
                research=Research(experiments=[]),
            ),
            create=True,
        )
    tools = root / "Research Explorer.app" / "Contents" / "Resources" / "Agent"
    tools.mkdir(parents=True)
    executable(
        tools / "scientist",
        'if [ "$#" = 0 ]; then echo bundled; exit; fi\n'
        f'exec {shlex.quote(sys.executable)} -m scientist.cli "$@"',
    )
    skill = tools / "research-explorer/SKILL.md"
    skill.parent.mkdir()
    shutil.copyfile(Path(__file__).parents[1] / "macos/agent-instructions.md", skill)
    cli = root / "Local bin"
    cli.mkdir()
    executable(
        cli / name,
        'pwd -P; echo "$0"; echo "$#"; scientist; echo "$SCIENTIST_SESSION"; '
        'printf "%s\\n%s" "$1" "$2"',
    )
    # Never run an agent, interpreter or Scientist from the research directory.
    executable(repo / name, "exit 82")
    executable(repo / "scientist", "exit 83")
    (repo / ".env").write_text("exit 84")
    (root / "alias").symlink_to(repo, target_is_directory=True)
    launch = root / "research-explorer-test"

    def run(instructions=1, session="a" * 32, revision="1"):
        launch.mkdir(mode=0o700)
        command = launch / f"{name}.command"
        shutil.copyfile(Path(__file__).parents[1] / "macos/open-agent.sh", command)
        (launch / "target").write_text(f"{repo}\n{tools}\n{session}\n{instructions}\n{revision}\n")
        return subprocess.run(
            [shell, command],
            env={
                "HOME": str(root),
                "XDG_STATE_HOME": os.environ["XDG_STATE_HOME"],
                "PYTHONPATH": os.pathsep.join(sys.path),
                "PATH": os.pathsep.join([".", "", repo.name, str(root / "alias"), str(cli)]),
            },
            cwd=root,
            text=True,
            capture_output=True,
            timeout=5,
        )

    result = run()
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert lines[:5] == [str(repo), str(cli / name), "2", "bundled", "a" * 32]
    prompt = "\n".join(lines[6:])
    if name == "codex":
        assert lines[5] == "-c"
        prompt = tomllib.loads(prompt)["developer_instructions"]
    else:
        assert lines[5] == "--append-system-prompt"
    assert prompt == skill.read_text().strip()
    assert "scientist context" in prompt and str(repo) not in prompt
    assert run(instructions=0).stdout.splitlines()[2] == "0"
    assert run(session="bad id").returncode != 0
    for invalid in ("", "0", "1 --bad"):
        assert "Invalid Scientist session revision" in run(revision=invalid).stderr
    # Another window saved a selection after confirmation but before Terminal started.
    with store.locked():
        item = store.read("a" * 32)
        item.revision += 1
        store.save(item)
    stale = run()
    assert stale.returncode != 0 and not stale.stdout and "Session changed" in stale.stderr
    assert run(revision="2").returncode == 0
    assert not launch.exists()
    assert not (root / "unexpected").exists() and not (repo / "unexpected").exists()

    (repo / ".git").rename(root / "moved-git")
    assert run(revision="2").returncode != 0
    assert not launch.exists()
    repo.rename(root / "moved")
    (root / "moved" / ".git").mkdir()
    repo.symlink_to(root / "moved", target_is_directory=True)
    assert run(revision="2").returncode != 0
    assert not launch.exists()
