"""Real Git pin checks with a deterministic, clock-controlled rex controller."""

import json
from types import SimpleNamespace

import pytest
from conftest import add_experiment, init_repo, run_git

from scientist import desktop_watch, monitor, runner
from scientist.desktop_watch import MENU_LIMIT, RunWatch


@pytest.fixture
def lab(repo, monkeypatch):
    url = "https://github.com/example/lab.git"
    run_git(repo, "remote", "add", "origin", url)
    pin = add_experiment(repo, "trial")
    clock = SimpleNamespace(now=0)
    calls = []
    registry = {}
    results = {}

    def register(key, state="running", *, commit=pin, repository=url):
        registry[key] = dict(repository=repository, run_id=key, target="worker")
        link = dict(
            experiment_id="trial",
            branch="experiments/trial",
            source_commit=commit,
            repository=runner._repository_identity(repository),
        )
        manifest = dict(
            repository=repository,
            run_id=key,
            resolved_commit=commit,
            host="private-host",
            start_at="start",
            configuration=dict(provenance=dict(scientist=link)),
        )
        results[key] = dict(manifest=manifest, status=dict(state=state, reason="secret"))

    def query(deadline, executable, action, *args):
        assert executable == "rex"
        assert action in {"list", "inspect"}
        calls.append((action, args[-1]))
        if action == "list":
            return list(registry.values())
        value = results[args[-1]]
        if value is None:
            raise runner.RunnerError("worker unavailable")
        return value

    monkeypatch.setattr(monitor, "time", SimpleNamespace(monotonic=lambda: clock.now))
    monkeypatch.setattr(desktop_watch, "time", monitor.time)
    monkeypatch.setattr(monitor, "_query", query)
    monkeypatch.setattr(runner, "_executable", lambda _: "rex")
    caches = monitor.RunCaches()
    return SimpleNamespace(
        watch=RunWatch({"lab": repo}, caches),
        register=register,
        calls=calls,
        results=results,
        registry=registry,
        clock=clock,
        pin=pin,
    )


def test_only_observed_verified_transitions_notify(lab, repo):
    lab.register("old", "completed")
    lab.register("orphan", commit="a" * 40)
    lab.register("other", repository="https://github.com/example/elsewhere")
    lab.register("ok", "preparing")
    lab.register("bad", "launching")
    lab.register("stop")
    snapshot = lab.watch.poll()
    assert snapshot["count"] == 3 and not snapshot["finished"]
    assert ("inspect", "other") not in lab.calls
    assert snapshot["active"][0] == dict(
        alias="lab", experiment_id="trial", run_id="ok", source_commit=lab.pin, state="preparing"
    )
    for private in ("private-host", "secret", "github.com", "orphan", "old"):
        assert private not in json.dumps(snapshot)
    # A dashboard refresh shares the same worker results without exposing private fields.
    lab.calls.clear()
    page = lab.watch.caches.read(repo, None, [])
    assert lab.calls == [("list", "--json")]
    assert "_registration" not in json.dumps(page)
    for key, state in [("ok", "completed"), ("bad", "failed"), ("stop", "interrupted")]:
        lab.results[key]["status"]["state"] = state
    lab.clock.now = 31
    snapshot = lab.watch.poll()
    assert snapshot["completed"] == snapshot["failed"] == 1
    assert [row["run_id"] for row in snapshot["finished"]] == ["ok", "bad"]
    assert not snapshot["count"] and not snapshot["partial"]
    assert not lab.watch.poll()["finished"]


def test_missing_reused_and_ambiguous_runs_stay_quiet(lab):
    for key in ["removed", "changed", "later", "wrong", "gone"]:
        lab.register(key)
    assert lab.watch.poll()["count"] == 5
    del lab.registry["removed"]
    lab.registry["changed"]["target"] = "another"
    lab.results["later"]["manifest"]["start_at"] = "new launch"
    lab.results["wrong"]["status"]["run_id"] = "something-else"
    for result in lab.results.values():
        result["status"]["state"] = "completed"
    saved = lab.results["gone"]
    lab.results["gone"] = None
    lab.clock.now = 31
    snapshot = lab.watch.poll()
    assert snapshot["partial"] and not snapshot["count"] and not snapshot["finished"]
    lab.register("removed", "failed")
    lab.results["gone"] = saved
    lab.clock.now = 100
    snapshot = lab.watch.poll()
    assert [row["run_id"] for row in snapshot["finished"]] == ["gone"]


def test_shared_budget_rotates_and_skips_busy_dashboard(lab, repo, tmp_path):
    paths = {"lab": repo}
    for name in ("second", "third"):
        other = init_repo(tmp_path / name)
        paths[name] = other
        url = f"https://github.com/example/{name}.git"
        run_git(other, "remote", "add", "origin", url)
        pin = add_experiment(other, "trial")
        for i in range(20):
            lab.register(f"{name}-{i}", repository=url, commit=pin)
    for i in range(20):
        lab.register(f"trial-{i}")
    watch = RunWatch(paths, lab.watch.caches)
    with watch.caches.inspection:
        assert watch.poll() is None and not lab.calls
    snapshot = watch.poll()
    assert lab.calls.count(("list", "--json")) == 1
    assert len(lab.calls) == 1 + 2 * monitor.BATCH
    assert snapshot["partial"] and len(snapshot["active"]) == MENU_LIMIT
    snapshot = watch.poll()
    assert snapshot["count"] == 60 and not snapshot["partial"]
    assert snapshot["active"][0]["alias"] == "second"


def test_unavailable_and_partial_are_distinct(lab, tmp_path, repo):
    missing = init_repo(tmp_path / "no-origin")
    assert RunWatch({"bad": missing}, lab.watch.caches).poll()["unavailable"]
    watch = RunWatch({"bad": missing, "": repo}, lab.watch.caches)
    lab.register("unsafe\nlabel")
    lab.register("valid")
    snapshot = watch.poll()
    assert snapshot["partial"] and not snapshot["unavailable"]
    assert snapshot["count"] == 1 and snapshot["active"][0]["alias"] == ""
