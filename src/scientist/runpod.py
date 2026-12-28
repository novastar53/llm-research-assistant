"""Approval-bound Pod lifecycle. Git owns experiments and rex owns run state."""

import fcntl
import hashlib
import json
import os
import re
import secrets
import subprocess
import tempfile
import time
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from . import runner
from . import runpod_ssh as ssh
from .errors import ScientistError
from .repository import ResearchRepository
from .runpod_api import Client, RunpodError, quote, read_policy, require

TERMINAL = {"completed", "failed", "interrupted"}


def digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, allow_nan=False).encode()).hexdigest()


def _save(path, state, **updates):
    state.update(updates)
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as tmp:
        json.dump(state, tmp, allow_nan=False)
        tmp.flush()
        os.fsync(tmp.fileno())
    os.replace(tmp.name, path)


def _account(api):
    owner = api.request("/account")["id"]
    require(isinstance(owner, str) and owner, "Missing Runpod account")
    return owner


def _run(repo, binary, plan, **options):
    config = None
    if "controller_config" in plan:
        config = Path(plan["controller_config"])
        require(
            config.resolve() == config
            and config.is_file()
            and hashlib.sha256(config.read_bytes()).hexdigest() == plan["controller_sha256"],
            "Controller config changed. Review a new plan",
        )
    return runner.run_experiment(
        repo,
        plan["experiment_id"],
        host=plan["host"],
        run_id=None if options.get("match") or options.get("requirements") else plan["run_id"],
        revision=plan["source_commit"],
        config=config,
        profile=plan["profile"],
        remote=plan["remote"],
        executable=binary,
        dry_run=options.pop("dry_run", False),
        **options,
    )


def _available(binary, run_id):
    require(
        all(entry["run_id"] != run_id for entry in runner._rex(binary, "list", "--json")),
        "Run ID already registered with rex",
    )


def _match(repo, binary, plan):
    return _run(repo, binary, plan, match=True)["rex"]["hardware"]["passed"]


def preview_plan(repo, args, api):
    binary = runner._executable(args.rex, resources=True)
    _available(binary, args.run_id)
    pin = repo.get_experiment(args.id).commit if not args.revision else args.revision
    plan = dict(
        experiment_id=args.id,
        source_commit=pin,
        profile=args.profile,
        remote=args.remote,
        run_id=args.run_id,
        workers_checked=[],
        rex_binary=binary,
    )
    if args.config is not None:
        config = args.config.expanduser().resolve()
        require(
            config.is_file() and not config.is_relative_to(repo.path.resolve()),
            "Supply a controller config file outside the repository",
        )
        plan["controller_config"] = str(config)
        plan["controller_sha256"] = hashlib.sha256(config.read_bytes()).hexdigest()
    offers = []
    for worker in args.worker:
        require(
            re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", worker),
            "Use an authorized SSH alias or local",
        )
        plan["host"] = worker
        passed = _match(repo, binary, plan)
        plan["workers_checked"].append({"host": worker, "passed": passed})
        if passed:
            break
    else:
        require(args.policy, "No compatible worker. Supply --policy to request a rental quote")
        policy_path = args.policy.expanduser().resolve()
        require(not policy_path.is_relative_to(repo.path.resolve()), "Keep policy outside the repo")
        policy = read_policy(policy_path)
        private, public = ssh.identity(policy)
        plan["host"] = "scientist-" + secrets.token_hex(10)
        needs = _run(repo, binary, plan, requirements=True)["rex"]
        require(
            not needs["project"]["repository"].startswith(("file:", "/")),
            "Pods require a network Git remote",
        )
        require(needs["required_gpu_count"] > 0, "CPU-only jobs cannot rent GPUs")
        account = _account(api)
        offers = quote(api, policy, needs)
        now = int(time.time())
        stop_at = datetime.fromtimestamp(now + 60 * policy.minutes, UTC).isoformat()
        plan["rental"] = {
            "account": account,
            "policy": str(policy_path),
            "max_hourly_usd": policy.max_hourly_usd,
            "minutes": policy.minutes,
            "policy_sha256": digest(policy.model_dump()),
            "identity": private,
            "public_key_sha256": digest(public),
            "offer": offers[0],
            "expires": min(now + 600, now + policy.minutes * 60 - 60),
            "pod": {
                "name": plan["host"],
                "cloud": "SECURE",
                "image": policy.image,
                "dataCenterIds": [policy.data_center],
                "disk": policy.disk_gb,
                "mounts": {"persistent": {"size": policy.volume_gb, "path": "/workspace"}},
                "gpu": offers[0]["gpu"],
                "ports": ["22/tcp"],
                "startSsh": True,
                "stopAt": stop_at,
            },
            "cleanup": "Stop at deadline. Persistent storage billed until explicit release.",
        }
    preview = _run(repo, binary, plan, dry_run=True)
    request = preview["rex"]["request"]
    root = preview["rex"]["target"]["root"]
    if offers:
        require(
            re.fullmatch(r"/workspace/[A-Za-z0-9_-]+", root),
            "Set remote.root to /workspace/rex or another direct child of /workspace",
        )
    group = args.project or request["config"]["project"]["name"]
    require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,78}", group), "Invalid project name")
    plan.update(
        project=group,
        repository=preview["repository"],
        rex_plan_sha256=preview["plan_sha256"],
        root=root,
        config_sha256=digest(request["config"]),
    )
    return {"plan": plan, "plan_sha256": digest(plan), "offers": offers, "dry_run": preview["rex"]}


