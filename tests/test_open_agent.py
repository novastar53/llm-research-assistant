"""Exercise the exact Terminal launcher with disposable stand-in CLIs."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest


def executable(path, script):
    path.write_text("#!/bin/sh\n" + script + "\n")
    path.chmod(0o700)


@pytest.mark.parametrize("name", ["codex", "claude"])
@pytest.mark.parametrize("shell", ["/bin/sh", "/bin/bash"])
def test_open_agent(tmp_path, name, shell):
    root = tmp_path.resolve()
    repo = root / "Lab's $(touch unexpected) & $PATH; 雪"
    repo.mkdir()
    (repo / ".git").touch()  # Linked worktrees use a gitfile.
    tools = root / "Research Explorer.app" / "Contents" / "Resources" / "Agent"
    tools.mkdir(parents=True)
    executable(tools / "scientist", "echo bundled")
    cli = root / "Local bin"
    cli.mkdir()
    executable(cli / name, 'pwd -P; echo "$0"; echo "$#"; scientist')
    # Never run an agent, interpreter or Scientist from the research directory.
    executable(repo / name, "exit 82")
    executable(repo / "scientist", "exit 83")
    (repo / ".env").write_text("exit 84")
    (root / "alias").symlink_to(repo, target_is_directory=True)
    launch = root / "research-explorer-test"

    def run():
        launch.mkdir(mode=0o700)
        command = launch / f"{name}.command"
        shutil.copyfile(Path(__file__).parents[1] / "macos/open-agent.sh", command)
        (launch / "target").write_text(f"{repo}\n{tools}\n")
        return subprocess.run(
            [shell, command],
            env={
                "HOME": str(root),
                "PATH": os.pathsep.join([".", "", repo.name, str(root / "alias"), str(cli)]),
            },
            cwd=root,
            text=True,
            capture_output=True,
            timeout=5,
        )

    result = run()
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [str(repo), str(cli / name), "0", "bundled"]
    assert not launch.exists()
    assert not (root / "unexpected").exists() and not (repo / "unexpected").exists()

    (repo / ".git").unlink()
    assert run().returncode != 0
    assert not launch.exists()
    repo.rename(root / "moved")
    (root / "moved" / ".git").mkdir()
    repo.symlink_to(root / "moved", target_is_directory=True)
    assert run().returncode != 0
    assert not launch.exists()
