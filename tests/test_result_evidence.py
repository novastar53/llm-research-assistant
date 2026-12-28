"""Phase 2 reads pinned Git objects with no client-provided values or image bytes."""

import base64
import hashlib
import json

import pytest
from conftest import add_experiment, advance_branch, run_git
from fastapi.testclient import TestClient
from test_navigation import serve

from scientist.api import create_app
from scientist.cli import main

URL = "/api/selection"
PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
IMAGE = base64.b64decode(PNG)


@pytest.fixture
def pin(repo):
    add_experiment(repo, "trial")
    sources = {
        "measure.csv": '\ufeffid,loss,loss\r\n002,"hi, ""a""",\r\n\r\n001,"line\r\nbreak",=A1\r\n',
        "sample.tsv": '004\t0.1000\n002\t"tab\there"\n',
        "result.json": '\ufeff[{"a/b":{"x~y":[9007199254740993,1.2300e-77,null,true,"ok"]}}]',
        "root.json": "-0",
        "duplicate.json": '{"key":0,"key":1}',
        "oversize.csv": "name\n" + "x" * 17000,
        "secret.csv": "name\npassword",
        "bad.png": "<svg/>",
        "study.ipynb": json.dumps(
            {
                "nbformat": 4,
                "cells": [
                    {"cell_type": "markdown", "source": "note"},
                    {
                        "cell_type": "code",
                        "outputs": [
                            {"output_type": "stream", "text": "training"},
                            {"data": {"image/png": [PNG[:16], "\n", PNG[16:]]}},
                            {"data": {"image/png": "invalid"}},
                        ],
                    },
                ],
            }
        ),
    }
    for name, text in sources.items():
        (repo / name).write_bytes(text.encode())
    (repo / "curve.png").write_bytes(IMAGE)
    (repo / "alias.png").symlink_to("curve.png")
    run_git(repo, "add", ".")
    run_git(repo, "commit", "-qm", "evidence")
    commit = run_git(repo, "rev-parse", "HEAD").strip()
    advance_branch(repo, "experiments/trial", "measure.csv", "id,loss\nnew,0\n")
    (repo / "curve.png").write_text("uncommitted")
    return {"id": "trial", "commit": commit}


def share(client, pin, path, **selector):
    return client.post(
        URL,
        json={
            "experiments": [pin],
            "excerpt": {**pin, "path": path, **selector},
        },
    )


@pytest.fixture
def client(repo):
    with TestClient(create_app(repo), client=("127.0.0.1", 5001)) as session:
        yield session


def test_records_match_grid_and_report_physical_lines(repo, pin):
    with serve(repo) as (client, _):
        assert share(client, pin, "measure.csv", type="row", record=3, header=True).is_success
        assert client.get(URL).json()["excerpt"] == {
            **pin,
            "path": "measure.csv",
            "type": "row",
            "record": 3,
            "header": True,
            "columns": ["id", "loss", "loss"],
            "values": ["001", "line\r\nbreak", "=A1"],
            "start_line": 4,
            "end_line": 5,
        }
        assert share(client, pin, "measure.csv", type="row", record=2, header=True).is_success
        assert client.get(URL).json()["excerpt"]["values"] == ["002", 'hi, "a"', ""]
        for record, values in [(1, ["004", "0.1000"]), (2, ["002", "tab\there"])]:
            assert share(
                client, pin, "sample.tsv", type="row", record=record, header=False
            ).is_success
            row = client.get(URL).json()["excerpt"]
            assert row["columns"] is None
            assert row["values"] == values


def test_json_pointer_literals_and_escaping(client, pin):
    for index, expected in enumerate(["9007199254740993", "1.2300e-77", "null", "true", '"ok"']):
        pointer = f"/0/a~1b/x~0y/{index}"
        assert share(client, pin, "result.json", type="json", pointer=pointer).is_success
        assert client.get(URL).json()["excerpt"] == {
            **pin,
            "path": "result.json",
            "type": "json",
            "pointer": pointer,
            "content": expected,
        }
    assert share(client, pin, "root.json", type="json", pointer="").is_success
    assert client.get(URL).json()["excerpt"]["content"] == "-0"


def test_image_and_saved_plot_cli_are_references_only(repo, pin, capsys):
    with serve(repo) as (client, port):
        for path, selector in [
            ("curve.png", {"type": "image"}),
            ("study.ipynb", {"type": "plot", "cell": 1, "output": 1, "mime": "image/png"}),
        ]:
            assert share(client, pin, path, **selector).is_success
            assert main(["selection", "--port", port]) == 0
            raw = capsys.readouterr().out
            assert PNG not in raw
            assert json.loads(raw)["excerpt"] == {
                **pin,
                "path": path,
                **selector,
                "size_bytes": len(IMAGE),
                "mime": "image/png",
                "sha256": hashlib.sha256(IMAGE).hexdigest(),
            }
        run_git(repo, "update-ref", "-d", "refs/heads/experiments/trial")
        assert main(["selection", "--port", port]) == 1


def test_selector_and_pin_validation(client, pin):
    for selector in [
        {"type": "row", "record": 0, "header": True},
        {"type": "row", "record": 1, "header": "false"},
        {"type": "row", "record": 2, "header": True, "values": ["forged"]},
        {"type": "json", "pointer": "", "content": "fake"},
        {"type": "image", "url": "https://example.org"},
        {"type": "plot", "cell": 0, "output": 0, "mime": "image/svg+xml"},
        {"type": "image", "commit": "0" * 40},
    ]:
        assert share(client, pin, "measure.csv", **selector).status_code in {400, 422}
    assert share(client, pin, "secret.csv", type="row", record=2, header=True).status_code == 400
    assert client.get(URL).status_code == 400


def test_invalid_or_missing_targets_fail_closed(client, pin):
    row = {"type": "row", "header": True, "record": 2}
    plot = {"type": "plot", "cell": 1, "output": 1, "mime": "image/png"}
    for name, selector in [
        ("bad.png", {"type": "image"}),
        ("alias.png", {"type": "image"}),
        ("../curve.png", {"type": "image"}),
        ("measure.csv", {"type": "image"}),
        ("oversize.csv", row),
        ("sample.tsv", {**row, "record": 3}),
        ("measure.csv", {**row, "record": 1}),
        ("study.ipynb", {**plot, "cell": 0}),
        ("study.ipynb", {**plot, "output": 2}),
        ("study.ipynb", {**plot, "output": 0}),
        ("duplicate.json", {"type": "json", "pointer": "/key"}),
        *(
            ("result.json", {"type": "json", "pointer": pointer})
            for pointer in ["/00", "/0/missing", "/0/a~2b", "/0", "bad", "/-"]
        ),
    ]:
        assert share(client, pin, name, **selector).is_success
        response = client.get(URL)
        assert 400 <= response.status_code < 500, (name, selector, response.text)
        assert "excerpt" not in response.json()
