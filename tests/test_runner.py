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

    def fake_run(command, *, capture_output, check, timeout):
        import tomllib

        if command[1:] == ["--version"]:
            return subprocess.CompletedProcess(command, 0, b"rex 0.1.0\n", b"")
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
        host = options[options.index("--host") + 1]
        run_id = options[options.index("--run-id") + 1]
        result = (
            {
                "dry_run": True,
                "action": "start",
                "target": {"host": host, "run_id": run_id},
                "request": {
                    "config": document,
                    "ref": pin,
                    "commit": pin,
                    "host": host,
                    "runner": {"version": "0.1.0", "source_revision": None},
                },
            }
            if "--dry-run" in options
            else {"run_id": run_id, "state": "launching"}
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
    assert execute(repo, *args, "--expect-plan", dry["plan_sha256"]) == 0
    launched = json.loads(capsys.readouterr().out)
    assert launched["rex"]["state"] == "launching"
    assert launched["plan_sha256"] == dry["plan_sha256"]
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
    monkeypatch.setattr(runner, "_executable", lambda _: "/test/rex")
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
    identity = runner._repository_identity
    assert identity(SSH) == identity("https://GITHUB.COM:443/example/research.git/")
    assert identity("ssh://git@github.com:22/Example/Research") == identity(ORIGIN)
    assert identity("ssh://git@github.com:2022/example/research") != identity(ORIGIN)
    assert identity("ssh://github.com/example/research") != identity(ORIGIN)
    assert identity("ssh://alice@github.com/example/research") != identity(ORIGIN)
    assert identity("file:///opt/repo%20name.git") == identity("/opt/repo name.git")
    assert identity("file:///opt/repo%2520name.git") != identity("/opt/repo name.git")


def test_repository_identity_keeps_generic_endpoints_distinct():
    identity = runner._repository_identity
    absolute = identity("ssh://git@git.example.org/team/repo.git")
    assert absolute == identity("git@GIT.EXAMPLE.ORG:/team/repo.git")
    for different in (
        "git@git.example.org:team/repo.git",
        "https://git.example.org/team/repo.git",
        "ssh://git@git.example.org/team/repo",
        "ssh://git@git.example.org/Team/repo.git",
        "ssh://git@git.example.org:22/team/repo.git",
    ):
        assert absolute != identity(different)


@pytest.mark.parametrize(
    "url",
    [
        "https://token@github.com/example/research",
        "file:///var/link/%2e%2e/repo.git",
        "file:///var/repo%00.git",
        "ssh://git@git.example.org/team/repo\n.git",
    ],
)
def test_repository_identity_rejects_unsafe_spellings(url):
    with pytest.raises(runner.InvalidArgumentError, match="credential-free"):
        runner._repository_identity(url)


@pytest.mark.parametrize(
    "arglist",
    [
        ("run", "child", "--host", "local", "--run-id", "example"),
        ("runs", "child"),
    ],
)
def test_incompatible_runner_rejected_before_action(research, monkeypatch, capsys, arglist):
    repo, _, _ = research
    calls = []

    def invoke(_binary, *args, timeout):
        calls.append(args)
        return b"rex 0.3.0\n"

    monkeypatch.setattr(runner.shutil, "which", lambda _: "/test/rex")
    monkeypatch.setattr(runner, "_invoke", invoke)
    assert execute(repo, *arglist) == 1
    assert "runner_incompatible" in capsys.readouterr().err
    assert calls == [("--version",)]


def test_run_rejects_wrong_runner_source_revision(research, rex_plan, monkeypatch, capsys):
    repo, _, _ = research
    advance_branch(repo, "experiments/child", "remote.toml", config_text())
    actual_rex = runner._rex

    def rex(executable, *args):
        result = actual_rex(executable, *args)
        result["request"]["runner"]["source_revision"] = "0" * 40
        return result

    monkeypatch.setattr(runner, "_rex", rex)
    assert execute(repo, "run", "child", "--host", "local", "--run-id", "example") == 1
    assert "runner_incompatible" in capsys.readouterr().err
    assert len(rex_plan) == 1 and "--dry-run" in rex_plan[0][0]


def test_separate_launch_rejects_changed_plan(research, rex_plan, tmp_path, capsys):
    repo, _, pin = research
    external = tmp_path / "external config.toml"
    external.write_text(config_text(ref="refs/heads/experiments/child"))
    command = ("run", "child", "--host", "local", "--run-id", "example", "--config", str(external))
    assert execute(repo, *command, "--dry-run") == 0
    digest = json.loads(capsys.readouterr().out)["plan_sha256"]
    advance_branch(repo, "experiments/child", "new.txt", "new tip")
    guard = ("--expect-plan", digest)
    assert execute(repo, *command, *guard) == 1
    assert "execution plan changed" in capsys.readouterr().err
    assert execute(repo, *command, *guard, "--revision", pin, "--profile", "cpu") == 1
    assert "execution plan changed" in capsys.readouterr().err
    external.write_text(config_text(ref="refs/heads/experiments/child", command="changed.py"))
    assert execute(repo, *command, *guard, "--revision", pin) == 1
    assert "execution plan changed" in capsys.readouterr().err
    assert len(rex_plan) == 4 and all("--dry-run" in argv for argv, _ in rex_plan)
    external.write_text(config_text(ref="refs/heads/experiments/child"))
    assert execute(repo, *command, *guard, "--revision", pin) == 0
    assert json.loads(capsys.readouterr().out)[REVISION] == pin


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


@pytest.fixture
def resource_rex(monkeypatch):
    """Record the exact config bytes and emulate the two read-only CLI operations."""
    import tomllib

    calls = []
    original = subprocess.run

    def fake(command, *rest, **kwargs):
        if command[0] != "/test/rex":
            return original(command, *rest, **kwargs)
        action = command[1]
        if action == "--version":
            return subprocess.CompletedProcess(command, 0, b"rex 0.2.0\n", b"")
        assert action in {"requirements", "match"}
        assert "--run-id" not in command
        source = Path(command[command.index("--config") + 1]).read_bytes()
        config = tomllib.loads(source.decode())
        calls.append((action, command, source))
        host = command[command.index("--host") + 1] if "--host" in command else None
        result = {
            "action": action,
            "project": config["project"],
            "host": host,
            "profile": command[command.index("--profile") + 1] if "--profile" in command else None,
            "resources": config["resources"],
            "runner": {"version": "0.2.0", "source_revision": runner.REX_REVISIONS["0.2.0"]},
        }
        code = 0
        if action == "match":
            code = 2 if host == "small" else 0
            result["hardware"] = {"passed": not code, "errors": ["low VRAM"] if code else []}
        return subprocess.CompletedProcess(command, code, json.dumps(result).encode(), b"")

    monkeypatch.setattr(runner.shutil, "which", lambda _: "/test/rex")
    monkeypatch.setattr(runner.subprocess, "run", fake)
    return calls


def test_requirements_use_pinned_config(research, resource_rex, capsys):
    repo, _, _ = research
    text = config_text() + '[resources]\ngpu_models=["H100"]\nmin_cpu_cores=8\n'
    pin = advance_branch(repo, "experiments/child", "remote.toml", text)
    advance_branch(repo, "experiments/child", "remote.toml", text.replace("H100", "A100"))
    (repo / "remote.toml").write_text("dirty")
    assert execute(repo, "run", "child", "--revision", pin, "--requirements") == 0
    result = json.loads(capsys.readouterr().out)
    assert result["config_source"] == f"{pin}:remote.toml"
    assert result["source_commit"] == pin
    assert result["rex"]["resources"]["gpu_models"] == ["H100"]
    assert len(resource_rex) == 1
    assert "--host" not in resource_rex[0][1]


@pytest.mark.parametrize(("host", "code"), [("small", 2), ("large", 0)])
def test_match_snapshot_and_machine_result(research, resource_rex, capsys, tmp_path, host, code):
    repo, _, _ = research
    external = tmp_path / "external.toml"
    external.write_text(config_text() + "[resources]\nmin_ram_gib=64\n")
    assert (
        execute(
            repo,
            "run",
            "child",
            "--match",
            "--host",
            host,
            "--config",
            str(external),
            "--profile",
            "cpu",
        )
        == code
    )
    result = json.loads(capsys.readouterr().out)
    assert result["rex"]["hardware"]["passed"] == (code == 0)
    assert result["profile"] == result["rex"]["profile"] == "cpu"
    assert [item[0] for item in resource_rex] == ["requirements", "match"]
    assert resource_rex[0][2] == resource_rex[1][2] == external.read_bytes()


def test_wrong_project_rejected_before_match(research, resource_rex, capsys):
    repo, _, _ = research
    text = config_text(url="https://example.org/other.git") + "[resources]\ngpu_count=1\n"
    advance_branch(repo, "experiments/child", "remote.toml", text)
    assert execute(repo, "run", "child", "--host", "gpu-server", "--match") == 1
    assert "repository differs" in capsys.readouterr().err
    assert [item[0] for item in resource_rex] == ["requirements"]


def test_resource_queries_reject_legacy_and_launch_flags(research, rex_plan, capsys):
    repo, _, _ = research
    assert execute(repo, "run", "child", "--requirements") == 1
    assert "v0.2.0" in capsys.readouterr().err
    for args in (
        ("--match",),
        ("--requirements", "--run-id", "run"),
        ("--match", "--host", "local", "--expect-plan", "a" * 64),
        ("--host", "local"),
        ("--run-id", "run"),
    ):
        assert execute(repo, "run", "child", *args) == 1
        assert "invalid_argument" in capsys.readouterr().err
    assert not rex_plan
