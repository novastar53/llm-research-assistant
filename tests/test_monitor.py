"""Read-only Explorer monitoring across the actual subprocess boundary."""

import json
import os
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from scientist import monitor, runner
from scientist.api import create_app
from scientist.models import NewExperiment
from scientist.repository import ResearchRepository


class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = self.root / "repo"
        subprocess.run(["git", "init", "-q", "-b", "main", self.repo], check=True)
        self.git("config", "user.name", "Tester")
        self.git("config", "user.email", "test@example.com")
        self.git("commit", "--allow-empty", "-m", "main")
        self.git("remote", "add", "origin", "https://github.com/example/lab.git")
        self.pin = (
            ResearchRepository(self.repo)
            .create_experiment(NewExperiment(id="trial", title="Test"), base="main")
            .commit
        )
        self.git("checkout", "-q", "experiments/trial")
        self.git("commit", "--allow-empty", "-m", "later")
        self.url = "/api/experiments/trial/runs"
        self.headers = {"X-Scientist-Monitor": "1"}
        self.rex = self.root / "rex"
        self.enterContext(patch.dict(os.environ, {"SCIENTIST_REX": str(self.rex)}))

    def git(self, *args):
        subprocess.run(["git", "-C", self.repo, *args], check=True, capture_output=True)

    def test_disabled_and_unavailable(self):
        with TestClient(create_app(self.repo)) as client:
            self.assertEqual(client.get(self.url, headers=self.headers).status_code, 404)
        with TestClient(create_app(self.repo, monitor_runs=True)) as client:
            self.assertEqual(client.get(self.url).status_code, 403)
            headers = {**self.headers, "Origin": "https://other.test"}
            self.assertEqual(client.get(self.url, headers=headers).status_code, 403)
            result = client.get(self.url, headers=self.headers)
            self.assertEqual(result.status_code, 503)
            self.assertNotIn(str(self.root), result.text)
            self.assertEqual(client.get("/api/graph").status_code, 200)

    def test_history(self):
        self.rex.write_text(
            """#!/usr/bin/env python3
import json, sys
from pathlib import Path
with Path(__file__).with_name("calls").open("a") as f:
    print(" ".join(sys.argv[1:]), file=f)
url = "https://github.com/example/lab.git"
if sys.argv[1] == "--version":
    print("rex 0.1.0")
elif sys.argv[1] == "list":
    print(json.dumps([dict(repository=url, run_id=i) for i in ("ok", "wrong", "offline")]))
else:
    key = sys.argv[-1]
    if key == "offline":
        sys.exit("SECRET SSH diagnostic")
    link = dict(experiment_id="trial" if key == "ok" else "other", branch="experiments/trial",
                source_commit="PIN", repository="github.com/example/lab")
    manifest = dict(repository=url, resolved_commit="PIN", run_id=key, host="worker",
                    exit_status=12, configuration=dict(provenance=dict(scientist=link)))
    print(json.dumps(dict(manifest=manifest, status=dict(state="failed", reason="SECRET"))))
""".replace("PIN", self.pin)
        )
        self.rex.chmod(0o700)
        with TestClient(create_app({"lab": self.repo}, monitor_runs=True)) as client:
            self.assertTrue(client.get("/api/graph?repo=lab").json()["monitor_runs"])
            result = client.get(self.url + "?repo=lab", headers=self.headers)
            self.assertEqual(result.status_code, 200)
            self.assertNotIn("SECRET", result.text)
            self.assertNotIn("github.com", result.text)
            body = json.loads(result.content)
            self.assertEqual(body["unverified_count"], 1)
            self.assertEqual([row["run_id"] for row in body["runs"]], ["ok"])
            self.assertEqual(body["runs"][0]["source_commit"], self.pin)
            self.assertEqual(body["runs"][0]["exit_status"], 12)
            self.assertCountEqual(
                (self.root / "calls").read_text().splitlines(),
                [
                    "--version",
                    "list --json",
                    "inspect --json -- ok",
                    "inspect --json -- wrong",
                    "inspect --json -- offline",
                ],
            )

    def test_dashboard_is_guarded(self):
        with TestClient(create_app(self.repo)) as client:
            self.assertEqual(client.get("/api/runs", headers=self.headers).status_code, 404)
        with TestClient(create_app(self.repo, monitor_runs=True)) as client:
            self.assertEqual(client.get("/api/runs").status_code, 403)
            for extra in (
                {"Origin": "https://other.test"},
                {"Host": "other.test"},
                {"Sec-Fetch-Site": "cross-site"},
            ):
                response = client.get("/api/runs", headers={**self.headers, **extra})
                self.assertEqual(response.status_code, 403)
            self.assertEqual(client.get("/api/runs", headers=self.headers).status_code, 503)

    def test_dashboard_single_pass_across_experiments(self):
        second = (
            ResearchRepository(self.repo)
            .create_experiment(NewExperiment(id="second", title="Second"), base="main")
            .commit
        )
        self.rex.write_text(
            """#!/usr/bin/env python3
import json, sys
from pathlib import Path
with Path(__file__).with_name("calls").open("a") as f:
    print(" ".join(sys.argv[1:]), file=f)
url = "https://github.com/example/lab.git"
if sys.argv[1] == "--version":
    print("rex 0.1.0")
elif sys.argv[1] == "list":
    ids = ["first", "next", "next", "offline", "wrong-pin", "malformed"]
    print(json.dumps([dict(repository=url, run_id=k) for k in ids] +
                     [dict(repository="https://github.com/else/lab", run_id="foreign")]))
else:
    key = sys.argv[-1]
    if key == "offline":
        sys.exit("SECRET")
    name = "trial" if key == "first" else "second"
    pin = "FIRST" if key in ("first", "wrong-pin") else "SECOND"
    link = dict(experiment_id=[] if key == "malformed" else name, branch="experiments/"+name,
                source_commit=pin, repository="github.com/example/lab")
    manifest = dict(repository=url, resolved_commit=pin, run_id=key, host="worker",
                    configuration=dict(provenance=dict(scientist=link)), token="SECRET")
    state = "running" if key == "first" else "unknown"
    print(json.dumps(dict(manifest=manifest, status=dict(state=state, reason="SECRET"))))
""".replace("FIRST", self.pin).replace("SECOND", second)
        )
        self.rex.chmod(0o700)
        with TestClient(create_app({"lab": self.repo}, monitor_runs=True)) as client:
            response = client.get("/api/runs?repo=lab", headers=self.headers)
            self.assertEqual(response.status_code, 200)
            self.assertNotIn("SECRET", response.text)
            self.assertNotIn("github.com", response.text)
            data = response.json()
            self.assertEqual(data["unverified_count"], 1)
            self.assertEqual(
                [(r["experiment_id"], r["source_commit"], r["state"]) for r in data["runs"]],
                [("trial", self.pin, "running"), ("second", second, "unknown")],
            )
            self.assertCountEqual(
                (self.root / "calls").read_text().splitlines(),
                [
                    "--version",
                    "list --json",
                    "inspect --json -- first",
                    "inspect --json -- next",
                    "inspect --json -- offline",
                    "inspect --json -- wrong-pin",
                    "inspect --json -- malformed",
                ],
            )

    def _controller(self, states):
        self.now = 100
        self.calls = []
        self.targets = {}
        url = "https://github.com/example/lab.git"

        def query(deadline, executable, action, *args):
            if action == "list":
                return [
                    dict(run_id=k, repository=url, host=self.targets.get(k, "worker"))
                    for k in states
                ]
            self.assertEqual(action, "inspect")
            key = args[-1]
            self.calls.append(key)
            if states[key] == "offline":
                raise runner.RunnerError("private diagnostic")
            link = dict(
                experiment_id="trial",
                branch="experiments/trial",
                source_commit=self.pin,
                repository="github.com/example/lab",
            )
            return {
                "manifest": {
                    "run_id": key,
                    "repository": url,
                    "resolved_commit": self.pin,
                    "host": self.targets.get(key, "worker"),
                    "configuration": {"provenance": {"scientist": link}},
                },
                "status": {"state": states[key]},
            }

        self.enterContext(patch.object(monitor, "_query", query))
        self.enterContext(patch.object(runner, "_executable", return_value="rex"))
        clock = self.enterContext(patch.object(monitor, "time"))
        clock.monotonic.side_effect = lambda: self.now
        return self.enterContext(TestClient(create_app(self.repo, monitor_runs=True)))

    def test_shared_cache_polls_active_and_rechecks_only_requested_history(self):
        states = dict(done="completed", bad="failed", stop="interrupted", live="running")
        client = self._controller(states)
        client.get("/api/runs", headers=self.headers).raise_for_status()
        self.assertCountEqual(self.calls, states)
        self.calls.clear()
        result = client.get(self.url, headers=self.headers).json()
        self.assertEqual(len(result["runs"]), 4)
        self.assertNotIn("experiment_id", result["runs"][0])
        self.assertEqual(self.calls, [])
        self.now += 30
        states["live"] = "completed"
        client.get(self.url, headers=self.headers).raise_for_status()
        self.assertEqual(self.calls, ["live"])
        self.now += 300
        client.get("/api/runs?recheck=done&recheck=other", headers=self.headers).raise_for_status()
        self.assertEqual(self.calls, ["live", "done"])
        self.targets["done"] = "new-worker"
        del states["bad"]
        data = client.get("/api/runs", headers=self.headers).json()
        self.assertEqual(self.calls, ["live", "done", "done"])
        self.assertEqual(len(data["runs"]), 3)
        self.assertEqual(data["runs"][0]["host"], "new-worker")

    def test_backoff_and_recovery(self):
        states = {"x": "offline"}
        client = self._controller(states)
        for seconds, attempts in [(0, 1), (30, 1), (60, 2), (120, 2), (179, 2)]:
            self.now = 100 + seconds
            result = client.get("/api/runs", headers=self.headers).json()
            self.assertEqual(len(self.calls), attempts)
            self.assertEqual(result["unverified_count"], 1)
            self.assertEqual(result["runs"], [])
        states["x"] = "running"
        self.now += 1
        result = client.get("/api/runs", headers=self.headers).json()
        self.assertEqual(result["runs"][0]["state"], "running")
        self.assertEqual(result["unverified_count"], 0)
        self.now += 30
        states["x"] = "offline"
        result = client.get("/api/runs", headers=self.headers).json()
        self.assertEqual(result["runs"], [])
        self.now += 60
        states["x"] = "completed"
        result = client.get("/api/runs", headers=self.headers).json()
        self.assertEqual(result["runs"][0]["state"], "completed")

    def test_revalidate_cached_pins_when_branch_changes(self):
        client = self._controller({"x": "completed"})
        self.assertEqual(len(client.get("/api/runs", headers=self.headers).json()["runs"]), 1)
        self.git("checkout", "-q", "main")
        self.git("branch", "-D", "experiments/trial")
        self.assertEqual(client.get("/api/runs", headers=self.headers).json()["runs"], [])
        ResearchRepository(self.repo).create_experiment(
            NewExperiment(id="trial", title="Rewritten"), base="main"
        )
        self.assertEqual(client.get("/api/runs", headers=self.headers).json()["runs"], [])
        self.git("branch", "-f", "experiments/trial", self.pin)
        self.assertEqual(len(client.get("/api/runs", headers=self.headers).json()["runs"]), 1)
        self.assertEqual(self.calls, ["x"])

    def test_bounded_discovery_prioritizes_new_registrations_and_reports_capacity(self):
        states = {str(i): "completed" for i in range(25)}
        client = self._controller(states)
        with patch.object(monitor, "MAX_RECORDS", 26):
            result = client.get("/api/runs", headers=self.headers).json()
            self.assertEqual(result["pending_count"], 5)
            self.assertEqual(len(self.calls), 20)
            states.update(fresh="running", excess="ready")
            result = client.get(self.url, headers=self.headers).json()
            self.assertEqual(result["pending_count"], 0)
            self.assertEqual(result["overflow_count"], 1)
            self.assertIn("fresh", self.calls)
            client.get("/api/runs", headers=self.headers).raise_for_status()
            self.assertEqual(len(self.calls), 26)

    def test_thousand_finished_runs_cost_no_repeat_worker_inspections(self):
        states = {f"job-{i}": "completed" for i in range(1000)}
        active = dict(a="running", b="launching", c="preparing")
        states.update(active)
        client = self._controller(states)
        for _ in range(51):
            result = client.get("/api/runs", headers=self.headers).json()
        self.assertEqual(result["pending_count"], 0)
        self.assertEqual(len(result["runs"]), 1003)
        self.assertCountEqual(self.calls, states)
        self.calls.clear()
        self.now += 30
        result = client.get("/api/runs", headers=self.headers).json()
        self.assertEqual(len(result["runs"]), 1003)
        self.assertCountEqual(self.calls, active)

    def test_due_checks_are_bounded_and_overdue_rows_rotate(self):
        states = {f"job-{i}": "running" for i in range(50)}
        client = self._controller(states)
        for _ in range(3):
            client.get("/api/runs", headers=self.headers).raise_for_status()
        self.calls.clear()
        self.now += 30
        result = client.get("/api/runs", headers=self.headers).json()
        self.assertEqual(len(self.calls), 40)
        self.assertEqual(sum(bool(row.get("stale")) for row in result["runs"]), 10)
        result = client.get("/api/runs", headers=self.headers).json()
        self.assertCountEqual(self.calls, states)
        self.assertFalse(any(row.get("stale") for row in result["runs"]))

    def test_same_origin_different_checkout_and_server_do_not_share_cache(self):
        client = self._controller({"x": "completed"})
        client.get("/api/runs", headers=self.headers).raise_for_status()
        other = self.root / "other"
        self.git("clone", "-q", str(self.repo), str(other))
        subprocess.run(
            ["git", "-C", other, "remote", "set-url", "origin", "https://github.com/example/lab"],
            check=True,
        )
        app = create_app({"a": self.repo, "b": other}, monitor_runs=True)
        with TestClient(app) as fresh:
            for alias in ("a", "b", "a"):
                result = fresh.get("/api/runs?repo=" + alias, headers=self.headers).json()
                self.assertEqual(len(result["runs"]), 1)
        self.assertEqual(self.calls, ["x", "x", "x"])

    def test_manual_page_has_priority_when_discovery_and_active_checks_compete(self):
        finished = [f"done-{i}" for i in range(20)]
        states = dict.fromkeys(finished, "completed")
        states.update({f"live-{i}": "running" for i in range(20)})
        client = self._controller(states)
        for _ in range(2):
            client.get("/api/runs", headers=self.headers).raise_for_status()
        self.calls.clear()
        self.now += 30
        states.update({f"new-{i}": "running" for i in range(20)})
        result = client.get("/api/runs", params={"recheck": finished}, headers=self.headers).json()
        self.assertEqual(len(self.calls), 40)
        self.assertTrue(set(finished).issubset(self.calls))
        self.assertEqual(result["pending_count"], 10)
        self.assertEqual(sum(bool(row.get("stale")) for row in result["runs"]), 10)

    def test_details_are_opt_in_and_scoped(self):
        urls = ("/api/runs/costs", "/api/runs/demo/progress")
        with TestClient(create_app(self.repo)) as client:
            for url in urls:
                self.assertEqual(client.get(url, headers=self.headers).status_code, 404)
        with TestClient(create_app(self.repo, monitor_runs=True)) as client:
            for url in urls:
                self.assertEqual(client.get(url).status_code, 403)
                response = client.get(
                    url, headers={**self.headers, "Origin": "https://bad.example"}
                )
                self.assertEqual(response.status_code, 403)
            with patch("scientist.costs.report", return_value={}) as report:
                client.get(urls[0], headers=self.headers).raise_for_status()
                report.assert_called_once_with(
                    Path.home() / ".local/state/scientist/runpod", "github.com/example/lab"
                )

    def test_worker_metrics_are_bounded_and_reverified(self):
        url = "/api/runs/demo/progress"
        target = dict(
            host="local",
            root=str(self.root),
            run_id="demo",
            repository="https://github.com/example/lab.git",
        )
        link = dict(
            experiment_id="trial",
            branch="experiments/trial",
            source_commit=self.pin,
            repository="github.com/example/lab",
        )
        manifest = dict(
            target,
            configuration={"provenance": {"scientist": link}},
            configuration_hash="a" * 64,
            resolved_commit=self.pin,
        )
        inspection = dict(manifest=manifest, status={"run_id": "demo", "state": "running"})
        run = self.root / "runs/demo"
        (run / "artifacts").mkdir(parents=True)
        (run / "manifest.json").write_text(json.dumps(manifest))
        metrics = run / "artifacts/metrics.jsonl"
        metrics.write_text(
            '{"step":1,"loss":1}\n'
            * 10000
            + '{"step":2,"loss":0.4,"secret":"private","invalid":NaN,"done":true}\n'
            'not json\n{"step":3,"loss":0.2}'
        )
        original = monitor._query

        def query(deadline, executable, *args):
            if args[0] == "pull":
                self.assertIn("--dry-run", args)
                return {"target": target}
            if args[0] == "inspect":
                return inspection
            if executable == "ssh":
                self.assertEqual(args[-3:-1], ("--", "user@worker"))
                self.assertIn("BatchMode=yes", args)
                return original(deadline, *shlex.split(args[-1]))
            return original(deadline, executable, *args)

        with (
            TestClient(create_app(self.repo, monitor_runs=True)) as client,
            patch.object(runner, "_executable", return_value="rex"),
            patch.object(monitor, "_query", side_effect=query) as probe,
        ):
            result = client.get(url, headers=self.headers)
            result.raise_for_status()
            self.assertNotIn("private", result.text)
            rows = result.json()["samples"]
            self.assertEqual(len(rows), 199)
            self.assertEqual(rows[-1], {"step": 2, "loss": 0.4})
            manifest["host"] = target["host"] = "user@worker"
            (run / "manifest.json").write_text(json.dumps(manifest))
            self.assertEqual(client.get(url, headers=self.headers).json()["samples"], rows)
            metrics.unlink()
            self.assertEqual(client.get(url, headers=self.headers).json()["samples"], [])
            metrics.symlink_to(run / "manifest.json")
            self.assertEqual(client.get(url, headers=self.headers).status_code, 503)
            probe.reset_mock()
            target["repository"] = "https://github.com/example/other"
            self.assertEqual(client.get(url, headers=self.headers).status_code, 503)
            self.assertEqual(probe.call_count, 1)

    def test_remote_probe_redacts_devices_and_rechecks_numeric_fields(self):
        from scientist.progress import _gpus

        devices = {"other": [95, 1, 10], "a": [103, 0, 10], "b": [83, 5, 10], "c": [50, 20, 10]}
        self.assertEqual(
            _gpus(["a", "b", "c"], devices),
            [{"index": 1, "utilization": 83, "used_mib": 5, "total_mib": 10}],
        )
