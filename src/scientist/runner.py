"""Optional adapter for the rex controller's command-line interface."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from urllib.parse import unquote, urlsplit

from .errors import InvalidArgumentError, NotFoundError, ScientistError
from .models import HEX_PATTERN, ID_PATTERN
from .repository import ResearchRepository

RESOURCE_VERSION = "0.2.0"
REX_REVISIONS = {
    "0.1.0": "91c7bbd23e6d62a22911398701ed000177127829",
    RESOURCE_VERSION: "8f2d16ee3016d424cc691642f61b9ced82a0a551",
}


class RunnerError(ScientistError):
    code = "runner_error"


class RunnerUnavailableError(RunnerError):
    code = "runner_unavailable"


class RunnerCompatibilityError(RunnerError):
    code = "runner_incompatible"


def _executable(executable: str | None, *, resources: bool = False) -> str:
    name = executable or os.environ.get("SCIENTIST_REX") or "rex"
    resolved = shutil.which(os.path.expanduser(name))
    if resolved is None:
        raise RunnerUnavailableError(
            "rex executable unavailable; install rex v0.1.0 or v0.2.0, or set --rex / SCIENTIST_REX"
        )
    message = (
        "resource queries require the pinned rex v0.2.0 build (see docs/rex.md)"
        if resources
        else "unsupported rex executable; install a supported rex build (see docs/rex.md)"
    )
    try:
        version = _invoke(resolved, "--version", timeout=5).strip()
    except RunnerUnavailableError:
        raise
    except (RunnerError, subprocess.TimeoutExpired) as exc:
        raise RunnerCompatibilityError(message) from exc
    supported = (RESOURCE_VERSION,) if resources else REX_REVISIONS
    if version not in {f"rex {value}".encode() for value in supported}:
        raise RunnerCompatibilityError(message)
    return resolved


def _invoke(executable: str, *args: str, timeout: float | None = None) -> bytes:
    try:
        process = subprocess.run(
            [executable, *args], capture_output=True, check=False, timeout=timeout
        )
    except OSError as exc:
        raise RunnerUnavailableError(f"cannot run rex: {exc}") from exc
    if process.returncode and not (
        args[0] == "match" and process.returncode == 2 and process.stdout
    ):
        detail = process.stderr.decode("utf-8", errors="replace").strip()
        raise RunnerError(detail or f"rex {args[0]} exited with status {process.returncode}")
    return process.stdout


def _rex(executable: str, *args: str) -> Any:
    output = _invoke(executable, *args)
    try:
        return json.loads(output)
    except (UnicodeError, ValueError) as exc:
        raise RunnerError(f"rex {args[0]} returned invalid JSON") from exc


def _github_identity(path: str) -> str | None:
    slug = path.removeprefix("/").removesuffix("/").removesuffix(".git")
    if re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+", slug) and slug.split("/")[1] not in {
        ".",
        "..",
    }:
        return f"github.com/{slug.lower()}"
    return None


def _repository_identity(url: str) -> str:
    """Compare GitHub clone URLs while preserving other servers' transport and path."""
    invalid = "expected a credential-free HTTPS, SSH, or absolute file:// Git URL"
    if url != url.lstrip() or any(ord(char) < 32 or ord(char) == 127 for char in url):
        raise InvalidArgumentError(invalid)
    if url.startswith("/"):
        url = Path(url).as_uri()
    scp = re.fullmatch(r"git@([A-Za-z0-9.-]+):([A-Za-z0-9_./-]+)", url)
    if scp:
        host, path = scp[1].lower(), scp[2]
        if host == "github.com" and (identity := _github_identity(path)):
            return identity
        if not path.startswith("/"):
            return f"git@{host}:{path}"
        return f"ssh://git@{host}{path}"
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError as exc:
        raise InvalidArgumentError(invalid) from exc
    if "?" in url or "#" in url or parsed.password is not None:
        raise InvalidArgumentError(invalid)
    if parsed.scheme == "file" and not parsed.netloc:
        try:
            path = Path(unquote(parsed.path, errors="strict"))
        except UnicodeError as exc:
            raise InvalidArgumentError(invalid) from exc
        if path.is_absolute() and ".." not in path.parts and "\x00" not in str(path):
            return path.as_uri()
        raise InvalidArgumentError(invalid)

    host = parsed.hostname
    if (
        parsed.scheme not in {"https", "ssh"}
        or not host
        or not parsed.path.strip("/")
        or parsed.username == ""
        or (parsed.scheme == "https" and parsed.username is not None)
    ):
        raise InvalidArgumentError(invalid)
    github_route = (parsed.scheme == "https" and port in {None, 443}) or (
        parsed.scheme == "ssh" and port in {None, 22} and parsed.username == "git"
    )
    if host == "github.com" and github_route and (identity := _github_identity(parsed.path)):
        return identity
    authority = f"[{host}]" if ":" in host else host
    if parsed.username is not None:
        authority = f"{parsed.username}@{authority}"
    if port is not None:
        authority = f"{authority}:{port}"
    return f"{parsed.scheme}://{authority}{parsed.path}"


