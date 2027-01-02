"""Local session clients and explicit foreground agent launches."""

from __future__ import annotations

import argparse
import json
import os
import re
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from typing import Any

from .errors import InvalidArgumentError
from .session_files import read_record, session_root


def session_id(args: argparse.Namespace) -> str | None:
    value = getattr(args, "session", None)
    if value is None:
        value = os.environ.get("SCIENTIST_SESSION")
    if value is not None and not re.fullmatch("[a-f0-9]{32}", value):
        raise InvalidArgumentError("invalid research session ID")
    owner = os.environ.get("SCIENTIST_OWNER_SESSION")
    if owner and owner != value:
        raise InvalidArgumentError("this agent is bound to a different research session")
    return value


def scoped(url: str, args: argparse.Namespace) -> str:
    key = session_id(args)
    return url if key is None else url + ("&" if "?" in url else "?") + "session=" + key


def add_commands(sub: argparse._SubParsersAction) -> None:
    context = sub.add_parser("context", help="read session research or independent Git context")
    context.add_argument("--session")
    context.add_argument("--port", type=int)
    session = sub.add_parser("session", help="manage local Explorer research sessions")
    session.add_argument("--port", type=int, default=8000)
    actions = session.add_subparsers(dest="action", required=True)
    adopt = actions.add_parser("adopt", help="register the running agent with a research session")
    adopt.add_argument("--scope", choices=["experiment", "repository"], default="experiment")
    adopt.add_argument(
        "--name", help="name for a new session (default: experiment ID or repository name)"
    )
    adopt.add_argument("--experiment", help="require this experiment branch")
    adopt.add_argument("--session", help="require this saved session ID")
    detach = actions.add_parser("detach", help="release this Codex desktop conversation")
    detach.add_argument("--session", help="require this saved session ID")
    for action in ("create", "list", "attach", "close"):
        cmd = actions.add_parser(action)
        cmd.add_argument("--port", type=int, default=argparse.SUPPRESS)
        if action == "create":
            cmd.add_argument("--name", default="Independent agent")
            cmd.add_argument("--scope", choices=["experiment", "repository"], default="experiment")
        if action in ("attach", "close"):
            cmd.add_argument("session")
        if action == "attach":
            cmd.add_argument(
                "--expect-revision", type=int, help="launch only with this saved revision"
            )
            cmd.add_argument("--agent", metavar="codex|claude", help="launch in this repository")
            cmd.add_argument(
                "--workspace",
                choices=["auto", "repository", "experiment", "review"],
                help="agent starting directory (default: auto)",
            )
            cmd.add_argument("--experiment", help="working branch ID for --workspace experiment")
            cmd.add_argument(
                "--agent-args", nargs=argparse.REMAINDER, default=[], help=argparse.SUPPRESS
            )
        if action == "create":
            cmd.add_argument("--experiment")
            cmd.add_argument("--revision", dest="commit")
    context.add_argument("--experiment", help="resolve an explicit experiment offline")
    context.add_argument("--revision", dest="commit")


def request(port: int, url: str, payload: dict | None = None) -> Any:
    if not 1 <= port <= 65535:
        raise InvalidArgumentError("invalid Explorer port")
    client = HTTPConnection("127.0.0.1", port, timeout=15)
    try:
        if payload is None:
            client.request("GET", url)
        else:
            client.request("POST", url, json.dumps(payload), {"Content-Type": "application/json"})
        response = client.getresponse()
        limit = 4 * 1024 * 1024
        raw = response.read(limit + 1)
        if len(raw) > limit:
            raise InvalidArgumentError("context exceeds 4 MiB; select fewer experiments")
        data = json.loads(raw)
        if response.status != 200:
            raise InvalidArgumentError(data["error"]["message"])
        return data
    except (HTTPException, OSError, ValueError, KeyError, TypeError) as exc:
        raise InvalidArgumentError(
            f"cannot reach Explorer on port {port}; check the session"
        ) from exc
    finally:
        client.close()


def verify_alias(alias: str, directory: str, config: Path | None) -> None:
    from .cli import _configured_paths

    if _configured_paths(config).get(alias) != Path(directory):
        raise InvalidArgumentError(
            f"saved session no longer matches @{alias}. Check scientist repos "
            "or use --repos with the original configuration"
        )


def _saved_binding(key: str) -> tuple[str | None, Path]:
    # Keep live, port-based reads available to standard-library-only clients.
    try:
        saved = json.loads(read_record(session_root(), key))
        alias = saved["alias"]
        if saved["id"] != key or (alias is not None and not isinstance(alias, str)):
            raise ValueError
        return alias, Path(saved["directory"])
    except (ValueError, KeyError, TypeError) as exc:
        raise InvalidArgumentError("cannot verify saved research session") from exc


def check_owner_mapping(paths: dict[str, Path]) -> None:
    """Reject alias drift even when a managed agent calls graph without context."""
    alias, directory = _saved_binding(os.environ["SCIENTIST_OWNER_SESSION"])
    if alias is not None and paths.get(alias) != directory:
        raise InvalidArgumentError(f"saved session no longer matches @{alias}")


def server_context(args: argparse.Namespace, endpoint: str) -> dict:
    result = request(args.port, scoped(endpoint, args))
    alias = result.get("alias")
    # An explicit live server can supply its own mapping. If the CLI also
    # has one, the same alias must identify the same checkout in both.
    if alias and (
        args.repos
        or "SCIENTIST_REPOS" in os.environ
        or (Path.home() / ".config/scientist/repos.toml").exists()
    ):
        key = session_id(args)
        if not key or result.get("id") != key:
            raise InvalidArgumentError("cannot verify saved research session")
        saved_alias, directory = _saved_binding(key)
        if saved_alias != alias:
            raise InvalidArgumentError("cannot verify saved research session")
        verify_alias(alias, str(directory), args.repos)
    return result


