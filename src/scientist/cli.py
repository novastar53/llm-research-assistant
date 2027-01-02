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
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from . import session_cli
from .errors import InvalidArgumentError, ScientistError

if TYPE_CHECKING:
    from .models import Experiment, NewExperiment
    from .repository import ResearchRepository

MERGE_EPILOG = """\
This creates a new experiment that scientifically combines the parents:
the child records a "combines" edge to each parent at its captured tip and
inherits the tree of --base-parent unchanged. It does NOT merge code trees;
perform any ordinary Git merge (or port code selectively) inside the child
worktree afterwards, keeping the child's experiment.json manifest.
"""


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
    selection = sub.add_parser("selection", help="read the local Explorer selection as JSON")
    selection.add_argument("--port", type=int)
    selection.add_argument("--session")
    session_cli.add_commands(sub)
    if client_only:
        return parser

    workspace = sub.add_parser("workspace", help="manage local session worktrees")
    actions = workspace.add_subparsers(dest="action", required=True)
    cleanup = actions.add_parser("cleanup", help="preview or remove a closed session's worktree")
    cleanup.add_argument("--dry-run", action="store_true", help="inspect without removing anything")
    cleanup.add_argument("--session", help="full closed session ID for managed removal")
    cleanup.add_argument(
        "--include-unclaimed",
        action="store_true",
        help="include legacy linked worktrees in dry run",
    )
    cleanup.add_argument("--path", help="exact unclaimed worktree path from dry run")
    cleanup.add_argument("--token", help="reviewed unclaimed worktree preview token")
    cleanup.add_argument(
        "--confirm-unused",
        action="store_true",
        help="confirm no agent, editor or job needs the checkout",
    )
    inventory = actions.add_parser("list", help="list Git worktrees in the selected repository")
    inventory.add_argument(
        "--audit", action="store_true", help="check which existing worktrees can be reused"
    )
    actions.add_parser("branches", help="show experiment worktree availability")
    for action in ("create", "inspect"):
        cmd = actions.add_parser(action, help=f"{action} a research session's worktree")
        cmd.add_argument("--session", help="saved session ID (default: SCIENTIST_SESSION)")
        if action == "create":
            cmd.add_argument("--experiment", required=True, help="existing experiment to check out")
            cmd.add_argument("--revision", help="detach at this experiment's full commit SHA")

    from .audit import DEFAULT_INACTIVE_DAYS
    from .models import ExperimentStatus

    canvas = sub.add_parser("canvas", help="read selected graphs and external links as JSON")
    canvas.add_argument("aliases", nargs="+", help="configured repository aliases")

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

    for command in (p_create, p_extend, p_split, p_merge):
        command.add_argument(
            "--workspace",
            action="store_true",
            help="prepare a separate saved session and worktree per new branch",
        )

    for command in (p_create, p_extend, p_merge):
        command.add_argument(
            "--external-reference",
            action="append",
            default=[],
            help="one external reference JSON object (repeatable)",
        )
        command.add_argument("--status", choices=list(ExperimentStatus))
        command.add_argument("--tag", action="append", default=[], help="repeat for each tag")

    p_run = sub.add_parser("run", help="start a Git-pinned experiment with rex")
    p_run.add_argument("--host", help="SSH alias or local (optional for --requirements)")
    p_run.add_argument("--run-id", help="unique rex run ID for launch or preview")
    p_run.add_argument(
        "--config", type=Path, help="external rex TOML; default: committed remote.toml"
    )
    p_run.add_argument("--profile", help="rex configuration profile")
    mode = p_run.add_mutually_exclusive_group()
    mode.add_argument("--requirements", action="store_true", help="resolve hardware needs offline")
    mode.add_argument("--match", action="store_true", help="check the worker without deploying")
    mode.add_argument("--dry-run", action="store_true", help="print the resolved rex plan")
    p_run.add_argument("--expect-plan", help="require the plan_sha256 from a previous dry run")
    p_runs = sub.add_parser("runs", help="list rex runs verified for an experiment")
    for execution in (p_run, p_runs):
        execution.add_argument("id", help="experiment ID")
        execution.add_argument("--revision", help="full commit SHA")
        execution.add_argument("--remote", default="origin", help="Git remote for repo identity")
        execution.add_argument("--rex", help="rex executable path (or set SCIENTIST_REX)")

    pods = sub.add_parser("runpod", help="plan, approve and collect a rex run")
    actions = pods.add_subparsers(dest="action", required=True)
    costs = actions.add_parser("costs", help="report Runpod quotes and cached provider charges")
    costs.add_argument("--sync", action="store_true", help="refresh actuals from Runpod billing")
    costs.add_argument("--remote", default="origin")
    costs.add_argument("--run-id", help="restrict to one rental")
    orphans = actions.add_parser(
        "orphans", help="check for unreleased Scientist Pods across the account or --repo"
    )
    orphans.add_argument("--grace-minutes", type=int, default=15, help="startup grace (default 15)")
    orphans.add_argument("--check", action="store_true", help="exit 2 if attention is needed")
    orphans.add_argument("--no-ssh", action="store_true", help="skip live rex inspection")
    orphans.add_argument("--rex", help="trusted rex executable path")
    orphans.add_argument("--remote", default="origin", help="Git remote for --repo filtering")
    plan = actions.add_parser("plan", help="check workers before quoting paid capacity")
    sweep = sub.add_parser("sweep", help="run several rex profiles at one exact revision")
    batches = sweep.add_subparsers(dest="action", required=True)
    batch = batches.add_parser("plan", help="preview all profiles and the shared rental limit")
    batch.add_argument("--sweep-id", required=True)
    batch.add_argument("--profile", dest="profiles", action="append", required=True)
    batch.add_argument("--max-parallel", type=int, default=1)
    batch.add_argument("--budget-usd", required=True, help="maximum combined Runpod quote")
    for operation in ("start", "status"):
        command = batches.add_parser(operation)
        command.add_argument("sweep_id")
        command.add_argument("--rex")
        if operation == "start":
            command.add_argument("--approve", required=True, help="reviewed sweep plan_sha256")
            command.add_argument(
                "--wait-seconds", type=int, default=0, help="wait for free slots before returning"
            )
    for preview in (plan, batch):
        preview.add_argument("id", help="experiment ID")
        preview.add_argument("--revision", help="full experiment commit SHA")
        preview.add_argument("--remote", default="origin")
        preview.add_argument(
            "--worker", action="append", default=[], help="authorized alias, repeatable"
        )
        preview.add_argument(
            "--config", type=Path, help="external controller rex TOML pinned by digest"
        )
        preview.add_argument("--policy", type=Path, help="controller rental policy TOML")
        preview.add_argument("--project", help="cost group (defaults to rex project name)")
        preview.add_argument("--rex", help="rex executable path")
    plan.add_argument("--profile")
    plan.add_argument("--run-id", required=True)
    for action in ("start", "status", "collect", "release"):
        command = actions.add_parser(action)
        command.add_argument("run_id")
        if action == "start":
            command.add_argument(
                "--prepare-only",
                action="store_true",
                help="rent the reviewed Pod and pause before deployment (billable)",
            )
            command.add_argument("--approve", required=True, help="reviewed plan_sha256")
        elif action == "collect":
            command.add_argument("--destination", required=True, type=Path)
        elif action == "release":
            command.add_argument("--confirm-pod", required=True, help="exact Pod ID to terminate")
        command.add_argument("--rex", help="rex executable path")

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
    return parser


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