def _check_published(project, commit):
    with tempfile.TemporaryDirectory() as tmp:
        for args in (
            ["init", "--bare"],
            [
                "fetch",
                "--no-tags",
                "--depth=1",
                "--filter=tree:0",
                "--",
                project["repository"],
                commit,
            ],
        ):
            result = subprocess.run(
                ["git", *args],
                cwd=tmp,
                capture_output=True,
                timeout=90,
                env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
            )
            require(result.returncode == 0, "Publish the exact commit to a fetchable Git remote")


def _pod(api, state, *, missing_ok=False):
    rental = state["plan"]["rental"]
    require(_account(api) == rental["account"], "Wrong Runpod account")
    pod_id = state["pod_id"]
    require(re.fullmatch(r"[A-Za-z0-9_-]+", pod_id), "Invalid Pod ID")
    pod = api.request("/pods/" + pod_id, missing_ok=missing_ok)
    if pod is not None:
        _verify_pod(state, pod)
    return pod


def _verify_pod(state, pod):
    rental = state["plan"]["rental"]
    pod_id = state["pod_id"]
    expected = rental["pod"]
    require(
        pod["id"] == pod_id
        and pod["createdAt"] == state["created_at"]
        and all(pod[k] == expected[k] for k in ("name", "image", "disk", "cloud"))
        and pod["dataCenterId"] == expected["dataCenterIds"][0]
        and all(pod["gpu"][k] == expected["gpu"][k] for k in ("count", "id"))
        and pod["mounts"]["persistent"] == expected["mounts"]["persistent"],
        "Pod identity or configuration changed",
    )