def _known_repository(url: Any) -> str | None:
    if isinstance(url, str):
        try:
            return _repository_identity(url)
        except InvalidArgumentError:
            pass
    return None


def _validate_runner(metadata: Any, *, resources: bool = False) -> None:
    version = metadata.get("version") if isinstance(metadata, dict) else None
    if (
        not isinstance(version, str)
        or version not in REX_REVISIONS
        or (resources and version != RESOURCE_VERSION)
        or "source_revision" not in metadata
        or metadata["source_revision"] not in (None, REX_REVISIONS[version])
    ):
        raise RunnerCompatibilityError("rex did not report a supported pinned version and revision")


def _validate_project(project: Any, identity: str, remote: str, commit: str, branch: str) -> None:
    if not isinstance(project, dict) or _known_repository(project.get("repository")) != identity:
        raise InvalidArgumentError(
            f"execution config repository differs from Git remote {remote!r}"
        )
    if project.get("ref") not in (None, commit, branch, f"refs/heads/{branch}"):
        raise InvalidArgumentError(
            "execution config project.ref differs from the selected experiment and revision; "
            "omit it or set the exact commit SHA"
        )


def _resource_query(
    executable: str,
    snapshot: Path,
    host: str | None,
    profile: str | None,
    match: bool,
    provenance: dict[str, str],
    remote: str,
) -> dict[str, Any]:
    args = ["--config", str(snapshot), "--json"]
    if host is not None:
        args.extend(["--host", host])
    if profile is not None:
        args.extend(["--profile", profile])
    # Resolve locally and check the pinned project before contacting any worker.
    plan = _rex(executable, "requirements", *args)
    if (
        not isinstance(plan, dict)
        or plan.get("action") != "requirements"
        or plan.get("host") != host
        or plan.get("profile") != profile
        or not isinstance(plan.get("resources"), dict)
    ):
        raise RunnerCompatibilityError("rex returned an incompatible requirements response")
    _validate_runner(plan.get("runner"), resources=True)
    _validate_project(
        plan.get("project"),
        provenance["repository"],
        remote,
        provenance["source_commit"],
        provenance["branch"],
    )
    if not match:
        return plan
    result = _rex(executable, "match", *args)
    if (
        not isinstance(result, dict)
        or result.get("action") != "match"
        or not isinstance(result.get("hardware"), dict)
        or type(result["hardware"].get("passed")) is not bool
        or any(result.get(k) != v for k, v in plan.items() if k != "action")
    ):
        raise RunnerCompatibilityError("rex match differs from the resolved requirements")
    return result


