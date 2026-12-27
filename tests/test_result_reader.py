"""Read larger structured files without changing ordinary preview limits."""

import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from fastapi.testclient import TestClient

from scientist.api import create_app
from scientist.cli import main
from scientist.repository import MAX_PREVIEW_BYTES, MAX_RESULT_BYTES


class ResultReaderTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.git("init", "-q", "-b", "experiments/trial")
        self.git("config", "user.name", "Tester")
        self.git("config", "user.email", "test@example.com")
        manifest = {"id": "trial", "parents": [], "title": "Trial"}
        (self.root / "experiment.json").write_text(json.dumps(manifest))
        self.content = json.dumps({"nbformat": 4, "cells": [], "data": "a" * MAX_PREVIEW_BYTES})
        for name in ("run.ipynb", "metrics.CSV", "notes.txt", "metrics.tsv", "summary.json"):
            (self.root / name).write_text(self.content)
        (self.root / "bad.csv").write_bytes(b"\x00binary")
        (self.root / "bad.json").write_bytes(b"\xff")
        (self.root / "huge.tsv").write_bytes(b"a" * (MAX_RESULT_BYTES + 1))
        (self.root / "linked.ipynb").symlink_to("run.ipynb")
        self.git("add", "-A")
        self.git("commit", "-qm", "results")
        self.pin = self.git("rev-parse", "HEAD")
        (self.root / "run.ipynb").write_text("new version")
        self.git("commit", "-qam", "advance")
        self.client = self.enterContext(TestClient(create_app({"lab": self.root})))

    def git(self, *args):
        return subprocess.check_output(["git", "-C", self.root, *args], text=True).strip()

    def fetch(self, path, **params):
        return self.client.get(
            "/api/experiments/trial/file",
            params={"repo": "lab", "commit": self.pin, "path": path, **params},
        )

    def test_opt_in_is_bounded_and_revision_pinned(self):
        for name in ("run.ipynb", "metrics.CSV", "metrics.tsv", "summary.json"):
            self.assertEqual(self.fetch(name).status_code, 413)
            data = self.fetch(name, reader=True).json()
            self.assertEqual(data, {"path": name, "commit": self.pin, "content": self.content})
        for name in ("notes.txt", "huge.tsv"):
            self.assertEqual(self.fetch(name, reader=True).status_code, 413)
        for name in ("linked.ipynb", "bad.csv", "bad.json"):
            self.assertEqual(self.fetch(name, reader=True).status_code, 415)
        self.assertEqual(self.fetch("run.ipynb", reader=True, commit="HEAD").status_code, 400)
        self.assertEqual(self.fetch("run.ipynb", reader=True, repo="other").status_code, 404)

    def test_cli_pinned_notebook_link(self):
        output = io.StringIO()
        args = ["--repo", str(self.root), "link", "trial", "--revision", self.pin]
        with redirect_stdout(output):
            self.assertEqual(main([*args, "--file", "run.ipynb", "--line", "1"]), 0)
        self.assertIn(f"?commit={self.pin}&file=run.ipynb&line=1", output.getvalue())