def _allocate(repo, binary, api, path, state, preview):
    plan = state["plan"]
    rental = plan["rental"]
    policy = read_policy(Path(rental["policy"]))
    require(digest(policy.model_dump()) == rental["policy_sha256"], "Rental policy changed")
    private, public = ssh.identity(policy)
    require(
        private == rental["identity"] and digest(public) == rental["public_key_sha256"],
        "SSH identity changed",
    )
    require(time.time() < rental["expires"], "Rental approval expired")
    require(_account(api) == rental["account"], "Wrong Runpod account")
    runner._rex(binary, "doctor")
    ssh.check_include(plan["host"], private)
    _check_published(preview["rex"]["request"]["config"]["project"], plan["source_commit"])
    for worker in plan["workers_checked"]:
        require(
            not _match(repo, binary, {**plan, "host": worker["host"]}),
            "An existing worker now matches. Review a new plan",
        )
    needs = _run(repo, binary, plan, requirements=True)["rex"]
    require(rental["offer"] in quote(api, policy, needs), "Selected offer changed or unavailable")
    require(time.time() < rental["expires"], "Rental approval expired")
    _save(path, state, phase="creating")
    created = api.request(
        "/pods",
        method="POST",
        key=digest(plan),
        body={**rental["pod"], "env": {"PUBLIC_KEY": public}},
    )
    pod_id = created["id"]
    require(re.fullmatch(r"[A-Za-z0-9_-]+", pod_id), "Invalid Pod ID")
    _save(path, state, phase="allocated", pod_id=pod_id, created_at=created["createdAt"])


def _ready(api, state):
    plan = state["plan"]
    rental = plan["rental"]
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        pod = _pod(api, state)
        require(
            pod["status"] in ("PROVISIONING", "STARTING", "RUNNING"),
            "Pod is not starting or running",
        )
        _check_terms(pod, rental)
        if (
            pod["status"] == "RUNNING"
            and pod["ssh"]["direct"]
            and ssh.connect(api, pod, plan["host"], rental["identity"])
        ):
            return
        time.sleep(5)
    raise RunpodError("Pod SSH not ready. Retry start for the same Pod or release it")


def _check_terms(pod, rental):
    rate = Decimal(str(pod["cost"]))
    require(
        0 < rate <= Decimal(rental["offer"]["compute_hourly_usd"]),
        "Pod hourly cost differs from quote",
    )
    stop = datetime.fromisoformat(rental["pod"]["stopAt"])
    require(
        pod["stopAt"]
        and datetime.fromisoformat(pod["stopAt"]) == stop
        and stop.timestamp() > time.time(),
        "Pod stop deadline changed or passed",
    )


def _start(repo, args, api, path, state):
    plan = state["plan"]
    require(args.approve == digest(plan), "Approval must match the reviewed plan_sha256")
    require(
        state["phase"] in ("planned", "creating", "allocated"),
        "Launch already attempted. Check status before taking further action",
    )
    binary = runner._executable(args.rex or plan["rex_binary"], resources=True)
    require(binary == plan["rex_binary"], "rex executable changed")
    _available(binary, args.run_id)
    preview = _run(repo, binary, plan, dry_run=True, expect_plan=plan["rex_plan_sha256"])
    if rental := plan.get("rental"):
        if "pod_id" not in state:
            _allocate(repo, binary, api, path, state, preview)
        _ready(api, state)
    require(_match(repo, binary, plan), "Worker failed the reviewed hardware checks")
    if args.prepare_only:
        require(rental, "--prepare-only requires a rental plan")
        return _summary(state)
    if rental:
        ssh.check_remote(plan["host"], preview["rex"]["request"]["config"]["project"]["repository"])
        pod = _pod(api, state)
        require(pod["status"] == "RUNNING", "Pod stopped before deployment")
        _check_terms(pod, rental)
    # A timeout after dispatch can mean the workload is already running.
    _save(path, state, phase="launching")
    _run(repo, binary, plan, expect_plan=plan["rex_plan_sha256"])
    _save(path, state, phase="launched")
    return _summary(state)


def _summary(state):
    plan = state["plan"]
    summary = {k: plan[k] for k in ("run_id", "experiment_id", "source_commit", "host")}
    summary.update(phase=state["phase"], plan_sha256=digest(plan))
    if "rental" in plan:
        summary.update(pod_id=state.get("pod_id"), stop_at=plan["rental"]["pod"]["stopAt"])
    if "final" in state:
        summary["final"] = state["final"]
    return summary


def _linked(plan, inspection):
    run = runner.run_summary(inspection, plan["run_id"], plan["repository"])
    require(
        run
        and inspection["status"].get("run_id") == plan["run_id"]
        and all(run[k] == plan[k] for k in ("experiment_id", "source_commit", "host"))
        and digest(inspection["manifest"]["configuration"]) == plan["config_sha256"],
        "Unverified rex manifest or run identity",
    )
    return run


