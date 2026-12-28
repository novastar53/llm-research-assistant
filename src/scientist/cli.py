"""Agent-facing CLI (spec section 4.2).

JSON on stdout for machine-readable operations; errors on stderr with a
nonzero exit status. This is a thin wrapper over ``ResearchRepository`` —
it is not a generic Git command proxy and has no interactive shell.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tomllib
from collections.abc import Sequence
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from .errors import InvalidArgumentError, ScientistError

if TYPE_CHECKING:
    from .chat import ChatConfig, ChatProfile
    from .models import NewExperiment
    from .repository import ResearchRepository

MERGE_EPILOG = """\
This creates a new experiment that scientifically combines the parents:
the child records a "combines" edge to each parent at its captured tip and
inherits the tree of --base-parent unchanged. It does NOT merge code trees;
perform any ordinary Git merge (or port code selectively) inside the child
worktree afterwards, keeping the child's experiment.json manifest.
"""


def _explorer_parser(sub: argparse._SubParsersAction) -> None:
    parser = sub.add_parser("explorer", help="navigate the local tab with Follow agent enabled")
    parser.add_argument("--port", type=int, default=8000)
    actions = parser.add_subparsers(dest="action", required=True)
    for action, help_text in {
        "show": "select and center an experiment",
        "open": "open a committed file in the reader",
        "highlight": "select experiments or traverse from one experiment",
        "fit": "frame named experiments, the selection or the entire graph",
        "graph": "return to the experiment graph",
        "clear": "clear selection and highlights",
        "switch": "navigate to a configured repository alias",
    }.items():
        cmd = actions.add_parser(action, help=help_text)
        cmd.add_argument("--port", type=int, default=argparse.SUPPRESS)
        if action in ("show", "open"):
            cmd.add_argument("id")
            cmd.add_argument("--revision", dest="commit", help="full commit SHA (default: tip)")
        if action == "open":
            cmd.add_argument("--file", dest="path", required=True)
            cmd.add_argument("--line", type=int)
        if action in ("highlight", "fit"):
            cmd.add_argument("ids", nargs="+" if action == "highlight" else "*")
        if action == "highlight":
            direction = cmd.add_mutually_exclusive_group()
            for name in ("parents", "children", "ancestors", "descendants", "siblings"):
                direction.add_argument(
                    "--" + name, dest="direction", action="store_const", const=name
                )
            cmd.add_argument("--fit", action="store_true")
        if action == "switch":
            cmd.add_argument("alias", help="configured alias, e.g. lab")


def _explorer(args: argparse.Namespace) -> None:
    if not 1 <= args.port <= 65535:
        raise InvalidArgumentError("invalid Explorer port")
    if args.repos is not None or (
        args.repo is not None and not re.fullmatch(r"@[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", args.repo)
    ):
        raise InvalidArgumentError("use --repo @alias or omit repository flags for the active tab")
    url = "/api/explorer/commands"
    if args.repo:
        url += "?repo=" + args.repo[1:]
    payload = {
        name: value
        for name, value in vars(args).items()
        if name not in {"command", "port", "repo", "repos"} and value is not None
    }
    if args.action == "switch":
        payload["alias"] = args.alias.removeprefix("@")
    client = HTTPConnection("127.0.0.1", args.port, timeout=30)
    try:
        client.request(
            "POST",
            url,
            json.dumps(payload),
            {
                "Content-Type": "application/json",
                "X-Scientist-Explorer": "1",
            },
        )
        response = client.getresponse()
        data = json.loads(response.read(65536))
        if response.status != 200:
            raise InvalidArgumentError(data["error"]["message"])
        if data["ok"] is not True or data["action"] != args.action:
            raise ValueError
        print(json.dumps(data, indent=2))
    except (HTTPException, OSError, ValueError, KeyError, TypeError) as exc:
        raise InvalidArgumentError(
            f"cannot confirm navigation on Explorer port {args.port}"
        ) from exc
    finally:
        client.close()


def build_parser(*, client_only: bool = False) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="scientist",
        description="Git-native research experiment graph tool (read + graph mutations)",
    )
    parser.add_argument(
        "--repo",
        default=None,
        help="repository path or configured alias (@name forces alias, ./name forces path)",
    )
    parser.add_argument("--repos", type=Path, help="Explorer repository configuration file")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("repos", help="print configured repository aliases and paths as JSON")
    _explorer_parser(sub)
    selection = sub.add_parser("selection", help="read the local Explorer selection as JSON")
    selection.add_argument("--port", type=int, default=8000)
    if client_only:
        return parser

    from .audit import DEFAULT_INACTIVE_DAYS
    from .chat import DEFAULT_ENDPOINT
    from .models import ExperimentStatus

    link = sub.add_parser("link", help="print a commit-pinned Explorer URL")
    link.add_argument("id")
    link.add_argument("--revision", help="full commit ID (default: experiment HEAD)")
    link.add_argument("--file", help="committed file path")
    link.add_argument("--line", type=int, help="one-based line within --file")
    link.add_argument("--base-url", default="http://127.0.0.1:8000")
    find = sub.add_parser("search", help="search committed text at experiment branch tips")
    find.add_argument("query", help="literal phrase with optional file: glob and status: filter")
    find.add_argument("--limit", type=int, default=100)
    find.add_argument("--base-url", default="http://127.0.0.1:8000")
    health = sub.add_parser("audit", help="check committed documents, results and provenance")
    health.add_argument(
        "--inactive-days",
        type=int,
        default=DEFAULT_INACTIVE_DAYS,
        help="flag in-progress experiments idle for this many days (default 30)",
    )
    health.add_argument(
        "--include-runs",
        action="store_true",
        help="inspect a bounded rex batch (may contact registered SSH workers)",
    )
    library = sub.add_parser("literature", help="discover references across experiment tips")
    library.add_argument("view", nargs="?", choices=("list", "audit"), default="list")
    sub.add_parser("graph", help="print the experiment graph as JSON")

    p_create = sub.add_parser("create", help="create a root experiment (no scientific parents)")
    p_create.add_argument("id", help="experiment ID (becomes branch experiments/<id>)")
    p_create.add_argument("--title", required=True)
    p_create.add_argument("--description", default="")
    p_create.add_argument(
        "--base",
        required=True,
        help="base commit ID or full local ref (e.g. refs/heads/main); resolved once",
    )

    p_extend = sub.add_parser("extend", help="create one experiment extending a parent")
    p_extend.add_argument("parent", help="parent experiment ID")
    p_extend.add_argument("id", help="new experiment ID")
    p_extend.add_argument("--title", required=True)
    p_extend.add_argument("--description", default="")
    p_extend.add_argument(
        "--parent-commit",
        default=None,
        help="pin a historical parent revision (default: the parent's current tip)",
    )

    p_split = sub.add_parser("split", help="create two or more experiments from one parent")
    p_split.add_argument("parent", help="parent experiment ID")
    p_split.add_argument(
        "--specs",
        required=True,
        help="path to a JSON array of NewExperiment objects "
        '([{"id": ..., "title": ..., "description": ...}, ...])',
    )
    p_split.add_argument("--parent-commit", default=None, help="historical parent pin")

    p_merge = sub.add_parser(
        "merge",
        help="create one experiment scientifically combining two or more parents",
        epilog=MERGE_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_merge.add_argument("parents", nargs="+", metavar="PARENT", help="parent experiment IDs")
    p_merge.add_argument("--id", required=True, help="new experiment ID")
    p_merge.add_argument("--title", required=True)
    p_merge.add_argument("--description", default="")
    p_merge.add_argument(
        "--base-parent",
        required=True,
        help="the parent whose tree the child inherits; must be one of the parents",
    )

    for command in (p_create, p_extend, p_merge):
        command.add_argument("--status", choices=list(ExperimentStatus))
        command.add_argument("--tag", action="append", default=[], help="repeat for each tag")

    p_run = sub.add_parser("run", help="start a Git-pinned experiment with rex")
    p_run.add_argument("--host", required=True, help="SSH alias or local")
    p_run.add_argument("--run-id", required=True, help="unique rex run ID")
    p_run.add_argument(
        "--config", type=Path, help="external rex TOML; default: committed remote.toml"
    )
    p_run.add_argument("--profile", help="rex configuration profile")
    p_run.add_argument("--dry-run", action="store_true", help="print the resolved rex plan")
    p_run.add_argument("--expect-plan", help="require the plan_sha256 from a previous dry run")
    p_runs = sub.add_parser("runs", help="list rex runs verified for an experiment")
    for execution in (p_run, p_runs):
        execution.add_argument("id", help="experiment ID")
        execution.add_argument("--revision", help="full commit SHA")
        execution.add_argument("--remote", default="origin", help="Git remote for repo identity")
        execution.add_argument("--rex", help="rex executable path (or set SCIENTIST_REX)")

    p_serve = sub.add_parser(
        "serve",
        help="run the read-only web explorer (serves the built frontend when present)",
    )
    p_serve.add_argument(
        "--repos",
        default=argparse.SUPPRESS,
        type=Path,
        help="TOML repository allowlist (default: ~/.config/scientist/repos.toml)",
    )
    p_serve.add_argument(
        "--monitor-runs",
        action="store_true",
        help="enable read-only rex inspection (may contact registered SSH workers)",
    )
    p_serve.add_argument("--host", default="127.0.0.1", help="bind address (default: loopback)")
    p_serve.add_argument("--port", type=int, default=8000, help="port (default: 8000)")
    p_serve.add_argument(
        "--chat",
        action="store_true",
        help="enable the read-only LLM copilot (requires --chat-model or SCIENTIST_CHAT_MODEL)",
    )
    p_serve.add_argument(
        "--chat-endpoint",
        default=None,
        help="OpenAI-compatible Chat Completions base URL "
        f"(default: env SCIENTIST_CHAT_ENDPOINT or {DEFAULT_ENDPOINT})",
    )
    p_serve.add_argument(
        "--chat-model",
        default=None,
        help="tool-capable model name, e.g. qwen2.5:3b (default: env SCIENTIST_CHAT_MODEL)",
    )
    p_serve.add_argument(
        "--chat-allow-hosted",
        action="store_true",
        help="explicitly opt in to sending repository content to a non-loopback endpoint "
        "(default: env SCIENTIST_CHAT_ALLOW_HOSTED=1)",
    )
    p_serve.add_argument(
        "--chat-timeout",
        type=float,
        default=None,
        help="per-request provider timeout in seconds (default: env SCIENTIST_CHAT_TIMEOUT or 60)",
    )
    p_serve.add_argument(
        "--chat-max-steps",
        type=int,
        default=None,
        help="maximum tool-calling rounds per turn (default: env SCIENTIST_CHAT_MAX_STEPS or 6)",
    )
    p_serve.add_argument(
        "--chat-profile",
        action="append",
        default=[],
        metavar="ID=MODEL",
        help="register an extra selectable model profile (repeatable; endpoint via "
        "SCIENTIST_CHAT_PROFILE_<ID>_ENDPOINT, API key via SCIENTIST_CHAT_API_KEY_<ID>)",
    )
    return parser


def _env_bool(value: str | None) -> bool:
    return (value or "").strip().lower() in ("1", "true", "yes", "on")


def _optional_env_bool(value: str | None) -> bool | None:
    cleaned = (value or "").strip().lower()
    if not cleaned:
        return None
    if cleaned in ("1", "true", "yes", "on"):
        return True
    if cleaned in ("0", "false", "no", "off"):
        return False
    raise InvalidArgumentError(
        f"invalid boolean value for SCIENTIST_CHAT_ENABLE_THINKING: {value!r}"
    )


def _chat_config_from_args(
    args: argparse.Namespace, env: dict[str, Any] | None = None
) -> ChatConfig | None:
    from .chat import DEFAULT_ENDPOINT, ChatConfig

    environ = os.environ if env is None else env
    requested = bool(
        args.chat
        or args.chat_model
        or args.chat_endpoint
        or environ.get("SCIENTIST_CHAT_MODEL")
        or environ.get("SCIENTIST_CHAT_ENDPOINT")
    )
    if not requested:
        return None
    model = args.chat_model or environ.get("SCIENTIST_CHAT_MODEL")
    if not model:
        raise InvalidArgumentError(
            "chat requires a model: pass --chat-model MODEL or set SCIENTIST_CHAT_MODEL"
        )
    endpoint = args.chat_endpoint or environ.get("SCIENTIST_CHAT_ENDPOINT") or DEFAULT_ENDPOINT
    try:
        return ChatConfig(
            base_url=endpoint,
            model=model,
            api_key=environ.get("SCIENTIST_CHAT_API_KEY") or None,
            allow_hosted=bool(
                args.chat_allow_hosted or _env_bool(environ.get("SCIENTIST_CHAT_ALLOW_HOSTED"))
            ),
            timeout_seconds=(
                args.chat_timeout
                if args.chat_timeout is not None
                else float(environ.get("SCIENTIST_CHAT_TIMEOUT", "60"))
            ),
            max_steps=(
                args.chat_max_steps
                if args.chat_max_steps is not None
                else int(environ.get("SCIENTIST_CHAT_MAX_STEPS", "6"))
            ),
            max_output_tokens=int(environ.get("SCIENTIST_CHAT_MAX_OUTPUT_TOKENS", "1024")),
            max_tool_chars=int(environ.get("SCIENTIST_CHAT_MAX_TOOL_CHARS", "16000")),
            max_total_tool_chars=int(environ.get("SCIENTIST_CHAT_MAX_TOTAL_TOOL_CHARS", "80000")),
            max_context_chars=int(environ.get("SCIENTIST_CHAT_MAX_CONTEXT_CHARS", "120000")),
            turn_timeout_seconds=float(environ.get("SCIENTIST_CHAT_TURN_TIMEOUT", "240")),
            enable_thinking=_optional_env_bool(environ.get("SCIENTIST_CHAT_ENABLE_THINKING")),
        )
    except ValueError as exc:
        raise InvalidArgumentError(f"invalid chat configuration: {exc}") from exc


def _chat_profiles_from_args(
    args: argparse.Namespace, env: dict[str, Any] | None = None
) -> list[ChatProfile]:
    from .chat import DEFAULT_ENDPOINT, ChatConfig, ChatProfile

    environ = os.environ if env is None else env
    default_cfg = _chat_config_from_args(args, env)
    if default_cfg is None or not default_cfg.model:
        return []
    profiles = [ChatProfile(id="default", label=default_cfg.model, config=default_cfg)]
    seen = {"default"}

    raw_specs = environ.get("SCIENTIST_CHAT_PROFILES")
    if raw_specs:
        from pydantic import BaseModel, ConfigDict, Field, ValidationError

        class _ProfileSpec(BaseModel):
            """Extra profile from SCIENTIST_CHAT_PROFILES. Credentials stay outside JSON."""

            model_config = ConfigDict(extra="forbid")

            model: str = Field(min_length=1, max_length=200)
            label: str | None = Field(default=None, max_length=128)
            base_url: str = DEFAULT_ENDPOINT
            allow_hosted: bool = False
            timeout_seconds: float = 60.0
            max_steps: int = 6
            max_output_tokens: int = 1024
            max_tool_chars: int = 16_000
            max_total_tool_chars: int = 80_000
            max_context_chars: int = 120_000
            turn_timeout_seconds: float = 240.0
            enable_thinking: bool | None = None

        try:
            decoded = json.loads(raw_specs)
        except json.JSONDecodeError as exc:
            raise InvalidArgumentError("SCIENTIST_CHAT_PROFILES must be valid JSON") from exc
        if not isinstance(decoded, dict):
            raise InvalidArgumentError("SCIENTIST_CHAT_PROFILES must be a JSON object")
        for profile_id, raw_spec in decoded.items():
            try:
                spec = _ProfileSpec.model_validate(raw_spec)
                config = ChatConfig(
                    base_url=spec.base_url,
                    model=spec.model,
                    api_key=environ.get(f"SCIENTIST_CHAT_API_KEY_{profile_id.upper()}") or None,
                    allow_hosted=spec.allow_hosted,
                    timeout_seconds=spec.timeout_seconds,
                    max_steps=spec.max_steps,
                    max_output_tokens=spec.max_output_tokens,
                    max_tool_chars=spec.max_tool_chars,
                    max_total_tool_chars=spec.max_total_tool_chars,
                    max_context_chars=spec.max_context_chars,
                    turn_timeout_seconds=spec.turn_timeout_seconds,
                    enable_thinking=spec.enable_thinking,
                )
                profiles.append(
                    ChatProfile(id=profile_id, label=spec.label or spec.model, config=config)
                )
                seen.add(profile_id)
            except ValidationError as exc:
                raise InvalidArgumentError(
                    f"invalid chat profile {profile_id!r}: {exc.errors(include_url=False)}"
                ) from exc

    for item in args.chat_profile:
        profile_id, sep, model = item.partition("=")
        if not sep or not profile_id or not model:
            raise InvalidArgumentError("--chat-profile must be in the form ID=MODEL")
        if profile_id in seen:
            raise InvalidArgumentError(f"duplicate chat profile id: {profile_id!r}")
        suffix = profile_id.upper()
        config = ChatConfig(
            base_url=environ.get(f"SCIENTIST_CHAT_PROFILE_{suffix}_ENDPOINT") or DEFAULT_ENDPOINT,
            model=model,
            api_key=environ.get(f"SCIENTIST_CHAT_API_KEY_{suffix}") or None,
            allow_hosted=_env_bool(environ.get(f"SCIENTIST_CHAT_PROFILE_{suffix}_ALLOW_HOSTED")),
        )
        profiles.append(ChatProfile(id=profile_id, label=model, config=config))
        seen.add(profile_id)
    return profiles


def _load_specs(path: str) -> list[NewExperiment]:
    from pydantic import ValidationError

    from .models import NewExperiment

    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise InvalidArgumentError(f"cannot read specs file {path!r}: {exc}") from exc
    if not isinstance(raw, list):
        raise InvalidArgumentError(f"specs file {path!r} must contain a JSON array")
    try:
        return [NewExperiment.model_validate(item) for item in raw]
    except ValidationError as exc:
        raise InvalidArgumentError(f"specs file {path!r} failed validation: {exc}") from exc


def _configured_paths(config: Path | None) -> dict[str, Path]:
    if config is None:
        config = Path.home() / ".config" / "scientist" / "repos.toml"
        if not config.exists():
            return {}
    config = config.expanduser()
    try:
        data = tomllib.loads(config.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise InvalidArgumentError(f"cannot read repository configuration {config}: {exc}") from exc
    entries = data.get("repositories")
    if not isinstance(entries, dict) or not entries:
        raise InvalidArgumentError("expected a non-empty [repositories] table")
    paths = {}
    for alias, value in entries.items():
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", alias):
            raise InvalidArgumentError(f"invalid repository alias {alias!r}")
        if not isinstance(value, str) or not value.strip():
            raise InvalidArgumentError(f"expected a path for {alias!r}")
        try:
            paths[alias] = (config.parent / Path(value).expanduser()).resolve()
        except (OSError, RuntimeError, ValueError) as exc:
            raise InvalidArgumentError(f"invalid path for repository {alias!r}") from exc
    return paths


def _serve_paths(args: argparse.Namespace) -> str | dict[str, Path]:
    if args.repo is not None:
        if args.repos is not None:
            raise InvalidArgumentError("choose either --repo or serve --repos")
        return args.repo
    return _configured_paths(args.repos) or "."


def _target(args: argparse.Namespace) -> tuple[str | Path, str | None]:
    name = args.repo
    if not name:
        if args.repos is not None:
            raise InvalidArgumentError("select a repository with --repo")
        return ".", None
    explicit = name.startswith("@")
    alias = name[1:] if explicit else name
    if explicit or re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", name):
        paths = _configured_paths(args.repos)
        if alias in paths:
            if not explicit and os.path.lexists(name):
                raise InvalidArgumentError(f"ambiguous repository: use @{name} or ./{name}")
            return paths[alias], alias
        if explicit or args.repos is not None:
            raise InvalidArgumentError(f"unknown repository alias {alias!r}")
    if args.repos is not None:
        raise InvalidArgumentError("--repos requires a configured alias")
    return name, None


def _base_url(args: argparse.Namespace) -> str:
    try:
        url = urlsplit(args.base_url)
        if (
            url.scheme not in {"http", "https"}
            or not url.hostname
            or url.username is not None
            or url.query
            or url.fragment
            or url.port == 0
            or any(c.isspace() for c in args.base_url)
        ):
            raise ValueError
    except ValueError as exc:
        raise InvalidArgumentError("expected an HTTP(S) Explorer base URL") from exc
    return args.base_url.rstrip("/")


def _link(args: argparse.Namespace, repo: ResearchRepository, alias: str | None) -> str:
    from .search import IMAGE_SUFFIXES, file_link

    base = _base_url(args)
    commit = repo.resolve_revision(args.id, commit=args.revision)
    if args.file is not None:
        if args.file.lower().endswith(IMAGE_SUFFIXES):
            if args.line is not None:
                raise InvalidArgumentError("image links cannot specify a line")
            repo.read_binary(args.id, args.file, commit=commit)
        else:
            content = repo.read_text(args.id, args.file, commit=commit, reader=True).content
            lines = content.count("\n") + int(bool(content) and not content.endswith("\n"))
            if args.line is not None and not 1 <= args.line <= lines:
                raise InvalidArgumentError("line outside the selected file")
        return base + file_link(args.id, commit, args.file, args.line, alias)
    if args.line is not None:
        raise InvalidArgumentError("--line requires --file")
    prefix = f"/repos/{alias}" if alias else ""
    return f"{base}{prefix}/experiments/{args.id}?commit={commit}"


def _selection(args: argparse.Namespace) -> None:
    if args.repo is not None or args.repos is not None:
        raise InvalidArgumentError("run scientist selection without repository flags")
    if not 1 <= args.port <= 65535:
        raise InvalidArgumentError("invalid Explorer port")
    client = HTTPConnection("127.0.0.1", args.port, timeout=10)
    try:
        client.request("GET", "/api/selection")
        response = client.getresponse()
        # Leave room for eight pinned excerpts alongside a full graph selection.
        limit = 4 * 1024 * 1024
        raw = response.read(limit + 1)
        if len(raw) > limit:
            raise InvalidArgumentError("Explorer selection exceeds 4 MiB; select fewer items")
        data = json.loads(raw)
        if response.status != 200:
            raise InvalidArgumentError(data["error"]["message"])
        if not isinstance(data["experiments"], list):
            raise ValueError
        print(json.dumps(data, indent=2))
    except (HTTPException, OSError, ValueError, KeyError, TypeError) as exc:
        raise InvalidArgumentError(f"cannot read Explorer selection on port {args.port}") from exc
    finally:
        client.close()


def main(argv: Sequence[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    # Only skip unrelated subparsers for known local client invocations. Argparse
    # still validates the entire original argument list, including the alias.
    command = argv
    if argv and argv[0] == "--repo":
        command = argv[2:]
    elif argv and argv[0].startswith("--repo="):
        command = argv[1:]
    client_only = bool(command and command[0] in {"explorer", "selection"})
    args = build_parser(client_only=client_only).parse_args(argv)
    try:
        if args.command == "explorer":
            _explorer(args)
            return 0
        if args.command == "selection":
            _selection(args)
            return 0
        if args.command == "serve":
            import uvicorn

            from .api import create_app

            chat_profiles = _chat_profiles_from_args(args)
            allowed = frozenset({"127.0.0.1", "localhost", "::1", args.host.lower()})
            app = create_app(
                _serve_paths(args),
                chat_profiles=chat_profiles or None,
                allowed_hosts=allowed,
                monitor_runs=args.monitor_runs,
            )  # raises early on an invalid repository
            uvicorn.run(app, host=args.host, port=args.port)
            return 0
        if args.command == "repos":
            if args.repo is not None:
                raise InvalidArgumentError("repos lists all aliases, omit --repo")
            print(json.dumps(_configured_paths(args.repos), default=str, indent=2))
            return 0
        from .models import NewExperiment
        from .repository import ResearchRepository

        path, alias = _target(args)
        # Replacement refs are local overlays; a worker fetches the original object.
        repo = ResearchRepository(path, use_replace_refs=args.command not in {"run", "runs"})
        if args.command == "link":
            print(_link(args, repo, alias))
        elif args.command == "search":
            from .search import search

            base = _base_url(args)
            result = search(repo, args.query, alias=alias, limit=args.limit)
            for hit in result["hits"]:
                hit["url"] = base + hit["url"]
            print(json.dumps(result, indent=2, ensure_ascii=False))
        elif args.command == "audit":
            from . import monitor
            from .audit import audit

            def read_runs():
                return monitor.RunCache().read(repo.path, None, [])

            report = audit(
                repo,
                alias,
                inactive_days=args.inactive_days,
                read_runs=read_runs if args.include_runs else None,
            )
            print(json.dumps(report, indent=2, ensure_ascii=False))
        elif args.command == "literature":
            from .literature import literature

            report = literature(repo, alias)
            if args.view == "audit":
                report["findings"] = [
                    ref
                    for paper in report.pop("papers")
                    for ref in paper["references"]
                    if ref["status"] != "explicit"
                ]
            print(json.dumps(report, indent=2, ensure_ascii=False))
        elif args.command == "graph":
            print(repo.get_graph().model_dump_json(indent=2))
        elif args.command == "create":
            experiment = repo.create_experiment(
                NewExperiment(
                    id=args.id,
                    title=args.title,
                    description=args.description,
                    status=args.status,
                    tags=args.tag,
                ),
                base=args.base,
            )
            print(experiment.model_dump_json(indent=2))
        elif args.command == "extend":
            experiment = repo.extend_experiment(
                args.parent,
                NewExperiment(
                    id=args.id,
                    title=args.title,
                    description=args.description,
                    status=args.status,
                    tags=args.tag,
                ),
                parent_commit=args.parent_commit,
            )
            print(experiment.model_dump_json(indent=2))
        elif args.command == "split":
            experiments = repo.split_experiment(
                args.parent, _load_specs(args.specs), parent_commit=args.parent_commit
            )
            print(json.dumps([e.model_dump(mode="json") for e in experiments], indent=2))
        elif args.command == "merge":
            experiment = repo.merge_experiments(
                args.parents,
                NewExperiment(
                    id=args.id,
                    title=args.title,
                    description=args.description,
                    status=args.status,
                    tags=args.tag,
                ),
                base_parent_id=args.base_parent,
            )
            print(experiment.model_dump_json(indent=2))
        elif args.command == "run":
            from . import runner

            result = runner.run_experiment(
                repo,
                args.id,
                host=args.host,
                run_id=args.run_id,
                revision=args.revision,
                config=args.config,
                profile=args.profile,
                remote=args.remote,
                executable=args.rex,
                dry_run=args.dry_run,
                expect_plan=args.expect_plan,
            )
            print(json.dumps(result, indent=2))
        elif args.command == "runs":
            from . import runner

            result = runner.list_runs(
                repo,
                args.id,
                revision=args.revision,
                remote=args.remote,
                executable=args.rex,
            )
            print(json.dumps(result, indent=2))
        else:  # pragma: no cover - argparse enforces the command set
            raise ScientistError(f"unknown command: {args.command}")
    except ScientistError as exc:
        print(f"error [{exc.code}]: {exc.message}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
