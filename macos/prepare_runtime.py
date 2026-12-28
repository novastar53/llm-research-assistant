"""Stage a relocatable runtime from the verified CPython archive and locked wheels."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

PYTHON = "python3.12"
ROOT = Path(__file__).resolve().parents[1]


def copy_scientist(root: Path, site: Path) -> None:
    # Never recursively package a developer's checkout, config, caches or .env.
    files = subprocess.check_output(["git", "ls-files", "-z", "--", "src/scientist/*.py"], cwd=root)
    for name in files.decode().split("\0"):
        if name:
            source = root / name
            if source.is_symlink() or not source.resolve().is_relative_to(root / "src"):
                raise ValueError(f"Unexpected source link: {name}")
            target = site / source.relative_to(root / "src")
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)


def frontend_notices(frontend: Path) -> str:
    packages = json.loads((frontend / "package-lock.json").read_text())["packages"]
    notices = []
    for name, entry in packages.items():
        if not name or entry.get("dev"):
            continue
        folder = frontend / name
        if not folder.is_dir() or not folder.resolve().is_relative_to(frontend / "node_modules"):
            continue
        notices.append(f"{name} {entry['version']} ({entry.get('license', '')})")
        for path in sorted(folder.iterdir()):
            if (
                path.name.lower().startswith(("licen", "copying", "notice"))
                and path.is_file()
                and not path.is_symlink()
            ):
                notices.append(path.read_text(errors="replace"))
    return "\n\n".join(notices)


def stage(work: Path, resources: Path) -> None:
    python = work / "python"
    runtime = resources / "Runtime"
    (runtime / "bin").mkdir(parents=True)
    shutil.copy2(python / "bin" / PYTHON, runtime / "bin" / PYTHON)
    shutil.copy2(work / "git-src" / "git", runtime / "bin" / "git")
    stdlib = runtime / "lib" / PYTHON
    shutil.copytree(
        python / "lib" / PYTHON,
        stdlib,
        ignore=shutil.ignore_patterns(
            "__pycache__",
            "*.pyc",
            "*.a",
            "config-3.12*",
            "site-packages",
            "ensurepip",
            "idlelib",
            "turtledemo",
            "test",
            "tests",
            "tkinter",
            "_tkinter*.so",
        ),
    )
    for lib in (python / "lib").glob("*.dylib"):
        shutil.copy2(lib, runtime / "lib" / lib.name)
    site = stdlib / "site-packages"
    shutil.copytree(work / "wheels", site, ignore=shutil.ignore_patterns("bin", "__pycache__"))
    copy_scientist(ROOT, site)

    licenses = resources / "Licenses"
    licenses.mkdir()
    shutil.copyfile(ROOT / "LICENSE", licenses / "Scientist.txt")
    shutil.copyfile(work / "git-src" / "COPYING", licenses / "Git.txt")
    shutil.copyfile(python / "lib" / PYTHON / "LICENSE.txt", licenses / "Python.txt")
    if (python / "licenses").is_dir():
        shutil.copytree(python / "licenses", licenses / "Python")
    (licenses / "Frontend.txt").write_text(frontend_notices(ROOT / "frontend"))


if __name__ == "__main__":
    stage(Path(sys.argv[1]), Path(sys.argv[2]))
