"""Comparisons retain independent coordinates across experiments and revisions."""

import json

import pytest
from conftest import add_experiment, advance_branch, init_repo, run_git
from fastapi.testclient import TestClient
from test_navigation import serve
from test_result_evidence import IMAGE, PNG

from scientist.api import create_app
from scientist.cli import main
from scientist.evidence import TextExcerpt

URL = "/api/selection"
LOCAL = ("127.0.0.1", 9876)


@pytest.fixture
def items(repo):
    add_experiment(repo, "baseline")
    old = advance_branch(repo, "experiments/baseline", "note.md", "old result")
    new = advance_branch(repo, "experiments/baseline", "note.md", "new result")
    add_experiment(repo, "other")
    (repo / "data.csv").write_text("epoch,score\n004,5.3\n")
    (repo / "data.json").write_text('{"loss":1.2300}')
    (repo / "image.png").write_bytes(IMAGE)
    (repo / "analysis.ipynb").write_text(
        json.dumps(
            {
                "nbformat": 4,
                "cells": [{"cell_type": "code", "outputs": [{"data": {"image/png": PNG}}]}],
            }
        )
    )
    run_git(repo, "add", ".")
    run_git(repo, "commit", "-qm", "results")
    trial = {"id": "other", "commit": run_git(repo, "rev-parse", "HEAD").strip()}
    text = {"id": "baseline", "path": "note.md", "start": 0, "end": 3}
    return [
        {**text, "commit": old},
        {**trial, "path": "data.csv", "type": "row", "record": 2, "header": True},
        {**text, "commit": new},
        {**trial, "path": "data.json", "type": "json", "pointer": "/loss"},
        {**trial, "path": "image.png", "type": "image"},
        {
            **trial,
            "path": "analysis.ipynb",
            "type": "plot",
            "cell": 0,
            "output": 0,
            "mime": "image/png",
        },
    ]


def test_cli_keeps_order_and_pins_independent_of_graph_and_worktree(repo, items, capsys):
    before = run_git(repo, "show-ref")
    (repo / "data.json").write_text("uncommitted")
    with serve(repo) as (client, port):
        assert client.post(URL, json={"experiments": [], "pinned_excerpts": items}).is_success
        assert main(["selection", "--port", port]) == 0
        data = json.loads(capsys.readouterr().out)
        assert data["experiments"] == [] and "excerpt" not in data
        pins = data["pinned_excerpts"]
        assert [p["commit"] for p in pins] == [p["commit"] for p in items]
        assert [p["type"] for p in pins] == ["text", "row", "text", "json", "image", "plot"]
        assert pins[0]["content"] == "old" and pins[2]["content"] == "new"
        assert pins[1]["values"] == ["004", "5.3"]
        assert pins[3]["content"] == "1.2300"
        assert pins[4]["sha256"] == pins[5]["sha256"]
        assert PNG not in json.dumps(pins)
        assert client.post(URL, json={"experiments": []}).is_success
        assert "pinned_excerpts" not in client.get(URL).json()
    assert run_git(repo, "show-ref") == before
    assert (repo / "data.json").read_text() == "uncommitted"


def test_active_and_pinned_excerpt_resolve_once_and_active_still_requires_match(
    repo, items, monkeypatch
):
    reads = []
    resolve = TextExcerpt.resolve

    def track(self, repo):
        reads.append(self.commit)
        return resolve(self, repo)

    monkeypatch.setattr(TextExcerpt, "resolve", track)
    selected = {"id": "baseline", "commit": items[0]["commit"]}
    with TestClient(create_app(repo), client=LOCAL) as client:
        body = {"experiments": [selected], "excerpt": items[0], "pinned_excerpts": items[:2]}
        assert client.post(URL, json=body).is_success
        assert reads == []
        data = client.get(URL).json()
        assert data["excerpt"] == data["pinned_excerpts"][0]
        assert reads == [selected["commit"]]
        assert client.post(URL, json={**body, "excerpt": items[2]}).status_code == 400


def test_pin_limit_duplicates_and_malformed_targets_do_not_replace_snapshot(repo, items):
    pins = [{**items[0], "start": i, "end": i + 1} for i in range(9)]
    with TestClient(create_app(repo), client=LOCAL) as client:

        def post(values):
            return client.post(URL, json={"experiments": [], "pinned_excerpts": values})

        assert post(pins[:8]).is_success
        for invalid in [
            pins,
            [items[0], dict(reversed(list(items[0].items())))],
            [{**items[0], "path": ".env"}],
            [{**items[0], "end": 20000}],
            [{**items[0], "commit": "HEAD"}],
            [{**items[1], "values": ["fake"]}],
        ]:
            assert post(invalid).status_code in {400, 422}
        assert len(client.get(URL).json()["pinned_excerpts"]) == 8


