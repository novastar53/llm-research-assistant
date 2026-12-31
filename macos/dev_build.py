"""Run a development build step only when its inputs change or its output is missing."""

import hashlib
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
from contextlib import ExitStack
from pathlib import Path
from xml.parsers.expat import ExpatError


def check_app():
    app = Path("build/Research Explorer.app")
    plist = app / "Contents/Info.plist"
    if (
        app.parent.is_symlink()
        or app.is_symlink()
        or plist.is_symlink()
        or plist.parent.is_symlink()
    ):
        raise SystemExit("Refusing to modify a symlinked app")
    if not app.exists():
        return
    try:
        info = plistlib.loads(plist.read_bytes())
        if not isinstance(info, dict):
            raise ValueError
    except (OSError, ValueError, plistlib.InvalidFileException, ExpatError, OverflowError) as exc:
        raise SystemExit(
            f"Cannot verify {plist}. Quit the app, move '{app}' out of build "
            "to a safe location, then rerun make. The bundle has been preserved."
        ) from exc
    if (
        info.get("CFBundleIdentifier") != "com.vikrampawar.ResearchExplorer"
        or info.get("ScientistCheckout") != os.getcwd()
    ):
        raise SystemExit("Refusing to modify an app outside this checkout's development build")
    return app


def agent_links(check_only=False):
    """Point the three per-user integrations at this checkout's verified bundle."""
    app = check_app()
    if not app:
        raise SystemExit("Missing development app. Run make app first.")
    home = Path.home()
    resources = Path("Contents/Resources/Agent")
    agent = app.absolute() / resources
    skill = agent / "research-explorer"
    links = (
        (home / ".local/bin/scientist", agent / "scientist"),
        (home / ".agents/skills/research-explorer", skill),
        (home / ".claude/skills/research-explorer", skill),
    )
    installed = [
        folder / app.name / resources for folder in (Path("/Applications"), home / "Applications")
    ]
    if not check_only:
        for path in (agent / "scientist", skill / "SKILL.md", skill / "references/AGENTS.md"):
            if not path.is_file() or path.resolve() != path:
                raise SystemExit(f"Missing or symlinked development resource: {path}")
        if not os.access(agent / "scientist", os.X_OK):
            raise SystemExit("The development Scientist launcher is not executable.")
        # A cached bundle can outlive its working Python environment.
        for command in (["session", "adopt"], ["workspace", "inspect"]):
            try:
                subprocess.run(
                    [agent / "scientist", *command, "--help"],
                    stdout=subprocess.DEVNULL,
                    timeout=15,
                    check=True,
                )
            except (OSError, subprocess.SubprocessError) as exc:
                raise SystemExit(
                    f"Cannot run development Scientist. Check .venv and retry make links. {exc}"
                ) from exc

    # Check every destination before making changes. Compare literal targets
    # so a removed installation can still be migrated without following links.
    plan = {}
    for link, target in links:
        parent_dir = link.parent.resolve()
        if not parent_dir.is_relative_to(home.resolve()):
            raise SystemExit(f"Link directory points outside your home: {link.parent}")
        old = link.readlink() if link.is_symlink() else None
        if old == target:
            if not check_only:
                print(f"Already linked: {link}")
            continue
        known = old in (folder / target.name for folder in installed)
        if check_only:
            if known:
                print(
                    f"{link} still uses an installed app. Run make links to switch to this build."
                )
            continue
        for parent in (link.parent.parent, link.parent):
            if os.path.lexists(parent) and not parent.is_dir():
                raise SystemExit(f"Cannot create links. Check the directory at {parent}")
        if not known and os.path.lexists(link):
            raise SystemExit(f"Conflict at {link}. No links changed. Inspect this path first.")
        # Codex and Claude may share a skill directory through a symlink.
        plan[parent_dir / link.name] = (target, old)

    if plan:
        install_links(plan)
    for link, (target, _) in plan.items():
        print(f"Linked {link} -> {target}")


def install_links(plan):
    # Stage in each destination directory so permission errors surface before
    # the first switch and replacements stay on the same filesystem.
    with ExitStack() as stack:
        staged = {}
        for link, (target, old) in plan.items():
            link.parent.mkdir(parents=True, exist_ok=True)
            folder = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=link.parent)))
            (folder / "new").symlink_to(target)
            if old is not None:
                (folder / "old").symlink_to(old)
            staged[link] = folder

        changed = []
        try:
            for link, (target, old) in plan.items():
                if old is None:
                    # Exclusive creation preserves a file that appeared during staging.
                    link.symlink_to(target)
                else:
                    if link.readlink() != old:
                        raise OSError(f"Link changed during setup. Check {link} and retry.")
                    (staged[link] / "new").replace(link)
                changed.append(link)
        except (OSError, KeyboardInterrupt) as exc:
            failures = []
            for link in reversed(changed):
                target, old = plan[link]
                try:
                    if link.readlink() != target:
                        raise OSError("link changed during setup")
                    if old is None:
                        link.unlink()
                    else:
                        (staged[link] / "old").replace(link)
                except OSError as error:
                    failures.append(f"{link} ({error})")
            if failures:
                raise OSError(f"{exc}. Could not restore {', '.join(failures)}") from exc
            raise


def main(stamp, output, *args, tree=None):
    split = args.index("--")
    inputs, command = args[:split], args[split + 1 :]
    digest = hashlib.sha256()
    # The app embeds the checkout path. Include names to detect removals and renames.
    for value in (os.getcwd(), *command):
        digest.update(os.fsencode(value) + b"\0")
    for root in map(Path, inputs):
        for path in sorted(root.rglob("*")) if root.is_dir() else [root]:
            if path.is_file():
                digest.update(os.fsencode(path) + b"\0")
                digest.update(hashlib.sha256(path.read_bytes()).digest())
    key = digest.hexdigest()
    marker = Path(stamp)

    def fingerprint():
        if tree is None:
            return key
        # Check nested resources without rehashing the compiled binaries.
        inventory = digest.copy()
        for path in sorted(tree.rglob("*")):
            if path != marker and path.is_file():
                inventory.update(os.fsencode(path) + b"\0")
                inventory.update(str(path.stat().st_size).encode() + b"\0")
        return inventory.hexdigest()

    if Path(output).is_file() and marker.is_file() and marker.read_text() == fingerprint():
        if tree == Path("build/Research Explorer.app"):
            check_app()
        return
    # A failed build may already have modified the output. Never reuse its old stamp.
    marker.unlink(missing_ok=True)
    print("+", *command, flush=True)
    status = subprocess.run(command, check=False).returncode
    if status:
        raise SystemExit(status)
    if not Path(output).is_file():
        raise SystemExit(f"Missing build output: {output}")
    marker.write_text(fingerprint())


if __name__ == "__main__":
    if sys.argv[1:] in (["--links"], ["--check-links"]):
        check_only = sys.argv[1] == "--check-links"
        try:
            agent_links(check_only)
        except (OSError, RuntimeError, SystemExit) as exc:
            if not check_only:
                raise SystemExit(f"Cannot set up agent links: {exc}") from exc
            print(f"Could not check agent links: {exc}", file=sys.stderr)
    elif sys.argv[1:] == ["--check-app"]:
        check_app()
    elif sys.argv[1:] == ["--clean-app"]:
        if app := check_app():
            shutil.rmtree(app)
    elif sys.argv[1] == "--tree":
        main(*sys.argv[3:], tree=Path(sys.argv[2]))
    else:
        main(*sys.argv[1:])
