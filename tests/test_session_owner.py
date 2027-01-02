"""Real processes, kernel locks and a disposable Explorer. No model invocation."""

import json
import os
import select
import signal
import subprocess
import sys
from contextlib import ExitStack

import pytest
from conftest import add_experiment, run_git
from test_navigation import serve
from test_research_sessions import CONTEXT, CREATE, RESEARCH

from scientist.session_store import SessionStore


@pytest.fixture
def agents(tmp_path, repo, monkeypatch):
    tools = tmp_path / "Local tools"
    tools.mkdir()
    for name in ("codex", "claude"):
        exe = tools / name
        exe.write_text("""#!/bin/sh
test "$SCIENTIST_SESSION" = "$SCIENTIST_OWNER_SESSION" || exit 2
echo "$SCIENTIST_SESSION"
read -r done
""")
        exe.chmod(0o755)
    monkeypatch.setenv("PATH", str(tools) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(sys.path))
    monkeypatch.delenv("SCIENTIST_SESSION", raising=False)
    monkeypatch.delenv("SCIENTIST_OWNER_SESSION", raising=False)
    with ExitStack() as cleanup:

        def start(key, agent="codex", cwd=repo):
            proc = subprocess.Popen(
                [sys.executable, "-m", "scientist.cli", "session", "attach", key, "--agent", agent],
                cwd=cwd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )

            def stop():
                if proc.poll() is None:
                    proc.kill()
                proc.wait(timeout=5)

            cleanup.callback(stop)
            return proc

        yield start


def ready(p):
    assert select.select([p.stdout], [], [], 10)[0]
    return p.stdout.readline().strip()


def state(client, key):
    return next(row["ownership"] for row in client.get(CREATE).json() if row["id"] == key)


def test_contested_launch_restart_and_release(repo, agents):
    sha = add_experiment(repo, "one")
    run_git(repo, "switch", "main")
    with serve(repo) as (c, _):
        key = c.post(CREATE, json={"name": "A", "experiment": "one"}).json()["id"]
        assert state(c, key) == {"state": "detached"}
        a, b = agents(key), agents(key, "claude")
        results = [ready(a), ready(b)]
        assert sorted(results) == ["", key]
        owner, loser = (a, b) if results[0] else (b, a)
        assert loser.wait(timeout=5) == 1
        assert "attached" in loser.stderr.read()
        expected = {"state": "attached", "agent": "codex" if owner is a else "claude"}
        assert state(c, key) == expected
        updated = c.get(CREATE).json()[0]["updated_at"]
        renamed = c.post(
            CREATE + "/rename?session=" + key,
            json={"name": "Active review", "expected_update": updated},
        ).json()
        assert renamed["ownership"] == expected and renamed["revision"] == 1
        assert (
            c.post(
                CREATE + "/close?session=" + key, json={"expected_update": renamed["updated_at"]}
            ).status_code
            == 409
        )
        assert c.get(CONTEXT + key).json()["research"]["selected"][0]["commit"] == sha
        assert c.post(RESEARCH + key + "&revision=1", json={"experiments": []}).json() == {
            "revision": 2
        }
    assert owner.poll() is None
    assert agents(key).wait(timeout=10) == 1
    with serve(repo) as (c, _):
        assert state(c, key) == expected
        owner.kill()
        owner.wait(timeout=5)
        assert state(c, key) == {"state": "detached"}
        replacement = agents(key, "claude")
        assert ready(replacement) == key
        assert state(c, key) == {"state": "attached", "agent": "claude"}
        assert c.get(CONTEXT + key).json()["revision"] == 2
        replacement.communicate("done\n", timeout=5)
        assert replacement.returncode == 0
        assert state(c, key) == {"state": "detached"}
        assert c.post(CREATE + "/close?session=" + key, json={}).is_success
        assert not (SessionStore().root / key).exists()
        assert agents(key).wait(timeout=10) == 1


def test_parallel_sessions_and_terminal_hangup(repo, agents, monkeypatch):
    with serve(repo) as (client, _):
        a, b = [client.post(CREATE, json={"name": name}).json()["id"] for name in ("A", "B")]
        first, second = agents(a), agents(b, "claude")
        assert [ready(first), ready(second)] == [a, b]
        first.send_signal(signal.SIGHUP)
        first.wait(timeout=5)
        assert state(client, a) == {"state": "detached"}
        assert state(client, b) == {"state": "attached", "agent": "claude"}
        monkeypatch.setenv("SCIENTIST_OWNER_SESSION", b)
        monkeypatch.setenv("SCIENTIST_SESSION", b)
        assert agents(a).wait(timeout=10) == 1
        other = subprocess.run(
            [sys.executable, "-m", "scientist.cli", "context", "--session", a],
            text=True,
            capture_output=True,
            timeout=10,
        )
        assert other.returncode == 1 and not other.stdout
        assert (
            json.loads(
                subprocess.check_output(
                    [sys.executable, "-m", "scientist.cli", "context"], timeout=10
                )
            )["id"]
            == b
        )


