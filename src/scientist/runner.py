"""Optional adapter for the rex v0.1.0 controller's command-line interface."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from urllib.parse import unquote, urlsplit

from .errors import InvalidArgumentError, NotFoundError, ScientistError
from .repository import ResearchRepository


class RunnerError(ScientistError):
    code = "runner_error"


class RunnerUnavailableError(RunnerError):
    code = "runner_unavailable"


def _executable(executable: str | None) -> str:
    name = executable or os.environ.get("SCIENTIST_REX") or "rex"
    resolved = shutil.which(os.path.expanduser(name))
    if resolved is None:
        raise RunnerUnavailableError(
            "rex executable unavailable; install rex v0.1.0 or set --rex / SCIENTIST_REX"
        )
    return resolved


def _rex(executable: str, *args: str) -> Any:
    try:
        process = subprocess.run([executable, *args], capture_output=True, check=False)
    except OSError as exc:
        raise RunnerUnavailableError(f"cannot run rex: {exc}") from exc
    if process.returncode:
        detail = process.stderr.decode("utf-8", errors="replace").strip()
        raise RunnerError(detail or f"rex {args[0]} exited with status {process.returncode}")
    try:
        return json.loads(process.stdout)
    except (UnicodeError, ValueError) as exc:
        raise RunnerError(f"rex {args[0]} returned invalid JSON") from exc


def _repository_identity(url: str) -> str:
    """Normalize Git URL spellings without assuming that SSH aliases are DNS names."""
    if url.startswith("/"):
        url = Path(url).as_uri()
    scp = re.fullmatch(r"git@([A-Za-z0-9.-]+):(/?[A-Za-z0-9_./-]+)", url)
    if scp:
        url = f"ssh://git@{scp[1]}/{scp[2].lstrip('/')}"
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError as exc:
        raise InvalidArgumentError("invalid Git repository URL") from exc
    if parsed.scheme == "file" and not parsed.netloc and not (parsed.query or parsed.fragment):
        path = Path(unquote(parsed.path))
        if path.is_absolute():
            return Path(os.path.normpath(path)).as_uri()
    if (
        parsed.scheme in {"https", "ssh"}
        and parsed.hostname
        and parsed.path.strip("/")
        and parsed.password is None
        and not (parsed.query or parsed.fragment)
        and (parsed.scheme == "ssh" or parsed.username is None)
    ):
        host = parsed.hostname
        authority = f"[{host}]" if ":" in host else host
        path = parsed.path.strip("/").removesuffix(".git")
        if host in {"github.com", "www.github.com"} and port in {None, 22, 443}:
            path = path.lower()
        if parsed.scheme == "ssh" and parsed.username not in {None, "git"}:
            authority = f"{parsed.username}@{authority}"
        default_port = 22 if parsed.scheme == "ssh" else 443
        if port is not None and port != default_port:
            authority = f"{parsed.scheme}://{authority}:{port}"
        return f"{authority}/{path}"
    raise InvalidArgumentError("expected a credential-free HTTPS, SSH, or absolute file:// Git URL")


def _known_repository(url: Any) -> str | None:
    if isinstance(url, str):
        try:
            return _repository_identity(url)
        except InvalidArgumentError:
            pass
    return None


def run_experiment(
    repo: ResearchRepository,
    experiment_id: str,
    *,
    host: str,
    run_id: str,
    revision: str | None,
    config: Path | None,
    profile: str | None,
    remote: str,
    executable: str | None,
    dry_run: bool,
) -> dict[str, Any]:
    executable = _executable(executable)
    experiment = repo.get_experiment(experiment_id)
    commit = (
        experiment.commit
        if revision is None
        else repo.resolve_revision(experiment_id, commit=revision)
    )
    if len(commit) != 40:
        raise InvalidArgumentError("rex v0.1.0 requires a SHA-1 Git repository")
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
        except (KeyError, TypeError) as exc:
            raise RunnerError("rex returned an incompatible start plan; use rex v0.1.0") from exc
        if (
            not pinned
            or not isinstance(recorded, dict)
            or any(recorded.get(key) != value for key, value in provenance.items())
        ):
            raise RunnerError("rex did not retain the selected commit and Scientist provenance")
        if (
            not isinstance(project, dict)
            or _known_repository(project.get("repository")) != identity
        ):
            raise InvalidArgumentError(
                f"execution config repository differs from Git remote {remote!r}"
            )
        configured_ref = project.get("ref")
        valid_refs = {None, commit}
        if commit == experiment.commit:
            valid_refs.update({experiment.branch, f"refs/heads/{experiment.branch}"})
        if configured_ref not in valid_refs:
            raise InvalidArgumentError(
                "execution config project.ref differs from the selected revision; "
                "omit it or set the exact commit SHA"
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
    return {**provenance, "config_source": source, "profile": profile, "rex": result}


def list_runs(
    repo: ResearchRepository,
    experiment_id: str,
    *,
    revision: str | None,
    remote: str,
    executable: str | None,
) -> dict[str, Any]:
    executable = _executable(executable)
    experiment = repo.get_experiment(experiment_id)
    if revision is not None:
        repo.resolve_revision(experiment_id, commit=revision)
    identity = _repository_identity(repo.remote_url(remote))
    entries = _rex(executable, "list", "--json")
    if not isinstance(entries, list) or any(not isinstance(entry, dict) for entry in entries):
        raise RunnerError("rex returned an incompatible run listing; use rex v0.1.0")
    runs = []
    unverified = []
    for entry in entries:
        if _known_repository(entry.get("repository")) != identity:
            continue
        run_id = entry.get("run_id")
        if not isinstance(run_id, str):
            raise RunnerError("rex returned a registry entry without a run ID")
        try:
            result = _rex(executable, "inspect", "--json", "--", run_id)
            manifest, status = result["manifest"], result["status"]
            provenance = manifest["configuration"]["provenance"]
            if not isinstance(manifest, dict) or not isinstance(status, dict):
                raise RunnerError("rex returned an incompatible run inspection")
        except (KeyError, TypeError, RunnerError) as exc:
            unverified.append(
                {
                    "run_id": run_id,
                    "host": entry.get("host"),
                    "state": "unknown",
                    "reason": str(exc),
                }
            )
            continue
        # rex merges workload data into top-level provenance on completion.
        link = provenance.get("scientist") if isinstance(provenance, dict) else None
        commit = manifest.get("resolved_commit")
        if (
            not isinstance(link, dict)
            or not isinstance(commit, str)
            or (revision is not None and revision != commit)
            or manifest.get("run_id") != run_id
            or _known_repository(manifest.get("repository")) != identity
            or link.get("repository") != identity
            or link.get("experiment_id") != experiment_id
            or link.get("branch") != experiment.branch
            or link.get("source_commit") != commit
        ):
            continue
        try:
            repo.resolve_revision(experiment_id, commit=commit)
        except InvalidArgumentError:
            continue
        runs.append(
            {
                "run_id": run_id,
                "source_commit": commit,
                "host": manifest.get("host"),
                "state": status.get("state", "unknown"),
                "start_at": manifest.get("start_at"),
                "finish_at": manifest.get("finish_at"),
                "exit_status": manifest.get("exit_status"),
            }
        )
    return {
        "experiment_id": experiment_id,
        "branch": experiment.branch,
        "repository": identity,
        "revision": revision,
        "runs": runs,
        "unverified": unverified,
    }
