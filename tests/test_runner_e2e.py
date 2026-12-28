"""Disposable CPU experiment using an independently installed, pinned rex."""

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
from conftest import advance_branch, run_git
from fastapi.testclient import TestClient

from scientist.api import create_app
from scientist.runner import REX_REVISIONS

WORKLOAD = Path(__file__).parents[1] / "examples" / "rex-cpu" / "estimate.py"
FINAL = {"completed", "failed", "interrupted"}


def wait_for_status(rex, run_id, states):
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        status = rex("status", run_id, "--json")
        if status["state"] in states:
            return status
        assert status["state"] not in FINAL, status
        time.sleep(0.15)
    pytest.fail(f"{run_id} did not reach {states}: {status}")


def test_pinned_cpu_workflow(repo, tmp_path, monkeypatch):
    executable = os.environ.get("SCIENTIST_TEST_REX")
    if not executable:
        pytest.skip("set SCIENTIST_TEST_REX to the pinned rex executable")
    host = os.environ.get("SCIENTIST_TEST_REX_HOST", "local")
    published = Path(os.environ.get("SCIENTIST_TEST_PUBLISHED", tmp_path))
    if host != "local" and "SCIENTIST_TEST_PUBLISHED" not in os.environ:
        pytest.fail("SSH tests require a disposable host with the published path mounted")
    mirror = published / "demo.git"
    worker_root = str(tmp_path / "worker") if host == "local" else "~/scientist-integration"
    monkeypatch.setenv("REX_STATE_DIR", str(tmp_path / "registry"))
    monkeypatch.setenv("SCIENTIST_REX", executable)
    # The outer pytest invocation can have relative PYTHONPATH entries.
    monkeypatch.setenv("PYTHONPATH", str(WORKLOAD.parents[2] / "src"))

    def call(*args, ok=True, env=None):
        result = subprocess.run(
            args, cwd=tmp_path, env=env, capture_output=True, text=True, check=False, timeout=45
        )
        if not ok:
            assert result.returncode != 0, result.stdout
            return result
        assert result.returncode == 0, (result.stderr, result.stdout)
        return json.loads(result.stdout)

    def rex(*args, **kwargs):
        return call(executable, *args, **kwargs)

    def scientist(*args, **kwargs):
        return call(sys.executable, "-m", "scientist.cli", "--repo", str(repo), *args, **kwargs)

    root = scientist(
        "create", "baseline", "--title", "Four square terms", "--base", "refs/heads/main"
    )
    advance_branch(repo, root["branch"], "estimate.py", WORKLOAD.read_text())
    base_config = f'''schema_version = 1
[project]
name = "scientist-demo"
repository = "{mirror.as_uri()}"
[remote]
root = "{worker_root}"
[run]
command = ["python3", "estimate.py", "4"]
'''
    root_pin = advance_branch(repo, root["branch"], "remote.toml", base_config)
    child = scientist("extend", "baseline", "eight-terms", "--title", "Eight square terms")
    assert child["manifest"]["parents"][0]["commit"] == root_pin
    branch = child["branch"]
    test_workload = """import json, os, signal, subprocess, sys, time
from pathlib import Path
if sys.argv[1] == "slow":
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(23))
subprocess.run([sys.executable, "estimate.py", "8"], check=True)
Path(os.environ["REX_PROVENANCE"]).write_text(json.dumps({"scientist": {"workload_note": "kept"}}))
if sys.argv[1] == "fail":
    sys.exit(17)
time.sleep(45)
"""
    advance_branch(repo, branch, "lifecycle.py", test_workload)
    child_config = (
        base_config
        + """
[profiles.cpu.run]
command = ["python3", "estimate.py", "8"]
[profiles.failure.run]
command = ["python3", "lifecycle.py", "fail"]
[profiles.interrupt.run]
command = ["python3", "lifecycle.py", "slow"]
"""
    )
    pinned = advance_branch(repo, branch, "remote.toml", child_config)
    run_git(repo, "clone", "--bare", str(repo), str(mirror))
    run_git(repo, "remote", "add", "origin", mirror.as_uri())
    published_refs = run_git(mirror, "show-ref")
    graph = scientist("graph")
    assert {node["branch"] for node in graph["nodes"]} == {branch, root["branch"]}
    assert graph["edges"][0]["source_commit"] == root_pin

    def start(run_id, profile="cpu", *options, revision=pinned, ok=True):
        return scientist(
            "run",
            "eight-terms",
            "--host",
            host,
            "--profile",
            profile,
            "--run-id",
            run_id,
            "--revision",
            revision,
            *options,
            ok=ok,
        )

    def pull(run_id, **kwargs):
        return rex("pull", run_id, "--json", "--destination", str(tmp_path / "snapshots"), **kwargs)

    assert rex("preflight", "--host", host, "--json")["passed"]
    refs_before = run_git(repo, "show-ref")
    plan = start("demo", "cpu", "--dry-run")
    request = plan["rex"]["request"]
    assert request["commit"] == pinned
    version = request["runner"]["version"]
    assert request["runner"]["source_revision"] == REX_REVISIONS[version]
    if version == "0.2.0":
        query = ["run", "eight-terms", "--revision", pinned, "--profile", "cpu", "--host", host]
        requirements = scientist(*query, "--requirements")["rex"]
        match = scientist(*query, "--match")["rex"]
        assert match["hardware"]["passed"]
        assert match["resources"] == requirements["resources"]
        assert match["resources"] == {
            key: value for key, value in request["config"]["resources"].items() if key != "checks"
        }
    assert request["config"]["run"]["command"][-1] == "8"
    assert not (tmp_path / "registry").exists()
    assert run_git(repo, "show-ref") == refs_before
    (repo / "remote.toml").write_text("uncommitted controller changes")
    start("slow", "interrupt")
    wait_for_status(rex, "slow", {"running"})
    (repo / "remote.toml").write_text(child_config.replace('"8"]', '"12"]', 1))
    run_git(repo, "add", "remote.toml")
    run_git(repo, "commit", "-m", "Advance the experiment configuration")
    advanced = run_git(repo, "rev-parse", "HEAD").strip()
    assert advanced != pinned
    before_unpublished = run_git(repo, "show-ref")
    unpublished = start("unpublished", revision=advanced, ok=False)
    assert advanced in unpublished.stderr and "fetchable" in unpublished.stderr
    assert run_git(repo, "show-ref") == before_unpublished

    partial = pull("slow")
    assert partial["snapshot"]["state"] == "running" and not partial["snapshot"]["final"]
    deadline = time.monotonic() + 10
    while "artifacts/result.json" not in partial["snapshot"]["files"]:
        assert time.monotonic() < deadline, partial
        time.sleep(0.1)
        partial = pull("slow")
    assert (
        json.loads((Path(partial["directory"]) / "artifacts/result.json").read_text())["terms"] == 8
    )
    rex("stop", "slow", "--json")
    interrupted = wait_for_status(rex, "slow", {"interrupted"})
    assert interrupted["exit_status"] == 23
    assert pull("slow")["snapshot"]["final"]

    stale = start("demo", "cpu", "--expect-plan", plan["plan_sha256"], revision=advanced, ok=False)
    assert "execution plan changed" in stale.stderr
    assert not (tmp_path / "registry" / "demo.json").exists()
    launch = start("demo", "cpu", "--expect-plan", plan["plan_sha256"])
    assert launch["plan_sha256"] == plan["plan_sha256"]
    start("failure", "failure")
    assert wait_for_status(rex, "demo", {"completed"})["exit_status"] == 0
    assert wait_for_status(rex, "failure", {"failed"})["exit_status"] == 17
    failed_snapshot = pull("failure")["snapshot"]
    assert failed_snapshot["final"] and failed_snapshot["state"] == "failed"
    assert "already exists" in start("demo", ok=False).stderr
    inspected = rex("inspect", "demo", "--json")["manifest"]
    assert inspected["resolved_commit"] == pinned
    assert inspected["provenance"]["scientist"]["source_commit"] == pinned
    assert inspected["runner"]["source_revision"] == REX_REVISIONS[version]
    failed = rex("inspect", "failure", "--json")["manifest"]
    assert failed["provenance"]["scientist"] == {"workload_note": "kept"}
    assert failed["configuration"]["provenance"]["scientist"]["source_commit"] == pinned
    verify = scientist("runs", "eight-terms", "--revision", pinned)
    assert {run["state"] for run in verify["runs"]} == {"completed", "failed", "interrupted"}
    assert len(verify["runs"]) == 3

    if host == "local":
        # Corrupt the transfer after rsync returns to exercise rex's actual checksum guard.
        real_rsync = shutil.which("rsync")
        assert real_rsync is not None
        wrapper = tmp_path / "bin" / "rsync"
        wrapper.parent.mkdir()
        wrapper.write_text(f"""#!{sys.executable}
import pathlib, subprocess, sys
subprocess.run([{real_rsync!r}, *sys.argv[1:]], check=True)
with (pathlib.Path(sys.argv[-1]) / "artifacts/result.json").open("a") as stream:
    stream.write("tampered")
""")
        wrapper.chmod(0o700)
        env = {**os.environ, "PATH": f"{wrapper.parent}{os.pathsep}{os.environ['PATH']}"}
        rejected = pull("demo", env=env, ok=False)
        assert "checksum or length mismatch" in rejected.stderr
        assert not list((tmp_path / "snapshots" / "demo").iterdir())

    pulled = pull("demo")
    assert pulled["snapshot"]["final"] and pulled["snapshot"]["state"] == "completed"
    result_json = (Path(pulled["directory"]) / "artifacts/result.json").read_text()
    result = json.loads(result_json)
    n = result["terms"]
    assert n == 8 and result["sum_of_squares"] == n * (n + 1) * (2 * n + 1) // 6 == 204
    assert run_git(repo, "show-ref") == before_unpublished
    assert run_git(mirror, "show-ref") == published_refs
    assert run_git(repo, "status", "--short") == ""
    advance_branch(repo, branch, "result.json", result_json)
    analysis = (
        f"# Analysis\n\nThe pinned run at `{pinned}` produced 204 for eight terms. "
        "The closed-form sum agrees. This validates a deterministic smoke case.\n"
    )
    advance_branch(repo, branch, "analysis.md", analysis)
    client = TestClient(create_app(repo))
    assert client.get("/api/graph").json()["edges"][0]["source_commit"] == root_pin
    path = "/api/experiments/eight-terms/file"
    assert client.get(path, params={"path": "analysis.md"}).json()["content"] == analysis
    assert client.get(path, params={"path": "analysis.md", "commit": pinned}).status_code == 404
