"""Cross-repository snapshots use real, independent local Git histories."""

import json

import pytest
from conftest import (
    add_experiment,
    advance_branch,
    commit_manifest,
    init_repo,
    manifest_dict,
    run_git,
)
from fastapi.testclient import TestClient
from pydantic import ValidationError

from scientist.api import create_app
from scientist.cli import main
from scientist.models import ExperimentManifest, manifest_to_bytes


def ref(commit, repository="github.com/Lab/Methods", **overrides):
    return (
        dict(
            repository=repository, experiment="trial", commit=commit, relationship="applies_method"
        )
        | overrides
    )


def cite(repo, *refs):
    return commit_manifest(
        repo, "experiments/trial", {**manifest_dict("trial"), "external_references": list(refs)}
    )


@pytest.mark.parametrize(
    "change",
    [
        {"commit": "main"},
        {"commit": "a" * 39},
        {"repository": "/tmp/methods"},
        {"repository": "github.com/org/.."},
        {"repository": "@../a"},
        {"repository": "https://host"},
        {"experiment": "../trial"},
        {"relationship": "guesses"},
        {"extra": "field"},
    ],
)
def test_invalid_reference(change):
    with pytest.raises(ValidationError):
        ExperimentManifest(**manifest_dict("trial"), external_references=[ref("a" * 40) | change])


def test_manifest_compatibility():
    data = manifest_dict("trial")
    assert json.loads(manifest_to_bytes(ExperimentManifest(**data))) == data
    item = ref("a" * 64)
    with pytest.raises(ValidationError, match="duplicate"):
        ExperimentManifest(
            **data, external_references=[item, item | {"repository": "github.com/lab/methods"}]
        )
    assert (
        ExperimentManifest(**data, external_references=[item]).external_references[0].commit
        == "a" * 64
    )


def test_canvas_historical_cycle_and_cli(tmp_path, repo, capsys):
    target = init_repo(tmp_path / "methods")
    run_git(target, "remote", "add", "origin", "git@github.com:Lab/Methods.git")
    pin = add_experiment(target, "trial", title="Methods")
    config = tmp_path / "repos.toml"
    config.write_text('[repositories]\nstudy="research"\nmethods="methods"\n')
    args = ["--repos", str(config)]
    create = [
        *args,
        "--repo",
        "@study",
        "create",
        "trial",
        "--base",
        "refs/heads/main",
        "--title",
        "Study",
        "--external-reference",
        json.dumps(ref(pin)),
    ]
    assert main([*create, "--external-reference", json.dumps(ref(pin))]) == 1
    assert main(create) == 0
    source = json.loads(capsys.readouterr().out)["commit"]
    head = cite(target, ref(source, "@study", relationship="contradicts"))
    client = TestClient(create_app({"study": repo, "methods": target}))
    response = client.post("/api/canvas", json={"aliases": ["study", "methods"]})
    assert response.status_code == 200
    report = response.json()
    assert [r["graph"]["edges"] for r in report["repositories"]] == [[], []]
    first, second = report["links"]
    assert first["status"] == second["status"] == "verified"
    assert first["target_alias"] == "methods" and first["commit"] == pin != head
    assert second["target_alias"] == "study" and second["commit"] == source
    assert main([*args, "canvas", "study", "methods"]) == 0
    assert json.loads(capsys.readouterr().out) == report
    assert main([*args, "canvas", "methods", "/tmp"]) == 1


def test_unresolved_and_unselected(tmp_path, repo):
    target = init_repo(tmp_path / "methods")
    other = init_repo(tmp_path / "other")
    for path in [target, other]:
        run_git(path, "remote", "add", "origin", "https://github.com/lab/methods.git")
    ancestor = add_experiment(target, "different")
    pin = add_experiment(target, "trial", base="experiments/different")
    add_experiment(repo, "trial")
    cite(
        repo,
        ref(pin),
        ref(pin, "@other"),
        ref(pin, "@study"),
        ref(ancestor, "@methods"),
        ref(pin, "@methods", experiment="absent"),
        ref("0" * 40, "@methods"),
    )
    add_experiment(other, "trial")
    advance_branch(other, "experiments/trial", "experiment.json", "broken")
    client = TestClient(create_app({"study": repo, "methods": target, "other": other}))

    def read(*aliases):
        return client.post("/api/canvas", json={"aliases": aliases}).json()

    partial = read("study", "methods")
    assert [link["status"] for link in partial["links"]] == [
        "verified",
        "unmatched",
        "same_repository",
        "invalid_revision",
        "missing_experiment",
        "invalid_revision",
    ]
    full = read("study", "methods", "other")
    assert full["repositories"][-1]["error"] == "invalid_manifest"
    assert full["links"][0]["status"] == "ambiguous"
    assert full["links"][0]["target_alias"] is None
    assert full["links"][1]["status"] == "unavailable"
    assert str(tmp_path) not in json.dumps(full)


def test_canvas_request_guards(repo):
    client = TestClient(create_app({"a": repo, "b": repo}))
    for aliases in [["a"], ["a", "a"], ["a", "/tmp"]]:
        assert client.post("/api/canvas", json={"aliases": aliases}).status_code == 400
    for headers in [
        {"Origin": "https://other.test"},
        {"Host": "other.test"},
        {"Sec-Fetch-Site": "cross-site"},
    ]:
        assert (
            client.post("/api/canvas", json={"aliases": ["a", "b"]}, headers=headers).status_code
            == 403
        )
    assert client.post("/api/canvas", content="{}").status_code == 415


def test_canvas_does_not_lazy_fetch_promised_objects(tmp_path, repo):
    """A missing pin exists in a disposable local promisor, but must stay missing."""
    remote = init_repo(tmp_path / "promisor")
    pin = add_experiment(remote, "trial", title="Remote only")
    run_git(remote, "config", "uploadpack.allowAnySHA1InWant", "true")
    local = init_repo(tmp_path / "methods")
    add_experiment(local, "trial", title="Local only")
    run_git(local, "remote", "add", "origin", str(remote))
    run_git(local, "config", "remote.origin.promisor", "true")
    add_experiment(repo, "trial")
    cite(repo, ref(pin, "@methods"))
    client = TestClient(create_app({"lab": repo, "methods": local}))
    report = client.post("/api/canvas", json={"aliases": ["lab", "methods"]}).json()
    assert report["links"][0]["status"] == "invalid_revision"
    assert pin not in run_git(local, "cat-file", "--batch-all-objects", "--batch-check")
