"""CI only. Use the moved app exactly as an agent with no source checkout would."""

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

resources, repo = map(Path, sys.argv[1:])
home = Path.home()
config = home / ".config/scientist/repos.toml"
config.parent.mkdir(parents=True)
config.write_text(f'[repositories]\nlab = "{repo}"\n')
os.chdir(home)


def preferences(action, **fields):
    process = subprocess.run(
        [sys.executable, "-IB", "-m", "scientist.desktop_agents", resources, config, ""],
        input=json.dumps({"action": action, **fields}),
        text=True,
        capture_output=True,
        check=True,
    )
    response = json.loads(process.stdout)
    assert "error" not in response, response
    return response["agents"]


def scientist(*args):
    return json.loads(subprocess.check_output(["scientist", *args]))


for target in ("cli", "codex", "claude"):
    assert preferences("install", target=target)["links"][target] == "linked"
for root in (".agents", ".claude"):
    skill = home / root / "skills/research-explorer"
    assert (skill / "SKILL.md").is_file()
    assert (skill / "references/AGENTS.md").is_file()
    assert (skill / "references/docs/rex.md").is_file()
assert "CLI verified. Readable Git repositories: 1." in preferences("verify")["checks"]
assert Path(scientist("repos")["lab"]) == repo.resolve()
graph = scientist("--repo", "@lab", "graph")
pin = graph["nodes"][0]["commit"]
assert scientist("--repo", str(repo), "graph")["nodes"][0]["commit"] == pin

# A local test double accepts only version queries and exact dry runs. No worker access.
shim = home / ".local/bin/rex"
shim.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} -IB "$HOME/mock_rex.py" "$@"\n')
shim.chmod(0o755)
(home / "mock_rex.py").write_text("""
import json, sys, tomllib
from pathlib import Path
args = sys.argv[1:]
if args == ["--version"]:
    print("rex 0.2.0")
    sys.exit()
assert args[0] == "start" and "--dry-run" in args
def option(key):
    return args[args.index(key) + 1]
config = tomllib.loads(Path(option("--config")).read_text())
for index, key in enumerate(args):
    if key == "--set":
        pair = tomllib.loads(args[index + 1])["provenance"]["scientist"]
        config.setdefault("provenance", {}).setdefault("scientist", {}).update(pair)
request = dict(config=config, host=option("--host"), ref=option("--ref"), commit=option("--ref"),
               runner=dict(version="0.2.0", source_revision=None))
target = dict(host=request["host"], run_id=option("--run-id"))
print(json.dumps(dict(action="start", dry_run=True, request=request, target=target)))
""")
assert "Detected rex 0.2.0." in preferences("verify")["checks"]
preview = scientist(
    "--repo",
    "@lab",
    "run",
    "trial",
    "--dry-run",
    "--host",
    "local",
    "--revision",
    pin,
    "--run-id",
    "desktop-test",
)
assert preview["source_commit"] == pin and len(preview["plan_sha256"]) == 64
assert preview["rex"]["dry_run"]
for target in ("codex", "claude", "cli"):
    assert preferences("remove", target=target)["links"][target] == "missing"
assert shim.exists() and config.exists()
print("Verified the standalone CLI, both agent links and a pinned dry run with mock rex")
