"""Exercise the Scientist adapter against Git and the documented rex JSON shapes."""

import json
import subprocess
from pathlib import Path

import pytest
from conftest import add_experiment, advance_branch, parent_ref, run_git

from scientist import runner
from scientist.cli import main

ORIGIN = "https://github.com/example/research.git"
SSH = "git@github.com:Example/Research.git"
REVISION = "source_commit"


@pytest.fixture
def research(repo):
    run_git(repo, "remote", "add", "origin", ORIGIN)
    parent = add_experiment(repo, "baseline")
    child = add_experiment(repo, "child", parents=[parent_ref(repo, "baseline")])
    return repo, parent, child


def execute(repo, *args):
    return main(["--repo", str(repo), *args])


def config_text(url=SSH, ref=None, command="old.py"):
    pin = f'ref = "{ref}"\n' if ref else ""
    return (
        f'schema_version = 1\n[project]\nname = "fixture"\nrepository = "{url}"\n'
        f'{pin}[run]\ncommand = ["python3", "{command}"]\n'
        "[profiles.cpu.resources]\ngpu_count = 0\n[provenance]\nseed = 42\n"
    )


@pytest.fixture
def rex_plan(monkeypatch):
    """Mock the CLI boundary while inspecting the actual argument vector and TOML bytes."""
    calls = []

    def fake_run(command, *, capture_output, check):
        import tomllib

        options = command[2:]
        config_path = Path(options[options.index("--config") + 1])
        document = tomllib.loads(config_path.read_text())
        provenance = document["provenance"]
        provenance["scientist"] = {
            key.removeprefix("provenance.scientist."): json.loads(value)
            for key, value in (
                arg.split("=", 1) for arg in options if arg.startswith("provenance.scientist.")
            )
        }
        pin = options[options.index("--ref") + 1]
        calls.append((command, document))
        result = (
            {"request": {"config": document, "ref": pin, "commit": pin}, "dry_run": True}
            if "--dry-run" in options
            else {"run_id": options[options.index("--run-id") + 1], "state": "launching"}
        )
        return subprocess.CompletedProcess(command, 0, json.dumps(result).encode(), b"")

    monkeypatch.setattr(runner.shutil, "which", lambda _: "/test/rex")
    # Git uses subprocess too. Intercept only the rex executable.
    real_run = runner.subprocess.run

    def run(command, *args, **kwargs):
        if command[0] == "/test/rex":
            return fake_run(command, **kwargs)
        return real_run(command, *args, **kwargs)

    monkeypatch.setattr(runner.subprocess, "run", run)
    return calls


def test_runner_is_optional(research, capsys, monkeypatch):
    repo, _, _ = research
    monkeypatch.setattr(runner.shutil, "which", lambda _: None)
    assert execute(repo, "graph") == 0
    assert len(json.loads(capsys.readouterr().out)["nodes"]) == 2
    assert execute(repo, "run", "child", "--host", "local", "--run-id", "example") == 1
    out = capsys.readouterr()
    assert out.out == ""
    assert "runner_unavailable" in out.err
    assert "install rex v0.1.0" in out.err


def test_historical_config_and_run_plan(research, rex_plan, capsys):
    repo, _, _ = research
    pinned = advance_branch(repo, "experiments/child", "remote.toml", config_text())
    head = advance_branch(repo, "experiments/child", "remote.toml", config_text(command="new.py"))
    (repo / "remote.toml").write_text("uncommitted changes")
    args = (
        "run",
        "child",
        "--revision",
        pinned,
        "--host",
        "local",
        "--profile",
        "cpu",
        "--run-id",
        "pinned-run",
    )
    assert execute(repo, *args, "--dry-run") == 0
    dry = json.loads(capsys.readouterr().out)
    assert dry[REVISION] == pinned
    assert dry["branch"] == "experiments/child"
    assert dry["config_source"] == f"{pinned}:remote.toml"
    assert dry["profile"] == "cpu"
    assert len(rex_plan) == 1
    checked = rex_plan[0][1]
    assert checked["run"]["command"] == ["python3", "old.py"]
    assert checked["provenance"]["seed"] == 42
    assert checked["provenance"]["scientist"] == {
        "experiment_id": "child",
        "branch": "experiments/child",
        REVISION: pinned,
        "repository": "github.com/example/research",
    }
    assert "--source" not in rex_plan[0][0]
    assert execute(repo, *args) == 0
    assert json.loads(capsys.readouterr().out)["rex"]["state"] == "launching"
    plan, start = rex_plan[1:]
    assert plan[0][:-1] == start[0]
    assert plan[1] == start[1]
    assert not Path(start[0][start[0].index("--config") + 1]).exists()
    assert run_git(repo, "rev-parse", "HEAD").strip() == head
    assert (repo / "remote.toml").read_text() == "uncommitted changes"
    assert execute(repo, "graph") == 0
    assert len(json.loads(capsys.readouterr().out)["nodes"]) == 2


