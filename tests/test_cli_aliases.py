"""Exercise alias resolution with real, isolated Git repositories."""

import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import chdir, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from scientist.cli import _serve_paths, build_parser, main


class AliasTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(chdir(root))
        self.enterContext(patch.dict(os.environ, {"HOME": str(root)}))
        for name in ("a", "b"):
            subprocess.run(["git", "init", "-q", "-b", "main", name], check=True)
            self.git(name, "config", "user.name", "Test")
            self.git(name, "config", "user.email", "test@example.org")
            self.git(name, "commit", "--allow-empty", "-m", name)
        self.config = root / ".config/scientist/repos.toml"
        self.config.parent.mkdir(parents=True)
        self.config.write_text('[repositories]\nalpha="~/a"\nbeta="../../b"\n')

    def git(self, name, *args):
        return subprocess.check_output(["git", "-C", name, *args], text=True).strip()

    def cli(self, *args, fail=False):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            result = main(args)
        self.assertEqual(result, int(fail), err.getvalue())
        return (err if fail else out).getvalue().strip()

    def test_routes_and_history(self):
        paths = json.loads(self.cli("repos"))
        self.assertEqual(paths, {"alpha": str(Path.cwd() / "a"), "beta": str(Path.cwd() / "b")})
        for alias in paths:
            self.cli("--repo", alias, "create", "trial", "--title", alias, "--base", "main")
        self.cli("--repo", "@alpha", "extend", "trial", "child", "--title", "Child")
        self.assertIn("child", self.cli("--repo", "alpha", "graph"))
        self.assertNotIn("child", self.cli("--repo", "beta", "graph"))
        pin = self.git("a", "rev-parse", "experiments/trial")
        self.git("a", "checkout", "-q", "experiments/trial")
        self.git("a", "commit", "--allow-empty", "-m", "later")
        link = ("--repo", "alpha", "link", "trial", "--revision", pin)
        self.assertEqual(
            self.cli(*link, "--base-url", "http://localhost:9000/"),
            f"http://localhost:9000/repos/alpha/experiments/trial?commit={pin}",
        )
        self.cli("--repo", "beta", "link", "trial", "--revision", pin, fail=True)
        self.cli(*link, "--base-url", "https://key@host", fail=True)
        head = self.git("a", "rev-parse", "HEAD")
        self.assertEqual(
            self.cli("--repo", "./a", "link", "trial"),
            f"http://127.0.0.1:8000/experiments/trial?commit={head}",
        )

    def test_conflict_and_custom_config(self):
        Path("alpha").symlink_to("b")
        self.assertIn("ambiguous", self.cli("--repo", "alpha", "graph", fail=True))
        self.cli("--repo", "@alpha", "graph")
        self.cli("--repo", "./alpha", "graph")
        self.cli("--repo", "@missing", "graph", fail=True)
        self.config.rename(self.config.with_name("other.toml"))
        self.assertEqual(self.cli("repos"), "{}")
        custom = str(self.config.with_name("other.toml"))
        self.cli("--repos", custom, "--repo", "@alpha", "graph")
        parse = build_parser().parse_args
        self.assertEqual(
            _serve_paths(parse(["--repos", custom, "serve"])),
            _serve_paths(parse(["serve", "--repos", custom])),
        )
        self.assertEqual(_serve_paths(parse(["serve"])), ".")