def _experiment_command(args: argparse.Namespace) -> int:
    from .models import NewExperiment
    from .repository import ResearchRepository

    if args.command == "split":
        specs = _load_specs(args.specs)
    else:
        try:
            specs = [
                NewExperiment(
                    id=args.id,
                    title=args.title,
                    description=args.description,
                    status=args.status,
                    tags=args.tag,
                    external_references=[json.loads(item) for item in args.external_reference],
                )
            ]
        except ValueError as exc:
            raise InvalidArgumentError(f"invalid experiment or external reference: {exc}") from exc

    if any(not spec.title.strip() for spec in specs):
        raise InvalidArgumentError("title must not be blank")

    def publish(repo: ResearchRepository) -> list[Experiment]:
        if args.command == "split":
            return repo.split_experiment(args.parent, specs, parent_commit=args.parent_commit)
        if args.command == "create":
            return [repo.create_experiment(specs[0], base=args.base)]
        if args.command == "extend":
            return [repo.extend_experiment(args.parent, specs[0], parent_commit=args.parent_commit)]
        return [repo.merge_experiments(args.parents, specs[0], base_parent_id=args.base_parent)]

    if args.workspace:
        from .experiment_workspaces import publish_with_workspaces

        source_id = session_cli.session_id(args)
        # An independent, explicit filesystem path also works if the optional
        # alias file is unavailable. Bound sessions still verify their mapping.
        needs_config = source_id or not args.repo or _alias_candidate(args.repo)
        paths = _configured_paths(args.repos) if needs_config else {}
        path, alias = _target(args, paths=paths)
        # Only infer an alias for an independent invocation with no explicit
        # target. An explicit path selects standalone Explorer mode.
        if args.repo is None and source_id is None:
            directory = Path(path).resolve()
            matches = [name for name, root in paths.items() if root == directory]
            if len(matches) > 1:
                raise InvalidArgumentError("Multiple aliases match. Specify --repo @ALIAS.")
            alias = matches[0] if matches else None
        rows = publish_with_workspaces(Path(path), alias, paths, source_id, specs, publish)
    else:
        path, _ = _target(args)
        rows = [e.model_dump(mode="json") for e in publish(ResearchRepository(path))]
    print(json.dumps(rows if args.command == "split" else rows[0], indent=2))
    if any("workspace_error" in row for row in rows):
        print(
            "Branches created. Some workspaces need attention. Inspect the reported sessions "
            "and Git worktrees before retrying checkout. Do not repeat branch creation.",
            file=sys.stderr,
        )
        return 1
    return 0


