"""Exercise file search and pinned links against real Git objects."""

import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from fastapi.testclient import TestClient

from scientist.api import create_app
from scientist.cli import main
from scientist.errors import InvalidArgumentError
from scientist.repository import MAX_PREVIEW_BYTES, ResearchRepository
from scientist.search import search


class SearchTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.git("init", "-q", "-b", "experiments/alpha")
        self.git("config", "user.name", "Tester")
        self.git("config", "user.email", "test@example.com")
        self.file = "notes/A & B + #1.md"
        (self.root / "notes").mkdir()
        (self.root / self.file).write_text("first\nNarrative state is here.\nNARRATIVE STATE")
        (self.root / "code.py").write_text("arithmetic_encode(x)\n")
        (self.root / "link.md").symlink_to("code.py")
        (self.root / ".env.local").write_text("narrative state")
        (self.root / "too-big").write_bytes(b"narrative state" + b"x" * MAX_PREVIEW_BYTES)
        (self.root / "binary").write_bytes(b"narrative state\x00")
        (self.root / "invalid").write_bytes(b"narrative state\xff")
        self.manifest("alpha", "completed")
        self.pin = self.git("rev-parse", "HEAD")
        self.git("checkout", "-qb", "experiments/beta")
        self.manifest("beta", "proposed")
        (self.root / self.file).write_text("uncommitted")
        self.repo = ResearchRepository(self.root)

    def git(self, *args):
        return subprocess.check_output(["git", "-C", self.root, *args], text=True).strip()

    def manifest(self, name, status):
        data = {"id": name, "parents": [], "status": status, "title": name}
        (self.root / "experiment.json").write_text(json.dumps(data))
        self.git("add", "-A")
        self.git("commit", "-qm", name)

    def test_literal_lines_and_snapshot_scope(self):
        result = search(self.repo, "narrative state", limit=1)
        self.assertEqual(result["total"], 4)
        self.assertEqual(result["experiments"], ["alpha", "beta"])
        self.assertFalse(result["incomplete"])
        (hit,) = result["hits"]
        self.assertEqual(hit["commit"], self.pin)
        self.assertEqual(hit["line"], 2)
        self.assertEqual(hit["match"], "Narrative state")
        self.assertEqual(hit["after"], " is here.")
        self.assertEqual(search(self.repo, "uncommitted")["total"], 0)
        self.assertEqual(search(self.repo, "file:*.py arithmetic_encode(x)")["total"], 2)
        self.assertEqual(search(self.repo, "file:link.md code.py")["total"], 0)
        query = 'status:completed file:notes/*.md "narrative state"'
        self.assertEqual([h["line"] for h in search(self.repo, query)["hits"]], [2, 3])

    def test_invalid_queries_and_partial_search(self):
        for query in ("", 'file:*.py ""', "file: a", "status:bogus a", "file:x file:y z"):
            with self.assertRaises(InvalidArgumentError):
                search(self.repo, query)
        with patch("scientist.search.MAX_FILES", 1):
            self.assertTrue(search(self.repo, "narrative state")["incomplete"])

    def test_api_alias_and_historical_link(self):
        with TestClient(create_app({"lab": self.root})) as client:
            params = {"q": "status:proposed narrative state", "repo": "lab"}
            response = client.get("/api/search", params=params)
            self.assertEqual(response.status_code, 200)
            headers = {"origin": "https://x.test"}
            rejected = client.get("/api/search", params=params, headers=headers)
            self.assertEqual(rejected.status_code, 403)
            hit = response.json()["hits"][0]
            url = urlsplit(hit["url"])
            self.assertEqual(url.path, "/repos/lab/experiments/beta")
            fields = parse_qs(url.query)
            self.assertEqual(fields["file"], [self.file])
            self.assertEqual(fields["line"], ["2"])
            self.git("commit", "-qam", "advance beta")
            self.assertEqual(client.get("/api/search", params=params).json()["total"], 0)
            path = "/api/experiments/beta/file"
            pin = fields["commit"][0]
            data = client.get(path, params={"path": self.file, "commit": pin, "repo": "lab"})
            self.assertIn(hit["match"], data.json()["content"].splitlines()[1])
            self.assertEqual(client.get("/api/search?q=a&repo=bad").status_code, 404)
            self.assertEqual(client.get("/api/search?q=a&limit=0").status_code, 400)

    def test_cli_links_round_trip(self):
        prefix = ["--repo", str(self.root)]
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(main([*prefix, "search", "narrative state", "--limit", "1"]), 0)
        (hit,) = json.loads(output.getvalue())["hits"]
        link = [*prefix, "link", "alpha", "--revision", self.pin, "--file", self.file, "--line"]
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(main([*link, "2"]), 0)
        self.assertEqual(output.getvalue().strip(), hit["url"])
        with redirect_stderr(io.StringIO()):
            self.assertEqual(main([*link, "4"]), 1)
            self.assertEqual(main([*prefix, "link", "alpha", "--line", "1"]), 1)

    def test_scoped_post_filters_before_hit_and_scan_limits(self):
        # Fill the first experiment with enough matches to crowd out beta.
        self.git("restore", ".")
        self.git("checkout", "-q", "experiments/alpha")
        (self.root / self.file).write_text("Narrative state\n" * 120)
        self.git("commit", "-qam", "many matches")
        url = "/api/search?repo=lab"
        body = {"query": "file:*.md narrative state", "experiments": ["beta"]}
        with TestClient(create_app({"lab": self.root})) as client:
            self.assertEqual(client.get(url, params={"q": body["query"]}).json()["total"], 122)
            with patch("scientist.search.MAX_FILES", 1):
                response = client.post(url, json=body)
            self.assertEqual(response.status_code, 200)
            data = response.json()
            self.assertEqual(data["experiments"], ["beta"])
            self.assertEqual(data["total"], 2)
            self.assertFalse(data["incomplete"])
            self.assertTrue(data["hits"][0]["url"].startswith("/repos/lab/experiments/beta?"))
            empty = {**body, "experiments": []}
            self.assertEqual(client.post(url, json=empty).json()["total"], 0)
            self.assertEqual(client.post("/api/search?repo=nope", json=body).status_code, 404)
            headers = {"origin": "https://other.test"}
            self.assertEqual(client.post(url, json=body, headers=headers).status_code, 403)
            self.assertEqual(client.post(url, content="text").status_code, 415)
