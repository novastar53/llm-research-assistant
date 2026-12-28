"""Private, pipe-only repository settings for the native app. No HTTP write routes."""

import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

from .cli import _configured_paths
from .errors import ScientistError
from .repository import ResearchRepository

_CHANGED = "The repository list changed on disk. Reload it before saving."
_UNSUPPORTED = "Use a [repositories] table with one path per line to edit this file in the app."


def _snapshot(config: Path) -> tuple[bytes, str]:
    try:
        if not stat.S_ISREG(config.stat().st_mode):
            raise ValueError("Choose a regular file for repos.toml.")
        data = config.read_bytes()
    except FileNotFoundError:
        return b"", "missing"
    return data, hashlib.sha256(data).hexdigest()


def load(config: Path) -> dict:
    data, revision = _snapshot(config)
    table = tomllib.loads(data.decode("utf-8")).get("repositories", {})
    if not isinstance(table, dict) or not all(isinstance(v, str) for v in table.values()):
        raise ValueError(_UNSUPPORTED)
    return {
        "revision": revision,
        "repositories": [{"alias": name, "path": path} for name, path in table.items()],
    }


def _render(data: bytes, entries: dict[str, str]) -> str:
    """Preserve comments and other tables. Refuse unfamiliar syntax rather than losing data."""
    text = data.decode("utf-8")
    original = tomllib.loads(text)
    lines = text.splitlines(keepends=True)
    newline = "\r\n" if "\r\n" in text else "\n"
    headers = [
        i
        for i, line in enumerate(lines)
        if re.fullmatch(r"\s*\[\s*repositories\s*\]\s*(?:#.*)?", line.rstrip())
    ]
    if not headers:
        if "repositories" in original:
            raise ValueError(_UNSUPPORTED)
        if text and not text.endswith("\n"):
            lines.append(newline)
        lines.append("[repositories]" + newline)
        start = len(lines)
    elif len(headers) == 1:
        start = headers[0] + 1
    else:
        raise ValueError(_UNSUPPORTED)

    end = start
    existing = {}
    notes = []
    while end < len(lines) and not lines[end].lstrip().startswith("["):
        line = lines[end]
        end += 1
        if not line.strip() or line.lstrip().startswith("#"):
            notes.append(line)
            continue
        try:
            [(name, value)] = tomllib.loads(line).items()
        except ValueError:
            raise ValueError(_UNSUPPORTED) from None
        if not isinstance(value, str):
            raise ValueError(_UNSUPPORTED)
        # Hashes inside quoted paths are data. Only the suffix following the closing quote
        # can be a comment. Keep removed or replaced rows' comments as standalone notes.
        match = re.fullmatch(
            r"""\s*(?:[\w-]+|"[^"]*"|'[^']*')\s*=\s*(?:"(?:[^"\\]|\\.)*"|'[^']*')\s*(#.*)?""",
            line.rstrip(),
        )
        if not match:
            raise ValueError(_UNSUPPORTED)
        if entries.get(name) == value:
            existing[name] = "".join(notes) + line.rstrip("\r\n")
            notes = []
        elif match[1]:
            notes.append(match[1] + newline)

    prefix = "".join(lines[:start])
    if not prefix.endswith("\n"):
        prefix += newline
    rows = [
        existing.get(name, f"{name} = {json.dumps(path, ensure_ascii=False)}") + newline
        for name, path in entries.items()
    ]
    result = prefix + "".join(rows + notes + lines[end:])
    parsed = tomllib.loads(result)
    if parsed != {**original, "repositories": entries} or list(parsed["repositories"]) != list(
        entries
    ):
        raise ValueError(_UNSUPPORTED)
    return result


def save(config: Path, revision: str, repositories: list[dict]) -> None:
    entries = {}
    for row in repositories:
        alias, path = row["alias"], row["path"]
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", alias):
            raise ValueError(
                "Use 1-64 letters, digits, hyphens or underscores. Start with a letter or digit."
            )
        if alias in entries:
            raise ValueError(f"Choose a unique alias for {alias}.")
        if not isinstance(path, str) or not path.strip():
            raise ValueError(f"Choose a folder for {alias}.")
        entries[alias] = path
    if not entries:
        raise ValueError("Keep at least one repository in the list.")
    data, current = _snapshot(config)
    if current != revision:
        raise ValueError(_CHANGED)
    if config.is_symlink():
        raise ValueError("This file is a symbolic link. Edit its target directly.")
    rendered = _render(data, entries)
    config.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Validate the exact bytes beside the destination so relative paths resolve as in the CLI.
    fd, name = tempfile.mkstemp(dir=config.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(rendered.encode("utf-8"))
            stream.flush()
            os.fsync(stream.fileno())
        for alias, path in _configured_paths(temporary).items():
            try:
                ResearchRepository(path)
            except (ScientistError, OSError, subprocess.TimeoutExpired):
                raise ValueError(
                    f"Check {alias}. Choose a readable Git repository with a commit."
                ) from None
        if config.is_symlink() or _snapshot(config)[1] != revision:
            raise ValueError(_CHANGED)
        if revision == "missing":
            os.link(temporary, config)
        else:
            os.replace(temporary, config)
    finally:
        temporary.unlink(missing_ok=True)


def main() -> None:
    config = Path(sys.argv[1])
    try:
        request = json.load(sys.stdin)
        if request["action"] == "load":
            result = load(config)
        elif request["action"] == "save":
            save(config, request["revision"], request["repositories"])
            result = {}
        else:
            raise ValueError("Unknown preferences action.")
    except (ValueError, ScientistError, OSError) as error:
        result = {"error": str(error)}
    print(json.dumps(result))


if __name__ == "__main__":
    main()