def test_failed_launch_never_strands_lock(repo, agents, tmp_path):
    with serve(repo) as (client, _):
        key = client.post(CREATE, json={"name": "A"}).json()["id"]
        assert agents(key, cwd=tmp_path).wait(timeout=10) == 1
        bad = tmp_path / "Local tools/codex"
        bad.write_text("#!/missing-interpreter\n")
        assert agents(key).wait(timeout=10) == 1
        assert state(client, key) == {"state": "detached"}
        p = agents(key, "claude")
        assert ready(p) == key
        assert state(client, key)["agent"] == "claude"


def test_lock_not_inherited_by_background_worker(repo, agents, tmp_path):
    # Keep a descendant alive with the inherited descriptor after the CLI exits.
    exe = tmp_path / "Local tools/codex"
    exe.write_text("""#!/bin/sh
sleep 15 </dev/null >/dev/null 2>&1 &
echo "$!"
read -r done
""")
    with serve(repo) as (client, _):
        key = client.post(CREATE, json={"name": "Background"}).json()["id"]
        owner = agents(key)
        worker = int(ready(owner))
        try:
            assert state(client, key)["state"] == "attached"
            owner.communicate("done\n", timeout=5)
            os.kill(worker, 0)
            assert state(client, key) == {"state": "detached"}
        finally:
            os.kill(worker, signal.SIGTERM)


def test_close_during_launch_cannot_recreate_session(repo, monkeypatch):
    from scientist.errors import InvalidArgumentError
    from scientist.session_owner import launch

    with serve(repo) as (client, _):
        key = client.post(CREATE, json={"name": "Race"}).json()["id"]
        store = SessionStore()
        snapshot = store.read(key)
        assert client.post(CREATE + "/close?session=" + key, json={}).is_success
        monkeypatch.chdir(repo)
        monkeypatch.delenv("SCIENTIST_OWNER_SESSION", raising=False)
        monkeypatch.setattr("scientist.session_owner.shutil.which", lambda *a, **kw: sys.executable)
        monkeypatch.setattr(os, "execve", lambda *a: pytest.fail("closed session launched"))
        with pytest.raises(InvalidArgumentError, match="closed"):
            launch(store, snapshot, "codex", [])
        assert not (store.root / key).exists()


def test_unreadable_lock_blocks_takeover_without_hiding_other_sessions(repo, agents):
    with serve(repo) as (client, _):
        a, b = [client.post(CREATE, json={"name": name}).json()["id"] for name in ("A", "B")]
        folder = SessionStore().root / a
        (folder / "agent.lock").symlink_to(folder / "context.json")
        assert state(client, a) == {"state": "unknown"}
        assert state(client, b) == {"state": "detached"}
        assert client.post(CREATE + "/close?session=" + a, json={}).status_code == 409
        assert agents(a).wait(timeout=10) == 1
        assert client.get(CONTEXT + a).is_success


def test_custom_config_follows_agent_across_directories(repo, tmp_path, agents, monkeypatch):
    from conftest import init_repo

    monkeypatch.setenv("HOME", str(tmp_path))
    other = init_repo(tmp_path / "other")
    pin = add_experiment(repo, "compression")
    run_git(repo, "switch", "main")
    add_experiment(other, "interpretability")
    default = tmp_path / ".config/scientist/repos.toml"
    default.parent.mkdir(parents=True)
    default.write_text(f'[repositories]\nlab = "{other}"\n')
    custom = tmp_path / "lab config.toml"
    custom.write_text(f'[repositories]\nlab = "{repo.name}"\n')
    monkeypatch.setenv("SCIENTIST_REPOS", str(default))
    with serve({"lab": repo}) as (client, _):
        key = client.post(
            CREATE + "?repo=lab", json={"name": "test", "experiment": "compression"}
        ).json()["id"]

    # The foreground stand-in calls the real CLI from outside the checkout.
    agent = tmp_path / "Local tools/codex"
    agent.write_text(
        f"#!{sys.executable}\n"
        + """
import json, os, subprocess, sys
from pathlib import Path
os.chdir(Path.home())
def run(*args):
    return subprocess.run([sys.executable, "-m", "scientist.cli", *args],
                          capture_output=True, text=True, timeout=15)
def read(*args):
    result = run(*args)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)
config = Path(os.environ['SCIENTIST_REPOS'])
assert config.is_absolute() and config.name == 'lab config.toml'
print(json.dumps([read("repos")["lab"], read("context")["research"]["selected"][0]["commit"],
                  read("selection")["experiments"][0]["commit"],
                  read("--repo","@lab","graph")["nodes"][0]["commit"]]))
for change in ("remap", "remove"):
    if change == "remap":
        config.write_bytes(Path(".config/scientist/repos.toml").read_bytes())
    else:
        config.unlink()
    for args in (("context",), ("--repo","@lab","graph")):
        failed = run(*args)
        assert failed.returncode == 1 and not failed.stdout, failed
"""
    )
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "scientist.cli",
            "--repos",
            os.path.relpath(custom, repo),
            "session",
            "attach",
            key,
            "--agent",
            "codex",
        ],
        cwd=repo,
        capture_output=True,
        text=True,
        timeout=45,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == [str(repo.resolve()), pin, pin, pin]
    assert os.environ["SCIENTIST_REPOS"] == str(default)