def run_experiment(
    repo: ResearchRepository,
    experiment_id: str,
    *,
    host: str | None,
    run_id: str | None,
    revision: str | None,
    config: Path | None,
    profile: str | None,
    remote: str,
    executable: str | None,
    dry_run: bool,
    expect_plan: str | None = None,
    requirements: bool = False,
    match: bool = False,
) -> dict[str, Any]:
    query = requirements or match
    if query and (
        run_id is not None or expect_plan is not None or dry_run or (match and requirements)
    ):
        raise InvalidArgumentError("resource queries cannot be combined with launch options")
    if not requirements and not host:
        raise InvalidArgumentError("--host is required for matching and launching")
    if not query and not run_id:
        raise InvalidArgumentError("--run-id is required for launch or preview")
    if expect_plan is not None and not re.fullmatch(r"[0-9a-f]{64}", expect_plan):
        raise InvalidArgumentError("--expect-plan requires the dry run's plan_sha256 value")
    executable = _executable(executable, resources=query)
    experiment = repo.get_experiment(experiment_id)
    commit = (
        experiment.commit
        if revision is None
        else repo.resolve_revision(experiment_id, commit=revision)
    )
    if len(commit) != 40:
        raise InvalidArgumentError("rex requires a SHA-1 Git repository")
    identity = _repository_identity(repo.remote_url(remote))
    provenance = {
        "experiment_id": experiment_id,
        "branch": experiment.branch,
        "source_commit": commit,
        "repository": identity,
    }
    if config is None:
        source = f"{commit}:remote.toml"
        try:
            contents = repo.read_text(experiment_id, "remote.toml", commit=commit).content.encode()
        except NotFoundError as exc:
            raise InvalidArgumentError(
                f"{source} is missing; supply --config for this run"
            ) from exc
    else:
        config = config.expanduser().resolve()
        source = str(config)
        try:
            contents = config.read_bytes()
        except OSError as exc:
            raise InvalidArgumentError(f"cannot read execution config at {source}: {exc}") from exc

    # Snapshot the file once so the live launch uses the bytes checked by the rex dry run.
    with TemporaryDirectory(prefix="scientist-rex-") as directory:
        snapshot = Path(directory) / "remote.toml"
        snapshot.write_bytes(contents)
        if query:
            return {
                **provenance,
                "config_source": source,
                "profile": profile,
                "rex": _resource_query(
                    executable, snapshot, host, profile, match, provenance, remote
                ),
            }
        assert host is not None and run_id is not None
        args = [
            "start",
            "--host",
            host,
            "--config",
            str(snapshot),
            "--run-id",
            run_id,
            "--ref",
            commit,
            "--json",
        ]
        if profile is not None:
            args.extend(["--profile", profile])
        for key, value in provenance.items():
            args.extend(
                ["--set", f"provenance.scientist.{key}={json.dumps(value, ensure_ascii=False)}"]
            )
        plan = _rex(executable, *args, "--dry-run")
        try:
            request = plan["request"]
            project = request["config"]["project"]
            pinned = plan["dry_run"] is True and request["ref"] == request["commit"] == commit
            recorded = request["config"]["provenance"]["scientist"]
            target = plan["target"]
            runner_metadata = request["runner"]
            target_matches = (
                plan["action"] == "start"
                and target["host"] == request["host"] == host
                and target["run_id"] == run_id
            )
        except (KeyError, TypeError) as exc:
            raise RunnerCompatibilityError("rex returned an incompatible start plan") from exc
        _validate_runner(runner_metadata)
        if (
            not pinned
            or not target_matches
            or not isinstance(recorded, dict)
            or any(recorded.get(key) != value for key, value in provenance.items())
        ):
            raise RunnerError("rex did not retain the selected target, commit, and provenance")
        _validate_project(project, identity, remote, commit, experiment.branch)
        # The rex plan contains the effective config, source pin, target, and runner metadata.
        encoded = json.dumps([profile, plan], sort_keys=True, separators=(",", ":"))
        plan_sha256 = hashlib.sha256(encoded.encode()).hexdigest()
        if expect_plan is not None and expect_plan != plan_sha256:
            raise InvalidArgumentError(
                "execution plan changed; review a new --dry-run before launch"
            )
        if dry_run:
            result = plan
        else:
            try:
                result = _rex(executable, *args)
            except RunnerError as exc:
                if "Git operation failed" not in str(exc):
                    raise
                raise RunnerError(
                    f"{exc} Verify that {commit} is published and fetchable by {host!r}."
                ) from exc
    return {
        **provenance,
        "config_source": source,
        "profile": profile,
        "plan_sha256": plan_sha256,
        "rex": result,
    }


