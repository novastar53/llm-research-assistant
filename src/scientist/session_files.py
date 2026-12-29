"""Session file access shared with the standard-library-only Explorer client."""

import os
import re
from pathlib import Path

from .errors import InvalidArgumentError


def session_root() -> Path:
    state = Path(os.environ.get("XDG_STATE_HOME", ""))
    if not state.is_absolute():
        state = Path.home() / ".local/state"
    return state / "scientist/sessions"


def read_record(root: Path, key: str) -> bytes:
    folder = root / key
    path = folder / "context.json"
    if not re.fullmatch("[a-f0-9]{32}", key) or folder.is_symlink() or path.is_symlink():
        raise InvalidArgumentError("invalid research session")
    try:
        return path.read_bytes()
    except FileNotFoundError as exc:
        raise InvalidArgumentError("unknown or closed research session") from exc
    except OSError as exc:
        raise InvalidArgumentError("cannot read saved research session") from exc
