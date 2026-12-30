"""Private native Preferences helper. No HTTP handlers and no shell evaluation."""

import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

from . import git, runner
from .cli import _configured_paths
from .errors import ScientistError

REX_SOURCE = (
    "remote-experiment-runner @ git+https://github.com/novastar53/remote-experiment-runner.git@"
    + runner.REX_REVISIONS[runner.RESOURCE_VERSION]
)
INSTALL = ["tool", "install", "--no-config", "--python", ">=3.11", REX_SOURCE]


def _status(link: Path, target: Path) -> str:
    if link.is_symlink():
        return "linked" if link.readlink() == target else "conflict"
    return "conflict" if link.exists() else "missing"


def _check(command: list[str], timeout: float = 5, *, env: dict | None = None) -> bytes:
    return subprocess.check_output(
        command, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=timeout, env=env
    )


class AgentTools:
    def __init__(self, resources: Path, config: Path, standalone: str):
        self.resources = resources
        self.config = config
        self.standalone = standalone
        home = Path.home()
        self.bin = home / ".local/bin"
        agent = resources / "Agent"
        skill = agent / "research-explorer"
        self.links = {
            "cli": (self.bin / "scientist", agent / "scientist"),
            "codex": (home / ".agents/skills/research-explorer", skill),
            "claude": (home / ".claude/skills/research-explorer", skill),
        }

    def _link(self, key: str, action: str) -> None:
        if key not in self.links:
            raise ValueError("Unknown integration.")
        link, target = self.links[key]
        if not link.parent.resolve().is_relative_to(Path.home().resolve()):
            raise ValueError("The installation directory points outside your home folder.")
        status = _status(link, target)
        if status == "conflict":
            raise ValueError(f"Existing file or link left untouched at {link}.")
        if action == "remove":
            if status == "linked":
                link.unlink()
            return
        if not self._available(key, target):
            raise ValueError("Missing agent resources. Reinstall Research Explorer.")
        if status == "missing":
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(target)  # Exclusive creation, including against a broken symlink.

    @staticmethod
    def _available(key: str, target: Path) -> bool:
        if key == "cli":
            return target.is_file() and os.access(target, os.X_OK)
        return all((target / name).is_file() for name in ("SKILL.md", "references/AGENTS.md"))

    def _rex(self) -> str | None:
        return shutil.which(os.path.expanduser(os.environ.get("SCIENTIST_REX") or "rex"))

    def _can_install(self) -> bool:
        return not (
            self._rex() or os.environ.get("SCIENTIST_REX") or os.path.lexists(self.bin / "rex")
        )

    def _install_rex(self) -> None:
        uv = shutil.which("uv")
        if (
            not uv
            or not self._can_install()
            or not self.bin.resolve().is_relative_to(Path.home().resolve())
        ):
            raise ValueError("Check uv, SCIENTIST_REX and existing rex commands before installing.")
        env = dict(os.environ)
        # uv needs a full host Git for private HTTPS access. Do not link a tool
        # environment to the copy of Python inside the replaceable app.
        bundled_bin = str(self.resources / "Runtime/bin")
        env["PATH"] = os.pathsep.join(p for p in env["PATH"].split(os.pathsep) if p != bundled_bin)
        for key in ("VIRTUAL_ENV", "UV_PYTHON", "PYTHONHOME", "PYTHONPATH", "RUNPOD_API_KEY"):
            env.pop(key, None)
        env.update(UV_TOOL_BIN_DIR=str(self.bin), GIT_TERMINAL_PROMPT="0")
        with subprocess.Popen(
            [uv, *INSTALL],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
            cwd=Path.home(),
            start_new_session=True,
        ) as process:
            try:
                code = process.wait(timeout=120)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                raise ValueError(
                    "rex installation timed out. Check GitHub access and retry."
                ) from None
        if code or not self._rex():
            raise ValueError("Check uv, Git and GitHub access, or copy the command to Terminal.")

    def _verify_repos(self, linked: bool) -> str:
        try:
            paths = _configured_paths(self.config) if self.config.exists() else {}
            if linked:
                args = [str(self.links["cli"][0])]
                try:
                    _check([*args, "workspace", "migrate", "--help"])
                except (OSError, subprocess.SubprocessError):
                    return "Linked Scientist lacks workspace migration. Check the app and link."
                if self.config.exists():
                    args.extend(["--repos", str(self.config)])
                listed = json.loads(_check([*args, "repos"], timeout=10))
                if listed != {alias: str(path) for alias, path in paths.items()}:
                    return "The launcher and Explorer have different repository lists."
            prefix = "CLI verified. " if linked else ""
            if not paths and self.standalone:
                paths = {"standalone": Path(self.standalone)}
            if not paths:
                return prefix + "No saved repositories. Add a repository first."
            deadline = time.monotonic() + 12
            for alias, path in paths.items():
                if time.monotonic() >= deadline:
                    return "Repository check incomplete. Try again."
                try:
                    _check(
                        ["git", "-C", str(path), "rev-parse", "--verify", "HEAD^{commit}"],
                        3,
                        env=git._SAFE_ENV,
                    )
                except (OSError, subprocess.SubprocessError):
                    return f"Could not read a Git commit for {alias}."
            if not self.config.exists():
                return prefix + "Standalone folder readable. Use --repo with its full path."
            return prefix + f"Readable Git repositories: {len(paths)}."
        except (ScientistError, ValueError, OSError, subprocess.SubprocessError):
            return "Check the installed launcher and the saved repository configuration."

    def run(self, request: dict) -> dict:
        action = request["action"]
        if action in {"install", "remove"}:
            self._link(request["target"], action)
        elif action == "install-rex":
            self._install_rex()
        elif action not in {"status", "verify"}:
            raise ValueError("Unknown agent action.")

        links = {key: _status(*paths) for key, paths in self.links.items()}
        rex = self._rex()
        checks = []
        if action in {"verify", "install-rex"}:
            for key, (_, target) in self.links.items():
                if links[key] == "linked" and not self._available(key, target):
                    checks.append(f"Missing {key} resources. Reinstall the app.")
            linked = links["cli"] == "linked"
            if not linked:
                checks.append("Install the Scientist launcher to verify CLI access.")
            checks.append(self._verify_repos(linked))
            if rex:
                try:
                    version = _check([rex, "--version"]).strip()
                    if version not in {f"rex {v}".encode() for v in runner.REX_REVISIONS}:
                        checks.append("Unsupported rex version.")
                    else:
                        checks.append(f"Detected {version.decode()}.")
                except (OSError, subprocess.SubprocessError):
                    checks.append("rex version check failed.")
        return {
            "links": links,
            "rex": rex,
            "uv": bool(shutil.which("uv")),
            "canInstall": self._can_install(),
            "checks": checks,
            "command": 'UV_TOOL_BIN_DIR="$HOME/.local/bin" uv ' + shlex.join(INSTALL),
        }


def main() -> None:
    try:
        tools = AgentTools(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3])
        result = {"agents": tools.run(json.load(sys.stdin))}
    except (ValueError, KeyError, OSError) as error:
        result = {"error": str(error)}
    print(json.dumps(result))


if __name__ == "__main__":
    main()