def run_candidates(entries: Any, identity: str) -> dict[str, dict[str, Any]]:
    """Deduplicate the local registry and exclude other origins before contacting workers."""
    if not isinstance(entries, list) or any(not isinstance(entry, dict) for entry in entries):
        raise RunnerError("rex returned an incompatible run listing; check docs/rex.md")
    candidates = {}
    for entry in entries:
        if _known_repository(entry.get("repository")) != identity:
            continue
        run_id = entry.get("run_id")
        if not isinstance(run_id, str):
            raise RunnerError("rex returned a registry entry without a run ID")
        candidates[run_id] = entry
    return candidates


def run_summary(result: Any, run_id: str, identity: str) -> dict[str, Any] | None:
    """Match the worker manifest. Callers must also verify the source pin in local Git."""
    try:
        manifest, status = result["manifest"], result["status"]
        provenance = manifest["configuration"]["provenance"]
        if not isinstance(manifest, dict) or not isinstance(status, dict):
            raise RunnerError("rex returned an incompatible run inspection")
    except (KeyError, TypeError) as exc:
        raise RunnerError("rex returned an incompatible run inspection") from exc
    # rex merges workload data into top-level provenance on completion.
    link = provenance.get("scientist") if isinstance(provenance, dict) else None
    if not isinstance(link, dict):
        return None
    linked_id = link.get("experiment_id")
    commit = manifest.get("resolved_commit")
    if (
        not isinstance(linked_id, str)
        or not ID_PATTERN.fullmatch(linked_id)
        or not isinstance(commit, str)
        or not HEX_PATTERN.fullmatch(commit)
        or manifest.get("run_id") != run_id
        or _known_repository(manifest.get("repository")) != identity
        or link.get("repository") != identity
        or link.get("branch") != f"experiments/{linked_id}"
        or link.get("source_commit") != commit
    ):
        return None
    return {
        "experiment_id": linked_id,
        "run_id": run_id,
        "source_commit": commit,
        "host": manifest.get("host"),
        "state": status.get("state", "unknown"),
        "start_at": manifest.get("start_at"),
        "finish_at": manifest.get("finish_at"),
        "exit_status": manifest.get("exit_status"),
    }


def list_runs(
    repo: ResearchRepository,
    experiment_id: str | None,
    *,
    revision: str | None,
    remote: str,
    executable: str | None,
    query: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    executable = _executable(executable)
    query = query or _rex
    if experiment_id is None:
        if revision is not None:
            raise InvalidArgumentError("A revision requires an experiment")
        branches = {node.manifest.id: node.branch for node in repo.list_experiments()}
    else:
        branches = {experiment_id: repo.get_experiment(experiment_id).branch}
        if revision is not None:
            repo.resolve_revision(experiment_id, commit=revision)
    identity = _repository_identity(repo.remote_url(remote))
    entries = query(executable, "list", "--json")
    candidates = run_candidates(entries, identity)

    def inspect(run_id: str) -> dict[str, Any] | None:
        try:
            result = query(executable, "inspect", "--json", "--", run_id)
            row = run_summary(result, run_id, identity)
        except RunnerError as exc:
            return {
                "run_id": run_id,
                "host": candidates[run_id].get("host"),
                "state": "unknown",
                "reason": str(exc),
            }
        if row is None or row["experiment_id"] not in branches:
            return None
        if revision is not None and revision != row["source_commit"]:
            return None
        try:
            repo.resolve_revision(row["experiment_id"], commit=row["source_commit"])
        except InvalidArgumentError:
            return None
        if experiment_id is not None:
            del row["experiment_id"]
        return row

    # Bound simultaneous dashboard checks. Only keep summaries, never full manifests.
    if experiment_id is None:
        with ThreadPoolExecutor(max_workers=4) as pool:
            inspections = pool.map(inspect, candidates)
    else:
        inspections = map(inspect, candidates)
    runs = []
    unverified = []
    for record in inspections:
        if record is None:
            continue
        if "source_commit" in record:
            runs.append(record)
        else:
            unverified.append(record)
    return {
        "experiment_id": experiment_id,
        "branch": branches[experiment_id] if experiment_id is not None else None,
        "repository": identity,
        "revision": revision,
        "runs": runs,
        "unverified": unverified,
    }