def named_read(args: argparse.Namespace, *, selection_only=False) -> dict:
    key = session_id(args)
    if key is None:
        raise InvalidArgumentError("a named research session is required")
    if args.port is not None:
        endpoint = "/api/selection" if selection_only else "/api/explorer/context"
        try:
            return server_context(args, endpoint)
        except InvalidArgumentError as exc:
            if not isinstance(exc.__cause__, ConnectionRefusedError):
                raise
    from .repository import ResearchRepository
    from .session_store import SessionStore

    store = SessionStore()
    item = store.read(key)
    if item.alias is not None:
        verify_alias(item.alias, item.directory, args.repos)
    path = Path(item.directory)
    if path.resolve() != path or not path.is_dir():
        raise InvalidArgumentError("saved research repository is unavailable")
    repo = ResearchRepository(path)
    if item.scope == "repository" and item.git_directory_id != repo.git_directory_id:
        raise InvalidArgumentError("saved Git directory changed; verify the repository and session")
    result = item.context(repo, selection_only)
    if item.scope == "repository" and not selection_only:
        from .session_owner import ownership

        with store.locked():
            if store.read(key) != item:
                raise InvalidArgumentError("session changed; retry context")
            result["ownership"] = ownership(store, item)
        result["workspaces"] = []
    if len(json.dumps(result, ensure_ascii=False).encode()) > 4 * 1024 * 1024:
        raise InvalidArgumentError("context exceeds 4 MiB; select fewer experiments")
    return result


def independent(args: argparse.Namespace) -> dict:
    from .cli import _target
    from .repository import ResearchRepository

    path, alias = _target(args)
    repo = ResearchRepository(path)
    selected = []
    if args.experiment:
        sha = repo.resolve_revision(args.experiment, commit=args.commit)
        selected.append(
            {"id": args.experiment, "branch": "experiments/" + args.experiment, "commit": sha}
        )
    elif args.commit:
        raise InvalidArgumentError("--revision requires --experiment")
    return {
        "id": None,
        "alias": alias,
        "repository": alias or Path(path).resolve().name,
        "research": {
            "focus": args.experiment,
            "selected": selected,
            "mode": "single" if selected else "repository",
        },
    }


def run(args: argparse.Namespace) -> None:
    url = "/api/explorer/"
    if args.command == "context" and session_id(args) is None:
        result = independent(args)
    elif args.command == "session" and args.action == "adopt":
        from .session_adopt import adopt

        result = adopt(args)
    elif args.command == "session" and args.action == "detach":
        from .session_adopt import detach_desktop

        result = detach_desktop(args)
    elif args.command == "session" and args.action == "create":
        if args.repos:
            raise InvalidArgumentError("use the running Explorer's repository mapping")
        payload = {"name": args.name, "experiment": args.experiment, "commit": args.commit}
        if args.scope == "repository":
            payload["scope"] = args.scope
        url += "sessions"
        if args.repo and re.fullmatch(r"@[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", args.repo):
            url += "?repo=" + args.repo[1:]
        else:
            payload["directory"] = str(Path(args.repo or ".").expanduser().resolve())
        result = request(args.port, url, payload)
    elif args.repo or (args.repos and args.command == "session" and args.action != "attach"):
        raise InvalidArgumentError("a session already identifies its repository")
    elif args.command == "context":
        if args.experiment or args.commit:
            raise InvalidArgumentError(
                "use the session selection or resolve an independent context"
            )
        result = named_read(args)
    elif args.action == "list":
        result = request(args.port, url + "sessions")
    elif args.action == "attach":
        from .session_owner import SessionConflict, launch, require_detached
        from .session_store import SessionStore

        if args.expect_revision is not None and (not args.agent or args.expect_revision < 1):
            raise InvalidArgumentError("--expect-revision requires --agent and a positive revision")
        if args.workspace and not args.agent:
            raise InvalidArgumentError("--workspace requires --agent")
        if (args.workspace == "experiment") != (args.experiment is not None):
            raise InvalidArgumentError("use --workspace experiment and --experiment ID together")
        if args.experiment is not None and not re.fullmatch(
            "[a-z0-9][a-z0-9-]{0,63}", args.experiment
        ):
            raise InvalidArgumentError("choose a valid experiment ID")

        session_id(args)
        store = SessionStore()
        with store.locked():
            item = store.read(args.session)
            require_detached(store, item)
            if args.expect_revision is not None and item.revision != args.expect_revision:
                raise SessionConflict(
                    "Session changed. Refresh Sessions and confirm the current revision."
                )
        if args.agent:
            from .workspaces import CheckoutConflict

            try:
                launch(
                    store,
                    item,
                    args.agent,
                    args.agent_args,
                    config=args.repos,
                    workspace=args.workspace or "auto",
                    experiment=args.experiment,
                )
            except CheckoutConflict as exc:
                # Prompt only after releasing the checkout locks. Never bind to
                # a different session or silently choose a detached checkout.
                guidance = (
                    f"{exc.message}\nIf another session owns this checkout, use Agent → Attach "
                    "to Session once its agent exits. For a separate review from the repository "
                    "choose --workspace review. "
                    "Review mode is advisory."
                )
                raise SessionConflict(guidance) from exc
        if args.agent_args:
            raise InvalidArgumentError("--agent-args requires --agent")
        result = server_context(args, url + "context")
    else:
        result = request(args.port, scoped(url + "sessions/close", args), {})
    if args.command == "session" and args.action in ("create", "attach"):
        result["environment"] = {"SCIENTIST_SESSION": result["id"]}
    print(json.dumps(result, indent=2))