@pytest.mark.parametrize("case", ["repository", "revision", "foreign_commit", "no_config"])
def test_run_rejects_mismatches(research, rex_plan, tmp_path, capsys, case):
    repo, parent, child = research
    external = tmp_path / "external.toml"
    cfg = config_text(
        url="git@github.com:example/other.git" if case == "repository" else SSH,
        ref=parent if case == "revision" else child,
    )
    external.write_text(cfg)
    args = ["run", "child", "--host", "local", "--run-id", "example"]
    if case != "no_config":
        args.extend(["--config", str(external)])
    if case == "foreign_commit":
        args.extend(["--revision", parent])
    assert execute(repo, *args) == 1
    err = capsys.readouterr().err
    expected = {
        "repository": "repository differs",
        "revision": "project.ref differs",
        "foreign_commit": "outside the history",
        "no_config": "supply --config",
    }
    assert expected[case] in err
    assert all("--dry-run" in argv for argv, _ in rex_plan)


def test_external_config_with_historical_commit(research, rex_plan, tmp_path, capsys):
    repo, _, child = research
    advance_branch(repo, "experiments/child", "new.txt", "advanced")
    external = tmp_path / "external config.toml"
    external.write_text(config_text(ref=child))
    assert (
        execute(
            repo,
            "run",
            "child",
            "--revision",
            child,
            "--host",
            "local",
            "--config",
            str(external),
            "--run-id",
            "external",
            "--dry-run",
        )
        == 0
    )
    output = json.loads(capsys.readouterr().out)
    assert output["config_source"] == str(external)
    assert rex_plan[0][1]["project"]["ref"] == child


def test_runs_match_repository_experiment_and_revision(research, monkeypatch, capsys):
    repo, parent, child = research
    new = advance_branch(repo, "experiments/child", "new.txt", "advanced")
    inspected = []
    identity = "github.com/example/research"
    registry = [
        dict(run_id=key, repository=ORIGIN, host="test")
        for key in (
            "old",
            "old-failed",
            "new",
            "wrong-experiment",
            "wrong-commit",
            "wrong-provenance",
            "wrong-repo",
            "unreachable",
            "missing-record",
        )
    ]
    registry.append(dict(run_id="other", repository="https://github.com/example/no.git"))

    def rex(executable, action, *args):
        if action == "list":
            assert args == ("--json",)
            return registry
        run_id = args[-1]
        inspected.append(run_id)
        if run_id == "unreachable":
            raise runner.RunnerError("SSH host is unreachable")
        if run_id == "missing-record":
            raise runner.RunnerError("Unknown run ID on the worker")
        commit = {"new": new, "wrong-commit": parent}.get(run_id, child)
        link = {
            "experiment_id": "child",
            "branch": "experiments/child",
            REVISION: commit,
            "repository": identity,
        }
        if run_id == "wrong-experiment":
            link["experiment_id"] = "baseline"
        if run_id == "wrong-provenance":
            link[REVISION] = new
        failed = run_id == "old-failed"
        return {
            "manifest": {
                "run_id": run_id,
                "resolved_commit": commit,
                "host": "test",
                "repository": "https://example.org/other" if run_id == "wrong-repo" else SSH,
                "configuration": {"provenance": {"scientist": link}},
                "provenance": {"scientist": {"workload_note": "independent metadata"}},
                "exit_status": 17 if failed else 0,
            },
            "status": {"state": "failed" if failed else "completed"},
        }

    monkeypatch.setattr(runner, "_rex", rex)
    monkeypatch.setattr(runner.shutil, "which", lambda _: "/test/rex")
    assert execute(repo, "runs", "child") == 0
    result = json.loads(capsys.readouterr().out)
    assert [run["run_id"] for run in result["runs"]] == ["old", "old-failed", "new"]
    assert result["runs"][1]["exit_status"] == 17
    assert [(item["run_id"], item["state"]) for item in result["unverified"]] == [
        ("unreachable", "unknown"),
        ("missing-record", "unknown"),
    ]
    assert "other" not in inspected
    assert execute(repo, "runs", "child", "--revision", child) == 0
    result = json.loads(capsys.readouterr().out)
    assert [run["run_id"] for run in result["runs"]] == ["old", "old-failed"]


def test_repository_identity():
    assert runner._repository_identity(SSH) == runner._repository_identity(ORIGIN)
    assert runner._repository_identity("ssh://git@github.com:22/Example/Research") == (
        runner._repository_identity(ORIGIN)
    )
    assert runner._repository_identity("ssh://git@github.com:2022/example/research") != (
        runner._repository_identity(ORIGIN)
    )
    with pytest.raises(runner.InvalidArgumentError, match="credential-free"):
        runner._repository_identity("https://token@github.com/example/research")


def test_local_replacement_ref_does_not_substitute_committed_config(research, rex_plan, capsys):
    repo, _, _ = research
    pin = advance_branch(repo, "experiments/child", "remote.toml", config_text())
    later = advance_branch(
        repo, "experiments/child", "remote.toml", config_text(command="replacement.py")
    )
    run_git(repo, "replace", pin, later)
    assert (
        execute(
            repo,
            "run",
            "child",
            "--revision",
            pin,
            "--host",
            "local",
            "--run-id",
            "example",
            "--dry-run",
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)[REVISION] == pin
    assert rex_plan[0][1]["run"]["command"][-1] == "old.py"
