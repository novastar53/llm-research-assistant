"""Live updates and agent handoff against real temporary Git refs."""

import subprocess
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from scientist.api import create_app
from scientist.models import NewExperiment
from scientist.repository import ResearchRepository


class LiveTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.paths = {key: root / key for key in ("a", "b")}
        for key, path in self.paths.items():
            subprocess.run(["git", "init", "-q", "-b", "main", path], check=True)
            self.git(key, "config", "user.name", "Test")
            self.git(key, "config", "user.email", "test@example.org")
            self.git(key, "commit", "--allow-empty", "-m", key)
            ResearchRepository(path).create_experiment(
                NewExperiment(id="trial", title=key), base="main"
            )
        self.client = self.enterContext(TestClient(create_app(self.paths)))
        self.url = "/api/selection"
        self.pin = self.git("b", "rev-parse", "experiments/trial")
        self.body = {"experiments": [{"id": "trial", "commit": self.pin}]}

    def git(self, key, *args):
        return subprocess.check_output(["git", "-C", self.paths[key], *args], text=True).strip()

    def test_live_pins(self):
        c = self.client
        self.assertEqual(c.get("/api/heads?repo=b").json(), {"trial": self.pin})
        self.assertFalse(c.get(self.url).is_success)
        self.assertTrue(c.post(self.url + "?repo=b", json=self.body).is_success)
        self.git("b", "checkout", "-q", "experiments/trial")
        self.git("b", "commit", "--allow-empty", "-m", "next")
        self.assertNotEqual(c.get("/api/heads?repo=b").json()["trial"], self.pin)
        result = c.get(self.url).json()
        self.assertEqual(result["alias"], "b")
        self.assertEqual(result["experiments"], self.body["experiments"])
        self.assertFalse(c.get(self.url + "?repo=a").is_success)
        self.git("b", "checkout", "-q", "main")
        self.git("b", "branch", "-D", "experiments/trial")
        self.assertEqual(c.get("/api/heads?repo=b").json(), {})
        self.assertFalse(c.get(self.url).is_success)
        c.post(self.url + "?repo=a", json={"experiments": []})
        self.assertEqual(c.get(self.url).json()["experiments"], [])

    def test_invalid_inputs(self):
        c = self.client
        url = self.url + "?repo=a"
        for headers in (
            {"Origin": "http://testserver:8888"},
            {"Host": "other.test"},
            {"Sec-Fetch-Site": "cross-site"},
        ):
            self.assertEqual(c.post(url, json=self.body, headers=headers).status_code, 403)
        self.assertEqual(c.post(url, content="{}").status_code, 415)
        self.assertFalse(c.post(self.url, json=self.body).is_success)
        self.assertFalse(c.post(url, json={"experiments": [{"id": "../"}]}).is_success)
        c.post(url, json=self.body)
        self.assertFalse(c.get(self.url).is_success)

    def test_single_repository(self):
        with TestClient(create_app(self.paths["b"])) as c:
            c.post(self.url, json=self.body)
            self.assertIsNone(c.get(self.url).json()["alias"])
            self.assertEqual(c.get(self.url).json()["repository"], "b")
