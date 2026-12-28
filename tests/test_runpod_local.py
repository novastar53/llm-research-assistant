"""Optional smoke test against an independently installed rex 0.2.0."""

import json
import os
import time

import pytest
from conftest import add_experiment, advance_branch, run_git

from scientist.cli import main
from scientist.progress import read


def test_local_worker_lifecycle(repo, tmp_path, monkeypatch, capsys):
    binary = os.getenv("SCIENTIST_TEST_RUNPOD_REX")
    if not binary:
        pytest.skip("set SCIENTIST_TEST_RUNPOD_REX to rex 0.2.0")
    monkeypatch.setenv("SCIENTIST_REX", binary)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("REX_STATE_DIR", str(tmp_path / "registry"))
    monkeypatch.setenv("RUNPOD_API_KEY", "must-not-reach-the-job")
    monkeypatch.chdir(tmp_path)
    mirror = tmp_path / "published.git"
    add_experiment(repo, "cpu")
    script = """import os
from pathlib import Path
assert 'RUNPOD_API_KEY' not in os.environ
Path(os.environ['REX_ARTIFACTS'],'metrics.jsonl').write_text('{"step":1,"loss":0.5}' + chr(10))
Path(os.environ['REX_ARTIFACTS'],'value.txt').write_text(str(sum(range(10))))
"""
    advance_branch(repo, "experiments/cpu", "compute.py", script)
    pin = advance_branch(
        repo,
        "experiments/cpu",
        "remote.toml",
        f"""
schema_version = 1
[project]
name = "cpu"
repository = "{mirror.as_uri()}"
[remote]
root = "{tmp_path}/worker"
[run]
command = ["python3","compute.py"]
[profiles.small.run]
command = ["python3","compute.py","small"]
[profiles.large.run]
command = ["python3","compute.py","large"]
""",
    )
    run_git(repo, "clone", "--bare", str(repo), str(mirror))
    run_git(repo, "remote", "add", "origin", mirror.as_uri())

    def call(*args, command="runpod"):
        code = main(["--repo", str(repo), command, *args])
        output = capsys.readouterr()
        assert code == 0, output.err
        return json.loads(output.out)

    plan = call("plan", "cpu", "--worker", "local", "--run-id", "demo")
    assert plan["offers"] == []
    advance_branch(repo, "experiments/cpu", "compute.py", "raise SystemExit(1)")
    assert call("start", "demo", "--approve", plan["plan_sha256"])["source_commit"] == pin
    for _ in range(25):
        status = call("status", "demo")["run"]
        if status["state"] == "completed":
            break
        assert status["state"] not in {"failed", "interrupted"}
        time.sleep(0.25)
    result = call("collect", "demo", "--destination", str(tmp_path / "downloads"))
    assert result["snapshot"]["final"]
    assert result["run"]["exit_status"] == 0
    assert (
        tmp_path / "downloads/demo" / result["snapshot"]["snapshot"] / "artifacts/value.txt"
    ).read_text() == "45"
    assert read(repo, "demo")["samples"] == [{"step": 1, "loss": 0.5}]
    review = call(
        "plan",
        "cpu",
        "--revision",
        pin,
        "--sweep-id",
        "batch",
        "--worker",
        "local",
        "--profile",
        "small",
        "--profile",
        "large",
        "--budget-usd",
        "0",
        command="sweep",
    )
    result = call(
        "start",
        "batch",
        "--approve",
        review["plan_sha256"],
        "--wait-seconds",
        "15",
        command="sweep",
    )
    assert result["queued"] == 0 and result["occupied"] == 1
    assert [row["run_id"] for row in result["trials"]] == ["batch-01", "batch-02"]
    for _ in range(20):
        status = call("status", "batch", command="sweep")
        if not status["occupied"]:
            break
        time.sleep(0.25)
    assert [row["run"]["state"] for row in status["trials"]] == ["completed"] * 2
