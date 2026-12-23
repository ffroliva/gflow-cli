"""Verify the Flow Manager CLI with no live credentials, browser or server."""

import json
from unittest.mock import patch

import httpx
import pytest
from click.testing import CliRunner

import gflow_cli.cli_dispatch as cli


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["--prompt", "test"],
        ["--check", "--yes"],
        ["--check", "--job-id", "job-1-a"],
        ["--check", "--wait"],
        ["--prompt", "test", "--yes", "--max-credits", "1"],
        ["--prompt", "test", "--yes", "--kind", "t2v"],
        ["--prompt", "test", "--yes", "--kind", "i2v", "--max-credits", "5"],
    ],
)
def test_invalid_arguments_never_connect(args):
    with patch.object(cli, "_client") as client:
        assert CliRunner().invoke(cli.dispatch, args).exit_code == 2
        client.assert_not_called()


def test_no_server(tmp_path):
    with patch.object(cli, "_FLOW", tmp_path / "flow.sock"):
        assert CliRunner().invoke(cli.dispatch, ["--check"]).exit_code == 1


def invoke(args, handler):
    client = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://localhost/api/")
    with patch.object(cli, "_client", return_value=client):
        return CliRunner().invoke(cli.dispatch, args)


def test_one_frame_wait(tmp_path):
    frame = tmp_path / "frame.png"
    frame.write_bytes(b"fixture" * 100)
    seen = []

    def respond(request):
        seen.append(request.method)
        if request.method == "POST":
            data = json.loads(request.content)
            assert data["frame"]["mime"] == "image/png"
            assert data["maxCredits"] == 10
            return httpx.Response(200, json={"id": "job-1-a"})
        return httpx.Response(200, json={"status": "done", "videos": ["../../outside"]})

    result = invoke(
        [
            "--yes",
            "--kind",
            "i2v",
            "--initial-frame",
            str(frame),
            "--max-credits",
            "10",
            "--prompt",
            "scene",
            "--wait",
        ],
        respond,
    )
    assert result.exit_code == 0
    assert json.loads(result.stdout)["files"] == []
    assert seen == ["POST", "GET"]


def test_error_and_unknown_outcome():
    def timeout(request):
        raise httpx.ReadTimeout("offline")

    assert invoke(["--prompt", "test", "--yes"], timeout).exit_code == 1
    assert invoke(["--check"], lambda _: httpx.Response(403, json={"error": "no"})).exit_code == 1
    assert invoke(["--check"], lambda _: httpx.Response(200, json=[])).exit_code == 1
    assert invoke(["--job-id", "../x"], timeout).exit_code == 2
    failed = invoke(
        ["--job-id", "job-1-a"], lambda _: httpx.Response(200, json={"status": "failed"})
    )
    assert failed.exit_code == 1


def test_wait_timeout_never_resubmits():
    methods = []

    def pending(request):
        methods.append(request.method)
        return httpx.Response(200, json={"status": "assigned"})

    with patch.object(cli, "time") as clock:
        clock.monotonic.side_effect = [0, 3]
        result = invoke(["--job-id", "job-1-a", "--wait", "--timeout", "1"], pending)
    assert result.exit_code == 1
    assert methods == ["GET"]