def _snapshot(plan, directory, index):
    require(
        index["run_id"] == plan["run_id"]
        and index["snapshot"] == directory.name
        and directory.parent.name == plan["run_id"]
        and {"manifest.json", "status.json"} <= index["files"].keys(),
        "Unverified snapshot identity",
    )
    inspection = {
        k: json.loads((directory / (k + ".json")).read_text()) for k in ("manifest", "status")
    }
    run = _linked(plan, inspection)
    if index["final"]:
        require(
            index["final"] is True
            and run["state"] == index["state"] in TERMINAL
            and index["skipped"] == [],
            "Inconsistent final snapshot",
        )
        # rex verifies the pull-time inventory. A file lost before the pull
        # would be absent from that inventory, even with a valid final index.
        manifest = inspection["manifest"]
        artifacts = manifest.get("artifact_files")
        require(
            isinstance(artifacts, dict)
            and manifest.get("skipped_artifacts", []) == []
            and all(index["files"].get(name) == info for name, info in artifacts.items()),
            "Final snapshot does not match the run's artifact inventory. Preserve the worker",
        )
    return run


def _verify_final(state):
    final = state["final"]
    directory = Path(final["directory"])
    index = json.loads((directory / "SHA256SUMS.json").read_text())
    require(
        digest(index) == final["index_sha256"] and index["final"] is True,
        "Final snapshot index changed",
    )
    for name, expected in index["files"].items():
        file = directory / name
        require(
            file.resolve() == file and file.is_relative_to(directory) and file.is_file(),
            "Unsafe or missing evidence file",
        )
        with file.open("rb") as stream:
            require(
                file.stat().st_size == expected["bytes"]
                and hashlib.file_digest(stream, "sha256").hexdigest() == expected["sha256"],
                "Final snapshot contents changed",
            )
    _snapshot(state["plan"], directory, index)


def _inspect(plan, binary, query):
    run_id = plan["run_id"]
    target = query(binary, "pull", run_id, "--dry-run", "--json")["target"]
    require(
        all(target[k] == plan[k] for k in ("host", "root", "run_id")),
        "Registered rex target differs",
    )
    return _linked(plan, query(binary, "inspect", run_id, "--json"))


def _monitor(args, api, path, state):
    plan = state["plan"]
    summary = _summary(state)
    if "pod_id" in state and state["phase"] not in ("released", "releasing"):
        pod = _pod(api, state)
        summary.update(pod_status=pod["status"], compute_hourly_usd=pod["cost"])
        if pod["status"] != "RUNNING":
            require(args.action == "status", "Pod is not running")
            return summary
    if state["phase"] not in ("launching", "launched"):
        require(args.action == "status", "No launch to collect")
        return summary
    binary = runner._executable(args.rex or plan["rex_binary"], resources=True)
    summary["run"] = _inspect(plan, binary, runner._rex)
    if args.action == "collect":
        root = args.destination.expanduser().resolve()
        result = runner._rex(binary, "pull", args.run_id, "--destination", str(root), "--json")
        index = result["snapshot"]
        directory = Path(result["directory"])
        require(
            directory.parent.parent == root and directory.resolve() == directory,
            "Unexpected rex snapshot destination",
        )
        summary["run"] = _snapshot(plan, directory, index)
        summary.update(directory=str(directory), snapshot=index)
        if index["final"]:
            _save(path, state, final={"directory": str(directory), "index_sha256": digest(index)})
            summary["final"] = state["final"]
    return summary


