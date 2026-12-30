"""Exercise the exact Terminal launcher with disposable stand-in CLIs."""

import json
import os
import shlex
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
from conftest import add_experiment, advance_branch, init_repo, run_git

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
    briefing = tools / "agent-briefing.md"
    shutil.copyfile(Path(__file__).parents[1] / "macos/agent-briefing.md", briefing)
    cli = root / "Local bin"
    cli.mkdir()
    executable(
        cli / name,
        'pwd -P; echo "$0"; echo "$#"; scientist; echo "$SCIENTIST_SESSION"; '
        'for arg do printf "%s\\000" "$arg"; done',
    )
    # Never run an agent, interpreter or Scientist from the research directory.
    executable(repo / name, "exit 82")
    executable(repo / "scientist", "exit 83")
    (repo / ".env").write_text("exit 84")
    (root / "alias").symlink_to(repo, target_is_directory=True)
    launch = root / "research-explorer-test"

    def run(
        instructions=1,
        session="a" * 32,
        revision="1",
        initialize=1,
        *,
        timeout=5,
        workspace="auto",
        experiment="",
    ):
        launch.mkdir(mode=0o700)
        command = launch / f"{name}.command"
        shutil.copyfile(Path(__file__).parents[1] / "macos/open-agent.sh", command)
        (launch / "target").write_text(
            f"{repo}\n{tools}\n{session}\n{instructions}\n{revision}\n{initialize}\n{workspace}\n{experiment}\n"
        )
        return subprocess.run(
            [shell, command],
            env={
                "HOME": str(root),
                "SCIENTIST_CLI": str(repo / "scientist"),
                "XDG_STATE_HOME": os.environ["XDG_STATE_HOME"],
                "PYTHONPATH": os.pathsep.join(sys.path),
                "PATH": os.pathsep.join([".", "", repo.name, str(root / "alias"), str(cli)]),
            },
            cwd=root,
            text=True,
            capture_output=True,
            timeout=timeout,
        )

    for instructions in (0, 1):
        for initialize in (0, 1):
            result = run(instructions=instructions, initialize=initialize)
            assert result.returncode == 0, result.stderr
            *lines, raw = result.stdout.split("\n", 5)
            count = 2 * instructions + initialize
            assert lines == [str(repo), str(cli / name), str(count), "bundled", "a" * 32]
            args = raw.split("\0")
            assert args.pop() == "" and len(args) == count
            if instructions:
                flag, content = args[:2]
                if name == "codex":
                    assert flag == "-c"
                    content = tomllib.loads(content)["developer_instructions"]
                else:
                    assert flag == "--append-system-prompt"
                assert '"$SCIENTIST_CLI" context' in content
                assert content == skill.read_text().strip()
            if initialize:
                prompt = args[-1]
                assert prompt.endswith(briefing.read_text().strip())
                assert "scientist context" in prompt and "git show" in prompt
                assert '"$SCIENTIST_CLI" context' in prompt
                # Both skill modes must keep the first turn local. An exact source
                # revision can miss runs recorded by a later journal commit.
                assert "scientist runs" not in prompt and "rex " not in prompt
                assert "read-only" in prompt and "local evidence only" in prompt
                assert "Live run status was not checked" in prompt
                assert "earlier commit" in prompt and "explicitly requests" in prompt
                if instructions:
                    assert "local evidence only" in content
                assert ("$SCIENTIST_SKILL_DIR/references/AGENTS.md" in prompt) == bool(instructions)
            assert str(repo) not in raw and "a" * 32 not in raw

    for invalid in ("", "2", "1 --bad"):
        assert "Invalid agent launch options" in run(initialize=invalid).stderr
        assert "Invalid agent launch options" in run(instructions=invalid).stderr
        assert not launch.exists()
    text = briefing.read_text()
    briefing.unlink()
    assert "Missing startup briefing" in run().stderr
    assert run(initialize=0).returncode == 0
    briefing.write_text("")
    assert "Empty startup briefing" in run().stderr
    briefing.write_text(text)
    assert run(session="bad id").returncode != 0
    assert "Invalid workspace" in run(workspace="unknown").stderr
    assert "Invalid experiment" in run(workspace="experiment", experiment="study;exit").stderr
    for invalid in ("", "0", "1 --bad"):
        assert "Invalid Scientist session revision" in run(revision=invalid).stderr
    # Keep an older experiment pin even when the branch and local checkout differ.
    pinned = add_experiment(repo, "private-target")
    advance_branch(repo, "experiments/private-target", "blog.md", "Later findings")
    run_git(repo, "checkout", "--quiet", "main")
    (cli / "git").symlink_to(shutil.which("git"))
    # Simulate a login profile moving a stale binary ahead of the app after attach.
    executable(cli / "scientist", "exit 86")
    executable(
        cli / name,
        """
set -eu
case "$*" in *private-target*) exit 85 ;; esac
export PATH="$HOME/Local bin:$PATH"
test "$(command -v scientist)" = "$HOME/Local bin/scientist"
test "$SCIENTIST_WORKSPACE_MODE" = snapshot
test "$(git rev-parse HEAD)" = "$(git rev-parse experiments/private-target~1)"
"$SCIENTIST_CLI" workspace --help >/dev/null
"$SCIENTIST_CLI" context
""",
    )
    # Another window saved a selection after confirmation but before Terminal started.
    with store.locked():
        item = store.read("a" * 32)
        item.research = Research.model_validate(
            {
                "experiments": [{"id": "private-target", "commit": pinned}],
                "focus": "private-target",
            }
        )
        item.revision += 1
        store.save(item)
    stale = run()
    assert stale.returncode != 0 and not stale.stdout and "Session changed" in stale.stderr
    # This path starts three Python CLIs (attach, workspace help and context)
    # and resolves the pin twice. Allow for cold starts on shared macOS runners.
    launched = run(revision="2", timeout=20)
    assert launched.returncode == 0, launched.stderr
    context = json.loads(launched.stdout)
    assert context["revision"] == 2
    assert context["research"]["focus"] == "private-target"
    assert context["research"]["selected"][0]["commit"] == pinned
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
