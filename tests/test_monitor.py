"""Read-only Explorer monitoring across the actual subprocess boundary."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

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
            self.assertEqual(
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