def _release(args, api, path, state):
    require(
        "pod_id" in state and args.confirm_pod == state["pod_id"],
        "Release requires the exact Scientist-created Pod ID",
    )
    if state["phase"] == "released":
        return _summary(state)
    require(
        state["phase"] in ("launching", "launched", "allocated", "releasing"),
        "Invalid release phase",
    )
    if state["phase"] in ("launching", "launched"):
        require("final" in state, "Collect a verified final snapshot before release")
    pod = _pod(api, state, missing_ok=state["phase"] == "releasing")
    if pod and pod["status"] != "TERMINATED":
        if "final" in state:
            _verify_final(state)
        _save(path, state, phase="releasing")
        url = "/pods/" + state["pod_id"]
        api.request(url, method="DELETE")
        remaining = api.request(url, missing_ok=True)
        require(
            remaining is None or remaining["status"] == "TERMINATED",
            "Deletion pending. Check the Runpod console and retry release",
        )
    ssh.remove(state["plan"]["host"])
    _save(path, state, phase="released")
    return _summary(state)


def _dispatch(repo_path, args, api, path, state):
    repo = ResearchRepository(repo_path, use_replace_refs=False)
    if args.action == "plan":
        require(not path.exists(), "Run ID already planned. Use a fresh ID")
        review = preview_plan(repo, args, api)
        _save(path, state, plan=review["plan"], phase="planned")
        return review
    require(path.is_file(), "No Runpod receipt for this run ID")
    state.update(json.loads(path.read_text()))
    plan = state["plan"]
    require(
        plan["run_id"] == args.run_id
        and runner._repository_identity(repo.remote_url(plan["remote"])) == plan["repository"],
        "Receipt belongs to a different run or repository",
    )
    if "rental" in plan:
        require(re.fullmatch(r"scientist-[a-f0-9]{20}", plan["host"]), "Invalid Pod alias")
    if args.action == "start":
        require("sweep_id" not in plan, "Use scientist sweep start for this run")
        return _start(repo, args, api, path, state)
    if args.action == "release":
        return _release(args, api, path, state)
    return _monitor(args, api, path, state)


def execute(repo_path, args):
    # Keep the API secret out of Git, ssh, rex, and local workload subprocesses.
    token = os.environ.pop("RUNPOD_API_KEY", None)
    state = {}
    try:
        root = Path.home() / ".local/state/scientist/runpod"
        scanning = args.action in ("orphans", "costs")
        if not scanning and args.command != "sweep":
            require(
                re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,78}", args.run_id), "Invalid rex run ID"
            )
        if not scanning:
            root.mkdir(mode=0o700, parents=True, exist_ok=True)
        require(
            not root.is_symlink()
            and (not root.exists() or (root.is_dir() and not root.stat().st_mode & 0o077)),
            "Use a private Runpod receipt directory (0700)",
        )
        if args.command == "sweep":
            from .sweep import sweep

            return sweep(repo_path, args, Client(token), root)
        if scanning:
            from .runpod_orphans import scan

            identity = None
            if args.repo is not None:
                repo = ResearchRepository(repo_path, use_replace_refs=False)
                identity = runner._repository_identity(repo.remote_url(args.remote))
            api = Client(token)
            if args.action == "costs":
                from .costs import report

                return report(root, identity, api if args.sync else None, args.run_id)
            require(args.grace_minutes >= 0, "--grace-minutes must be nonnegative")
            return scan(root, api, _account(api), identity, args)
        path = root / (args.run_id + ".json")
        with path.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return _dispatch(repo_path, args, Client(token), path, state)
    except (
        ScientistError,
        OSError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        InvalidOperation,
        OverflowError,
        subprocess.SubprocessError,
    ) as exc:
        message = (
            exc.message
            if isinstance(exc, ScientistError)
            else ("Runpod operation failed. Check inputs, local state, SSH and provider responses")
        )
        if state.get("pod_id") and state.get("phase") != "released":
            message += f". Check Pod {state['pod_id']} in Runpod. Charges may continue"
        elif state.get("phase") == "creating":
            message += ". Creation uncertain. Check Runpod before retrying the same plan"
        raise RunpodError(message) from None
    finally:
        if token is not None:
            os.environ["RUNPOD_API_KEY"] = token