def _configured_paths(config: Path | None) -> dict[str, Path]:
    # An inherited mapping is a default for alias lookups only. Keeping it
    # separate from args.repos preserves checkout-relative and path commands.
    if config is None and "SCIENTIST_REPOS" in os.environ:
        config = Path(os.environ["SCIENTIST_REPOS"])
        if not config.is_absolute():
            raise InvalidArgumentError("SCIENTIST_REPOS must be an absolute path")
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
    if os.environ.get("SCIENTIST_OWNER_SESSION"):
        session_cli.check_owner_mapping(paths)
    return paths


def _serve_paths(args: argparse.Namespace) -> str | dict[str, Path]:
    if args.repo is not None:
        if args.repos is not None:
            raise InvalidArgumentError("choose either --repo or serve --repos")
        return args.repo
    return _configured_paths(args.repos) or "."


def _alias_candidate(name: str) -> bool:
    return name.startswith("@") or bool(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", name))


def _target(
    args: argparse.Namespace, *, paths: dict[str, Path] | None = None
) -> tuple[str | Path, str | None]:
    name = args.repo
    if not name:
        if args.repos is not None:
            raise InvalidArgumentError("select a repository with --repo")
        return ".", None
    explicit = name.startswith("@")
    alias = name[1:] if explicit else name
    if _alias_candidate(name):
        if paths is None:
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
    if args.repo is not None or (args.repos is not None and session_cli.session_id(args) is None):
        raise InvalidArgumentError("run scientist selection without repository flags")
    if session_cli.session_id(args) is not None:
        print(json.dumps(session_cli.named_read(args, selection_only=True), indent=2))
        return
    if args.port is None:
        args.port = 8000
    if not 1 <= args.port <= 65535:
        raise InvalidArgumentError("invalid Explorer port")
    client = HTTPConnection("127.0.0.1", args.port, timeout=10)
    try:
        client.request("GET", session_cli.scoped("/api/selection", args))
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


def main(argv: Sequence[str] | None = None, *, static_dir: Path | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    # Only skip unrelated subparsers for known local client invocations. Argparse
    # still validates the entire original argument list, including the alias.
    command = argv
    if argv and argv[0] == "--repo":
        command = argv[2:]
    elif argv and argv[0].startswith("--repo="):
        command = argv[1:]
    client_only = bool(command and command[0] in {"selection", "context", "session"})
    args = build_parser(client_only=client_only).parse_args(argv)
    previous = {}
    try:
        if args.command != "serve" and not (
            args.command == "session" and args.action in {"adopt", "detach"}
        ):
            from .agent_process import adopted_environment

            binding = adopted_environment()
            previous = {key: os.environ.get(key) for key in binding}
            os.environ.update(binding)
        if args.command in {"context", "session"}:
            session_cli.run(args)
            return 0
        if args.command == "workspace":
            from .workspaces import workspace_command

            print(json.dumps(workspace_command(args), indent=2))
            return 0
        if args.command == "selection":
            _selection(args)
            return 0
        if args.command == "serve":
            import uvicorn

            from .api import create_app

            allowed = frozenset({"127.0.0.1", "localhost", "::1", args.host.lower()})
            app = create_app(
                _serve_paths(args),
                allowed_hosts=allowed,
                static_dir=static_dir,
                monitor_runs=args.monitor_runs,
            )  # raises early on an invalid repository
            uvicorn.run(app, host=args.host, port=args.port)
            return 0
        if args.command == "repos":
            if args.repo is not None:
                raise InvalidArgumentError("repos lists all aliases, omit --repo")
            print(json.dumps(_configured_paths(args.repos), default=str, indent=2))
            return 0
        from .repository import ResearchRepository

        if args.command == "canvas":
            from .canvas import canvas, check_aliases

            if args.repo is not None:
                raise InvalidArgumentError("canvas takes configured aliases, omit --repo")
            paths = _configured_paths(args.repos)
            check_aliases(args.aliases, paths)
            selected = {key: ResearchRepository(paths[key]) for key in args.aliases}
            print(json.dumps(canvas(selected, args.aliases), indent=2, ensure_ascii=False))
            return 0

        if args.command in {"create", "extend", "split", "merge"}:
            return _experiment_command(args)

        path, alias = _target(args)
        if args.command in {"runpod", "sweep"}:
            from .runpod import execute

            report = execute(path, args)
            print(json.dumps(report, indent=2))
            if args.action == "orphans" and args.check and report["attention_count"]:
                return 2
            return 0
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
                requirements=args.requirements,
                match=args.match,
            )
            print(json.dumps(result, indent=2))
            if args.match and not result["rex"]["hardware"]["passed"]:
                return 2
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
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    return 0


if __name__ == "__main__":
    sys.exit(main())
