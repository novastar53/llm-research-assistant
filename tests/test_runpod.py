"""Simulated paid path. No Runpod account, job, or network access required."""

import base64
import hashlib
import io
import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError

import pytest
from conftest import add_experiment, advance_branch, run_git

from scientist import runner, runpod, runpod_ssh
from scientist.cli import main
from scientist.runpod_api import Client, RunpodError

URL = "https://github.com/example/study.git"
PUB = (
    "ssh-ed25519 "
    + base64.b64encode(b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00 " + b"k" * 32).decode()
)
TOKEN = "private-controller-only"
REX = {"version": "0.2.0", "source_revision": runner.REX_REVISIONS["0.2.0"]}


class Provider:
    def __init__(self):
        self.calls = []
        self.owner = "account1"
        self.price = 0.4
        self.pod = None
        self.cost = 0.8
        self.timeout = False
        self.count = 0

    def request(self, path, *, method="GET", body=None, key=None, missing_ok=False):
        self.calls.append((method, path, key))
        if path == "/account":
            return {"id": self.owner}
        if path.startswith("/catalog/gpus?"):
            assert (
                "count=2" in path and "minVcpuCountPerGpu=4" in path and "minRamPerGpu=18" in path
            )

            def gpu(name, price, memory=24, availability="HIGH"):
                return {
                    "id": name,
                    "manufacturer": "NVIDIA",
                    "memory": memory,
                    "secure": True,
                    "maxCount": {"secure": 2},
                    "price": {"secure": price},
                    "dataCenters": [{"id": "US-KS-2", "availability": availability}],
                }

            return {
                "gpus": [
                    gpu("A", 0.5),
                    gpu("B", self.price),
                    gpu("C", 0.1),
                    gpu("A", 0.2, 8),
                    gpu("B", 0.2, availability="NONE"),
                ]
            }
        if path == "/catalog/datacenters/US-KS-2":
            return {
                "id": "US-KS-2",
                "podDiskPrice": {
                    "containerDiskPerGbMonth": 0.1,
                    "volumeDiskRunningPerGbMonth": 0.1,
                    "volumeDiskStoppedPerGbMonth": 0.2,
                },
            }
        if path == "/pods":
            assert method == "POST" and body["gpu"]["id"] == "B" and key
            assert body["env"] == {"PUBLIC_KEY": PUB} and body["ports"] == ["22/tcp"]
            if not self.pod:
                self.count += 1
                self.pod = dict(
                    body,
                    id="pod1",
                    createdAt="now",
                    status="RUNNING",
                    dataCenterId="US-KS-2",
                    ssh={"direct": {"port": 2222, "host": "8.8.8.8", "username": "root"}},
                    cost=self.cost,
                )
            if self.timeout:
                self.timeout = False
                raise RunpodError("lost response")
        elif path == "/pods/pod1":
            if method == "DELETE":
                self.pod = None
                return None
            assert self.pod or missing_ok
        else:
            pytest.fail(f"Unexpected request {path}")
        return self.pod


class Rex:
    def __init__(self):
        self.existing = False
        self.matches = True
        self.launched = 0
        self.state = "completed"
        self.config = None
        self.dispatched = False
        self.artifacts = {}
        self.result = None
        self.skipped = []

    def __call__(self, binary, cmd, *args):
        assert "RUNPOD_API_KEY" not in os.environ

        def option(name):
            return args[args.index(name) + 1]

        if cmd == "list":
            return []
        if cmd == "doctor":
            return {}
        if cmd in ("requirements", "match", "start"):
            assert Path(option("--config")).read_text() == "pinned"
            host = option("--host")
            project = {"name": "study", "repository": URL}
            if cmd != "start":
                passed = self.existing if host == "spare" else self.matches
                return dict(
                    action=cmd,
                    host=host,
                    project=project,
                    runner=REX,
                    profile="train",
                    hardware={"passed": passed},
                    required_gpu_count=2,
                    resources=dict(
                        gpu_models=["A", "B"],
                        min_ram_gib=32,
                        min_disk_gib=50,
                        min_vram_gib=16,
                        min_cpu_cores=8,
                    ),
                )
            commit = option("--ref")
            provenance = {
                key.split(".")[-1]: json.loads(value)
                for key, value in (
                    args[i + 1].split("=", 1) for i, arg in enumerate(args) if arg == "--set"
                )
            }
            self.config = {"project": project, "provenance": {"scientist": provenance}}
            self.target = dict(host=host, root="/workspace/rex", run_id="demo")
            if "--dry-run" in args:
                return {
                    "target": self.target,
                    "action": "start",
                    "dry_run": True,
                    "request": dict(
                        host=host, commit=commit, ref=commit, runner=REX, config=self.config
                    ),
                }
            self.launched += 1
            if self.dispatched:
                raise runner.RunnerError("connection lost")
            return {}
        if "--dry-run" in args:
            return {"target": self.target}
        inspect = {
            "manifest": dict(
                host=self.target["host"],
                run_id="demo",
                repository=URL,
                configuration=self.config,
                artifact_files=self.artifacts,
                skipped_artifacts=self.skipped,
                resolved_commit=self.config["provenance"]["scientist"]["source_commit"],
            ),
            "status": {"state": self.state},
        }
        if cmd == "inspect":
            return inspect
        assert cmd == "pull"
        directory = Path(option("--destination")) / "demo" / self.state
        directory.mkdir(parents=True)
        index = {
            "snapshot": self.state,
            "run_id": "demo",
            "state": self.state,
            "final": self.state in runpod.TERMINAL,
            "files": {},
            "skipped": [],
        }
        if self.result is not None:
            (directory / "artifacts").mkdir()
            (directory / "artifacts/result.json").write_bytes(self.result)
            index["files"]["artifacts/result.json"] = {
                "bytes": len(self.result),
                "sha256": hashlib.sha256(self.result).hexdigest(),
            }
        for name, data in inspect.items():
            contents = json.dumps(data).encode()
            filename = name + ".json"
            (directory / filename).write_bytes(contents)
            index["files"][filename] = dict(
                bytes=len(contents), sha256=hashlib.sha256(contents).hexdigest()
            )
        (directory / "SHA256SUMS.json").write_text(json.dumps(index))
        return {"directory": str(directory), "snapshot": index}


@pytest.fixture
def lab(repo, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("RUNPOD_API_KEY", TOKEN)
    add_experiment(repo, "study")
    pin = advance_branch(repo, "experiments/study", "remote.toml", "pinned")
    run_git(repo, "remote", "add", "origin", URL)
    policy = tmp_path / "policy.toml"
    identity = tmp_path / "identity"
    identity.touch()
    identity.with_suffix(".pub").write_text(PUB)
    policy.write_text(f'''image="trusted/worker:v1"
data_center="US-KS-2"
identity="{identity}"
disk_gb=20
volume_gb=70
minutes=60
max_hourly_usd=1.1
''')
    api = Provider()
    rex = Rex()
    monkeypatch.setattr(runpod, "Client", lambda token: api)
    monkeypatch.setattr(runner, "_executable", lambda *a, **kw: "/bin/rex")
    monkeypatch.setattr(runner, "_rex", rex)
    monkeypatch.setattr(runpod, "_check_published", lambda *a: None)
    monkeypatch.setattr(runpod_ssh, "check_remote", lambda *a: None)
    monkeypatch.setattr(runpod_ssh, "check_include", lambda *a: None)
    monkeypatch.setattr(runpod_ssh, "connect", lambda *a: True)

    def call(*args, error=None):
        code = main(["--repo", str(repo), "runpod", *args])
        output = capsys.readouterr()
        assert TOKEN not in output.out + output.err and os.environ["RUNPOD_API_KEY"] == TOKEN
        if error:
            assert code == 1 and error in output.err, output
            return None
        assert code == 0, output
        return json.loads(output.out)

    def plan(**kw):
        return call(
            "plan",
            "study",
            "--profile",
            "train",
            "--run-id",
            "demo",
            "--worker",
            "spare",
            "--policy",
            str(policy),
            **kw,
        )

    def start(d, **kw):
        return call("start", "demo", "--approve", d["plan_sha256"], **kw)

    return SimpleNamespace(
        api=api,
        rex=rex,
        plan=plan,
        start=start,
        call=call,
        policy=policy,
        pin=pin,
        release=lambda **kw: call("release", "demo", "--confirm-pod", "pod1", **kw),
        collect=lambda **kw: call(
            "collect", "demo", "--destination", str(tmp_path / "results"), **kw
        ),
    )


def test_external_config_is_bound_before_rental(lab, tmp_path):
    config = tmp_path / "controller.toml"
    config.write_text("pinned")
    reviewed = lab.call(
        "plan",
        "study",
        "--profile",
        "train",
        "--run-id",
        "demo",
        "--policy",
        str(lab.policy),
        "--config",
        str(config),
    )
    assert reviewed["plan"]["controller_sha256"] == hashlib.sha256(b"pinned").hexdigest()
    config.write_text("changed")
    lab.start(reviewed, error="Controller config changed")
    assert lab.api.count == 0


def test_quoted_run_and_verified_release(lab, repo, tmp_path):
    d = lab.plan()
    assert [o["gpu"]["id"] for o in d["offers"]] == ["B", "A"]
    assert d["offers"][0]["estimated_window_usd"] == "0.812500"
    assert d["offers"][0]["stopped_storage_monthly_usd"] == "14.000000"
    assert all(method == "GET" for method, *_ in lab.api.calls)
    receipt = tmp_path / ".local/state/scientist/runpod/demo.json"
    assert TOKEN not in receipt.read_text() and receipt.stat().st_mode & 0o077 == 0
    advance_branch(repo, "experiments/study", "remote.toml", "updated")
    lab.call("start", "demo", "--approve", "wrong", error="Approval")
    assert lab.api.count == 0
    assert lab.start(d)["source_commit"] == lab.pin
    lab.start(d, error="already attempted")
    assert lab.call("status", "demo")["run"]["state"] == "completed"
    lab.rex.state = "running"
    assert lab.collect()["snapshot"]["final"] is False
    lab.release(error="final snapshot")
    lab.rex.state = "completed"
    assert lab.collect()["snapshot"]["final"]
    lab.call("release", "demo", "--confirm-pod", "pod2", error="exact")
    original = lab.api.pod["createdAt"]
    lab.api.pod["createdAt"] = "different"
    lab.release(error="identity")
    lab.api.pod["createdAt"] = original
    assert lab.release()["phase"] == "released"
    assert lab.release()["phase"] == "released"
    assert sum(m == "DELETE" for m, *_ in lab.api.calls) == 1


def test_existing_worker_never_rented_or_deleted(lab):
    lab.rex.existing = True
    d = lab.plan()
    assert not d["offers"] and d["plan"]["host"] == "spare"
    lab.start(d)
    lab.collect()
    lab.release(error="exact")
    assert lab.api.calls == []


@pytest.mark.parametrize("change", ["account", "offer", "policy", "worker", "expired"])
def test_stale_plans_do_not_create(lab, change, monkeypatch):
    d = lab.plan()
    if change == "account":
        lab.api.owner = "someone"
    elif change == "offer":
        lab.api.price = 0.41
    elif change == "policy":
        lab.policy.write_text(lab.policy.read_text().replace("minutes=60", "minutes=65"))
    elif change == "worker":
        lab.rex.existing = True
    else:
        monkeypatch.setattr(runpod.time, "time", lambda: d["plan"]["rental"]["expires"] + 1)
    lab.start(d, error="runpod_error")
    assert lab.api.count == lab.rex.launched == 0


def test_retry_after_lost_create_and_failed_match(lab):
    d = lab.plan()
    lab.api.timeout = True
    lab.start(d, error="Creation uncertain")
    lab.rex.matches = False
    lab.start(d, error="hardware checks")
    assert lab.call("status", "demo")["pod_id"] == "pod1"
    lab.rex.matches = True
    lab.start(d)
    keys = [k for m, _, k in lab.api.calls if m == "POST"]
    assert keys == [d["plan_sha256"]] * 2
    assert lab.api.count == lab.rex.launched == 1


def test_price_jump_blocks_deployment_and_allows_explicit_cleanup(lab):
    lab.api.cost = 0.9
    lab.start(lab.plan(), error="hourly cost")
    assert lab.rex.launched == 0
    assert lab.release()["phase"] == "released"


def test_unknown_launch_never_replays_or_releases_without_snapshot(lab):
    lab.rex.dispatched = True
    d = lab.plan()
    lab.start(d, error="connection lost")
    lab.start(d, error="already attempted")
    lab.release(error="final snapshot")
    lab.rex.config["provenance"]["scientist"]["source_commit"] = "0" * 40
    lab.collect(error="Unverified")
    assert lab.api.pod and lab.rex.launched == 1


@pytest.mark.parametrize("state", ["failed", "interrupted"])
def test_corrupted_evidence_prevents_release(lab, state):
    lab.start(lab.plan())
    lab.rex.state = state
    result = lab.collect()
    assert result["run"]["state"] == state
    (Path(result["directory"]) / "manifest.json").write_text("corrupted")
    lab.release(error="contents changed")
    assert lab.api.pod


def test_policy_too_small(lab):
    lab.policy.write_text(lab.policy.read_text().replace("volume_gb=70", "volume_gb=50"))
    lab.plan(error="min_disk_gib")
    assert lab.api.count == 0


def test_http_errors_and_redirects_do_not_expose_secrets(monkeypatch):
    client = Client(TOKEN)

    def fail(request, timeout):
        assert TOKEN not in request.full_url and timeout == 20
        assert request.get_header("Authorization") == f"Bearer {TOKEN}"
        raise HTTPError(request.full_url, 302, TOKEN, {}, io.BytesIO(TOKEN.encode()))

    monkeypatch.setattr(client._opener, "open", fail)
    with pytest.raises(RunpodError, match="HTTP 302") as exc:
        client.request("/account")
    assert TOKEN not in str(exc.value)


def test_openssh_alias_and_pinned_host_key(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    original = subprocess.run
    folder = tmp_path / ".ssh/scientist-runpod"
    alias = "scientist-test"
    config = tmp_path / "config"
    config.write_text(f"Include {folder}/*.conf\n")

    def ssh(args, **kw):
        if args[1] == "-G":
            return original(["ssh", "-F", str(config), *args[1:]], **kw)
        assert args[5] == alias
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(subprocess, "run", ssh)
    runpod_ssh.check_include(alias, str(tmp_path / "key"))
    assert not list(folder.iterdir())
    api = SimpleNamespace(
        request=lambda *a, **kw: dict(stdout=PUB, exitCode=0, truncated=False, timedOut=False)
    )
    direct = {"host": "8.8.8.8", "port": 2222, "username": "root", "command": "never run this"}
    pod = {"id": "pod1", "ssh": {"direct": direct}}
    assert runpod_ssh.connect(api, pod, alias, str(tmp_path / "key"))
    assert (folder / (alias + ".known_hosts")).read_text() == f"{alias} {PUB}\n"
    direct["host"] = "127.0.0.1"
    with pytest.raises(RunpodError, match="public IPv4"):
        runpod_ssh.connect(api, pod, alias, str(tmp_path / "key"))


def test_preparation_pauses_before_git_and_reuses_pod(lab):
    d = lab.plan()
    result = lab.call("start", "demo", "--approve", d["plan_sha256"], "--prepare-only")
    assert result["phase"] == "allocated" and lab.rex.launched == 0
    lab.start(d)
    assert lab.rex.launched == lab.api.count == 1


def test_published_commit_probe(repo):
    pin = add_experiment(repo, "study")
    project = {"repository": repo.as_uri()}
    runpod._check_published(project, pin)
    with pytest.raises(RunpodError, match="Publish"):
        runpod._check_published(project, "0" * 40)


def test_start_waits_through_container_startup(lab, monkeypatch):
    request = lab.api.request
    statuses = iter(["PROVISIONING", "STARTING", "RUNNING"])
    sleeps = []

    def transition(path, **kwargs):
        result = request(path, **kwargs)
        if path == "/pods/pod1":
            return dict(result, status=next(statuses, "RUNNING"))
        return result

    monkeypatch.setattr(lab.api, "request", transition)
    # Patch only the controller clock. subprocess can also sleep while waiting for Git.
    clock = SimpleNamespace(
        monotonic=runpod.time.monotonic, time=runpod.time.time, sleep=sleeps.append
    )
    monkeypatch.setattr(runpod, "time", clock)
    assert lab.start(lab.plan())["phase"] == "launched"
    assert sleeps == [5, 5]
    assert lab.api.count == lab.rex.launched == 1


@pytest.mark.parametrize("problem", ["missing", "changed", "skipped"])
def test_incomplete_finish_inventory_cannot_authorize_release(lab, problem):
    lab.start(lab.plan())
    if problem == "skipped":
        lab.rex.skipped = [{"path": "artifacts/result.json", "reason": "OSError"}]
    else:
        lab.rex.artifacts = {"artifacts/result.json": {"bytes": 1, "sha256": "0" * 64}}
    if problem == "changed":
        lab.rex.result = b"1"
    lab.collect(error="artifact inventory")
    lab.release(error="final snapshot")
    assert lab.api.pod and all(m != "DELETE" for m, *_ in lab.api.calls)