def test_removed_reference_fails_whole_comparison_until_pin_removed(repo, items, capsys):
    with serve(repo) as (client, port):
        body = {"experiments": [], "pinned_excerpts": items[:2]}
        assert client.post(URL, json=body).is_success
        run_git(repo, "update-ref", "-d", "refs/heads/experiments/other")
        assert main(["selection", "--port", port]) == 1
        output = capsys.readouterr()
        assert "pin 2 (other" in output.err and not output.out
        assert client.post(URL, json={**body, "pinned_excerpts": items[:1]}).is_success
        assert client.get(URL).json()["pinned_excerpts"][0]["content"] == "old"


def test_pin_only_snapshot_is_local_and_alias_scoped(repo, items):
    app = create_app({"lab": repo, "other": repo})
    body = {"experiments": [], "pinned_excerpts": items}
    with TestClient(app, client=LOCAL) as client:
        assert client.post(URL, json=body).status_code == 400
        assert client.post(URL + "?repo=lab", json=body).is_success
        assert client.get(URL + "?repo=other").status_code == 400
        with TestClient(app, client=("192.0.2.2", 1234)) as remote:
            assert remote.post(URL + "?repo=lab", json=body).status_code == 400
            assert remote.get(URL).status_code == 400
        assert client.post(URL + "?repo=other", json={"experiments": []}).is_success
        assert "pinned_excerpts" not in client.get(URL).json()


def test_cross_repository_cli_keeps_independent_sources_after_switch(repo, items, tmp_path, capsys):
    second = init_repo(tmp_path / "beta")
    add_experiment(second, "baseline")
    revision = advance_branch(second, "experiments/baseline", "note.md", "two results")
    active = {"id": "baseline", "commit": revision}
    beta = {**items[0], **active}
    alpha = {**items[0], "alias": "alpha"}
    with serve({"alpha": repo, "beta": second}) as (client, port):
        body = {
            "experiments": [active],
            "excerpt": beta,
            "pinned_excerpts": [alpha, beta, {**items[3], "alias": "alpha"}],
        }
        assert client.post(URL + "?repo=beta", json=body).is_success
        advance_branch(second, "experiments/baseline", "note.md", "changed")
        assert main(["selection", "--port", port]) == 0
        data = json.loads(capsys.readouterr().out)
        assert data["alias"] == "beta" and data["experiments"] == [active]
        assert "alias" not in data["excerpt"] and data["excerpt"]["content"] == "two"
        assert [(p["alias"], p["content"]) for p in data["pinned_excerpts"]] == [
            ("alpha", "old"),
            ("beta", "two"),
            ("alpha", "1.2300"),
        ]
        # Only unscoped selection reads can receive the full comparison.
        for name in ("alpha", "beta"):
            assert client.get(URL + "?repo=" + name).status_code == 400
        run_git(repo, "update-ref", "-d", "refs/heads/experiments/baseline")
        assert main(["selection", "--port", port]) == 1
        error = capsys.readouterr()
        assert "pin 1 (alpha/baseline" in error.err and not error.out
        assert client.post(URL + "?repo=beta", json={"experiments": []}).is_success
        assert "pinned_excerpts" not in client.get(URL).json()


def test_pin_alias_boundaries_and_duplicate_coordinates(repo, items):
    pin = items[0]
    named = {**pin, "alias": "lab"}
    other = {**pin, "alias": "other"}
    url = URL + "?repo=lab"
    body = {"experiments": [], "pinned_excerpts": [named, other]}
    with TestClient(create_app({"lab": repo, "other": repo}), client=LOCAL) as client:
        assert client.post(url, json=body).is_success
        for pins in [
            [pin, named],
            [other, other],
            [{**other, "path": ".env"}],
            *[[{**pin, "alias": key}] for key in (None, "", "../lab", "unknown")],
        ]:
            assert client.post(url, json={**body, "pinned_excerpts": pins}).status_code in {
                400,
                422,
            }
        selected = [{"id": pin["id"], "commit": pin["commit"]}]
        assert client.post(url, json={"experiments": selected, "excerpt": other}).status_code == 400
        assert [p["alias"] for p in client.get(URL).json()["pinned_excerpts"]] == ["lab", "other"]
    with TestClient(create_app(repo), client=LOCAL) as client:
        assert client.post(URL, json=body).status_code == 400


def test_foreign_pin_cannot_verify_active_experiment_or_excerpt(repo, items, tmp_path):
    empty = init_repo(tmp_path / "empty")
    pin = items[0]
    body = {
        "experiments": [{"id": pin["id"], "commit": pin["commit"]}],
        "pinned_excerpts": [{**pin, "alias": "lab"}],
    }
    with TestClient(create_app({"lab": repo, "empty": empty}), client=LOCAL) as client:
        for selection in (body, {**body, "excerpt": pin}):
            assert client.post(URL + "?repo=empty", json=selection).is_success
            assert client.get(URL).status_code == 404
