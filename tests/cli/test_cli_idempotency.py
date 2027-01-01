"""CLI ``--idempotency-key`` (#2238): replay, refusal, crash state and concurrency."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import AsyncMock, patch

import click
import pytest
from click.testing import CliRunner

from gflow_cli._cli_helpers import confirm_or_require_yes, run_with_handlers
from gflow_cli.canonical import canonical_request_and_args
from gflow_cli.cli import main
from gflow_cli.cli_idempotency import _fingerprint, key_id_of, run_guarded
from gflow_cli.config import get_settings
from gflow_cli.data.idempotency_repo import CliIdempotencyRepository
from gflow_cli.data.store import DataStore
from gflow_cli.errors import ContentPolicyError, ProfileLockedError, mark_uncharged
from tests.cli.fakes import _make_generated_image, _make_t2i_client

KEY = "one-intended-take"
UUID = "0f4bd0a5-1c2e-4d55-9b8a-6a3f1e2d4c7b"


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


@contextmanager
def _t2i_running(client: object, tmp_path: Path) -> Iterator[None]:
    with (
        patch("gflow_cli.cli_image.FlowApiClient", return_value=client),
        patch("gflow_cli.cli_image._make_provider_dir", return_value=tmp_path / "prof"),
        patch("gflow_cli.cli_image._resolve_profile", return_value="default"),
    ):
        yield


def _rows() -> list[tuple[object, ...]]:
    with DataStore.open(get_settings().resolved_db_path()) as store:
        return store.conn.execute(
            "SELECT key_id, request_sha256, status, exit_code, stdout, stderr FROM cli_idempotency"
        ).fetchall()


def test_repeat_returns_recorded_json_outcome_without_second_submit(
    runner: CliRunner, tmp_path: Path
) -> None:
    client = _make_t2i_client(images=[_make_generated_image(media_name="m1")])
    args = [
        "image",
        "t2i",
        "a cat",
        "--out",
        str(tmp_path / "out"),
        "--json",
        "--idempotency-key",
        KEY,
    ]
    with _t2i_running(client, tmp_path):
        first = runner.invoke(main, args, catch_exceptions=False)
        second = runner.invoke(main, args, catch_exceptions=False)

    assert first.exit_code == 0, first.output
    assert second.exit_code == 0, second.output
    first_payload = json.loads(first.stdout)
    second_payload = json.loads(second.stdout)
    assert "idempotent_replay" not in first_payload
    assert second_payload == first_payload | {"idempotent_replay": True}
    client.generate_image.assert_awaited_once()
    assert len(_rows()) == 1
    row = _rows()[0]
    assert row[0] == key_id_of(KEY)
    assert row[2] == "completed"
    assert row[3] == 0
    assert KEY not in "".join(str(value) for value in row)


def test_repeat_replays_table_output_and_notes_it(runner: CliRunner, tmp_path: Path) -> None:
    client = _make_t2i_client(images=[_make_generated_image(media_name="m1")])
    args = [
        "image",
        "t2i",
        "a cat",
        "--out",
        str(tmp_path / "out"),
        "--idempotency-key",
        KEY,
    ]
    with _t2i_running(client, tmp_path):
        first = runner.invoke(main, args, catch_exceptions=False)
        second = runner.invoke(main, args, catch_exceptions=False)

    assert first.exit_code == 0, first.output
    assert second.exit_code == 0, second.output
    assert second.stdout == first.stdout
    assert "idempotent replay" in second.stderr
    client.generate_image.assert_awaited_once()


def test_repeat_replays_recorded_stderr_in_json_too(runner: CliRunner, tmp_path: Path) -> None:
    client = _make_t2i_client(images=[_make_generated_image(media_name="m1")])
    args = [
        "image",
        "t2i",
        "a cat",
        "--out",
        str(tmp_path / "out"),
        "--json",
        "--idempotency-key",
        KEY,
    ]
    with _t2i_running(client, tmp_path):
        first = runner.invoke(main, args, catch_exceptions=False)
        with DataStore.open(get_settings().resolved_db_path()) as store:
            with store.transaction(immediate=True):
                store.conn.execute(
                    "UPDATE cli_idempotency SET stderr = ? WHERE key_id = ?",
                    ("gflow: image saved to out/m1.png\n", key_id_of(KEY)),
                )
        second = runner.invoke(main, args, catch_exceptions=False)

    assert first.exit_code == 0, first.output
    assert second.exit_code == 0, second.output
    assert json.loads(second.stdout)["idempotent_replay"] is True
    assert "gflow: image saved to out/m1.png" in second.stderr
    client.generate_image.assert_awaited_once()


def test_proven_pre_submit_refusal_frees_the_key(runner: CliRunner, tmp_path: Path) -> None:
    locked = _make_t2i_client()
    locked.generate_image = AsyncMock(side_effect=ProfileLockedError("held by another gflow"))
    args = [
        "image",
        "t2i",
        "a cat",
        "--out",
        str(tmp_path / "out"),
        "--idempotency-key",
        KEY,
    ]
    with _t2i_running(locked, tmp_path):
        refused = runner.invoke(main, args, catch_exceptions=False)

    assert refused.exit_code == 11, refused.output
    assert _rows() == []

    client = _make_t2i_client(images=[_make_generated_image(media_name="m1")])
    with _t2i_running(client, tmp_path):
        accepted = runner.invoke(main, args, catch_exceptions=False)
    assert accepted.exit_code == 0, accepted.output
    client.generate_image.assert_awaited_once()


def test_uncharged_unexpected_error_frees_the_key(tmp_path: Path) -> None:
    def call() -> None:
        async def boom() -> None:
            exc = RuntimeError("refused before submit")
            mark_uncharged(exc)
            raise exc

        run_with_handlers(boom, cli_command="image t2i")

    with pytest.raises(SystemExit):
        run_guarded(KEY, ("image", "t2i", "a cat"), call)
    assert _rows() == []


def test_an_interrupt_leaves_the_key_running(runner: CliRunner, tmp_path: Path) -> None:
    args = ["image", "t2i", "a cat", "--out", str(tmp_path / "out"), "--idempotency-key", KEY]
    with patch("gflow_cli.cli_image._resolve_profile", side_effect=KeyboardInterrupt()):
        runner.invoke(main, args)
    assert _rows()[0][2] == "running"

    client = _make_t2i_client(images=[_make_generated_image(media_name="m1")])
    with _t2i_running(client, tmp_path):
        repeat = runner.invoke(main, args, catch_exceptions=False)
    assert repeat.exit_code == 2, repeat.output
    assert "did not record an outcome" in repeat.output
    client.generate_image.assert_not_awaited()


def test_prompt_abort_before_submit_frees_the_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("gflow_cli._cli_helpers._stdin_is_terminal", lambda: True)

    def abort(*_args: object, **_kwargs: object) -> bool:
        raise click.Abort()

    monkeypatch.setattr("click.confirm", abort)

    def call() -> None:
        confirm_or_require_yes(
            "Submit extend segments?",
            action="submit extend segments",
            yes=False,
            is_json=False,
        )

    with pytest.raises(click.Abort):
        run_guarded(KEY, ("video", "extend", UUID, "a cat"), call)
    assert _rows() == []


def test_unproven_abort_leaves_the_key_running() -> None:
    def call() -> None:
        raise click.Abort()

    with pytest.raises(click.Abort):
        run_guarded(KEY, ("image", "t2i", "a cat"), call)
    assert _rows()[0][2] == "running"


def test_same_key_with_another_request_is_refused(runner: CliRunner, tmp_path: Path) -> None:
    client = _make_t2i_client(images=[_make_generated_image(media_name="m1")])
    common = [
        "image",
        "t2i",
        "--out",
        str(tmp_path / "out"),
        "--json",
        "--idempotency-key",
        KEY,
    ]
    with _t2i_running(client, tmp_path):
        first = runner.invoke(main, [*common, "a cat"], catch_exceptions=False)
        second = runner.invoke(main, [*common, "a dog"], catch_exceptions=False)

    assert first.exit_code == 0, first.output
    assert second.exit_code == 2, second.output
    payload = json.loads(second.stdout)
    assert payload["status"] == "fail"
    assert "Idempotency Key Reused" in payload["error"]["detail"]
    client.generate_image.assert_awaited_once()


def test_failed_outcome_replays_the_recorded_error(runner: CliRunner, tmp_path: Path) -> None:
    client = _make_t2i_client()
    client.generate_image = AsyncMock(side_effect=ContentPolicyError("blocked by policy"))
    args = [
        "image",
        "t2i",
        "a cat",
        "--out",
        str(tmp_path / "out"),
        "--json",
        "--idempotency-key",
        KEY,
    ]
    with _t2i_running(client, tmp_path):
        first = runner.invoke(main, args, catch_exceptions=False)
        second = runner.invoke(main, args, catch_exceptions=False)

    assert first.exit_code == 5, first.output
    assert second.exit_code == 5, second.output
    first_payload = json.loads(first.stdout)
    second_payload = json.loads(second.stdout)
    assert first_payload["status"] == "fail"
    assert second_payload == first_payload | {"idempotent_replay": True}
    client.generate_image.assert_awaited_once()
    assert _rows()[0][2] == "failed"


def test_a_crash_leaves_the_key_running_and_a_repeat_never_resubmits(
    runner: CliRunner, tmp_path: Path
) -> None:
    client = _make_t2i_client(images=[_make_generated_image(media_name="m1")])
    args = [
        "image",
        "t2i",
        "a cat",
        "--out",
        str(tmp_path / "out"),
        "--idempotency-key",
        KEY,
    ]
    with (
        patch("gflow_cli.cli_image._resolve_profile", side_effect=RuntimeError("boom")),
        patch("gflow_cli.cli_image.FlowApiClient", return_value=client),
    ):
        crashed = runner.invoke(main, args)
    assert crashed.exit_code == 1
    assert _rows()[0][2] == "running"

    with _t2i_running(client, tmp_path):
        repeat = runner.invoke(main, args, catch_exceptions=False)
    assert repeat.exit_code == 2, repeat.output
    assert "did not record an outcome" in repeat.output
    client.generate_image.assert_not_awaited()


def test_pre_submit_usage_error_frees_the_key(runner: CliRunner, tmp_path: Path) -> None:
    refused = runner.invoke(
        main,
        ["video", "t2v", "a cat", "--ui-mode", "agentic", "--idempotency-key", KEY],
        catch_exceptions=False,
    )
    assert refused.exit_code == 2, refused.output
    assert _rows() == []

    client = _make_t2i_client(images=[_make_generated_image(media_name="m1")])
    with _t2i_running(client, tmp_path):
        accepted = runner.invoke(
            main,
            [
                "image",
                "t2i",
                "a cat",
                "--out",
                str(tmp_path / "out"),
                "--idempotency-key",
                KEY,
            ],
            catch_exceptions=False,
        )
    assert accepted.exit_code == 0, accepted.output
    client.generate_image.assert_awaited_once()


def test_invalid_key_is_refused_in_json(runner: CliRunner) -> None:
    result = runner.invoke(
        main,
        ["image", "t2i", "a cat", "--json", "--idempotency-key", "   "],
        catch_exceptions=False,
    )
    assert result.exit_code == 2, result.output
    payload = json.loads(result.stdout)
    assert payload["error"]["title"] == "Idempotency Key Refused"
    assert "1 to 255 characters" in payload["error"]["detail"]
    assert payload["error"]["charged"] == "no"
    assert _rows() == []


def test_key_on_a_non_generation_command_is_refused(runner: CliRunner) -> None:
    result = runner.invoke(
        main,
        ["credits", "user", "--idempotency-key", KEY],
        catch_exceptions=False,
    )
    assert result.exit_code == 2, result.output
    assert "--idempotency-key exists for" in result.output


def test_bridge_and_mode_verb_share_one_key(runner: CliRunner, tmp_path: Path) -> None:
    client = _make_t2i_client(images=[_make_generated_image(media_name="m1")])
    base = ["--out", str(tmp_path / "out"), "--json", "--idempotency-key", KEY]
    with _t2i_running(client, tmp_path):
        first = runner.invoke(main, ["image", "generate", "a cat", *base], catch_exceptions=False)
        second = runner.invoke(main, ["image", "t2i", "a cat", *base], catch_exceptions=False)

    assert first.exit_code == 0, first.output
    assert second.exit_code == 0, second.output
    assert json.loads(second.stdout)["idempotent_replay"] is True
    client.generate_image.assert_awaited_once()


def test_video_t2v_repeat_skips_the_generator(runner: CliRunner, tmp_path: Path) -> None:
    with (
        patch("gflow_cli.cli_video._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_video._make_provider_dir", return_value=tmp_path / "prof"),
        patch("gflow_cli.cli_video._run_t2v", new_callable=AsyncMock) as run,
    ):
        args = ["video", "t2v", "a golden sunset", "--idempotency-key", KEY]
        first = runner.invoke(main, args, catch_exceptions=False)
        second = runner.invoke(main, args, catch_exceptions=False)

    assert first.exit_code == 0, first.output
    assert second.exit_code == 0, second.output
    run.assert_awaited_once()
    assert "idempotent replay" in second.stderr


def test_same_key_without_a_context_only_flag_is_refused(runner: CliRunner, tmp_path: Path) -> None:
    with (
        patch("gflow_cli.cli_video._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_video._make_provider_dir", return_value=tmp_path / "prof"),
        patch("gflow_cli.cli_video._run_t2v", new_callable=AsyncMock) as run,
    ):
        first = runner.invoke(
            main,
            ["video", "t2v", "a golden sunset", "--no-max-credits", "--idempotency-key", KEY],
            catch_exceptions=False,
        )
        second = runner.invoke(
            main,
            ["video", "t2v", "a golden sunset", "--idempotency-key", KEY],
            catch_exceptions=False,
        )

    assert first.exit_code == 0, first.output
    assert second.exit_code == 2, second.output
    assert "Idempotency Key Reused" in second.output
    run.assert_awaited_once()


def test_context_only_options_count_for_idempotency_not_for_the_request_key() -> None:
    plain_request, plain_given = canonical_request_and_args(["video", "t2v", "x"])
    plain_fingerprint = _fingerprint(plain_request, plain_given, "default")
    for argv, name, value in (
        (["video", "t2v", "x", "--no-max-credits"], "no_max_credits", True),
        (["video", "t2v", "x", "--browser-visibility", "headed"], "browser_visibility", "headed"),
    ):
        request, given = canonical_request_and_args(argv)
        assert given[name] == value
        assert name not in plain_given
        assert request == plain_request
        assert _fingerprint(request, given, "default") != plain_fingerprint


def test_video_edit_repeat_skips_the_edit(runner: CliRunner, tmp_path: Path) -> None:
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom")
    with (
        patch("gflow_cli.cli_video_edit._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_video_edit._make_provider_dir", return_value=tmp_path / "prof"),
        patch("gflow_cli.cli_video_edit.resolve_extend_project", return_value=UUID),
        patch("gflow_cli.cli_video_edit.check_request_models", return_value=None),
        patch("gflow_cli.cli_video_edit._edit_and_report", new_callable=AsyncMock) as edit_run,
    ):
        args = [
            "video",
            "edit",
            str(clip),
            "golden lantern glow",
            "--idempotency-key",
            KEY,
        ]
        first = runner.invoke(main, args, catch_exceptions=False)
        second = runner.invoke(main, args, catch_exceptions=False)

    assert first.exit_code == 0, first.output
    assert second.exit_code == 0, second.output
    edit_run.assert_awaited_once()


def test_dry_run_bypasses_the_guard(tmp_path: Path) -> None:
    ran: list[bool] = []

    def call() -> str:
        ran.append(True)
        return "planned"

    result = run_guarded(KEY, ("video", "extend", UUID, "a cat", "--dry-run"), call)
    assert result == "planned"
    assert ran == [True]
    assert _rows() == []


def test_every_supported_command_callback_is_guarded() -> None:
    from gflow_cli import canonical
    from gflow_cli.cli_idempotency import _command_at

    for path in sorted(canonical.SUPPORTED):
        command = _command_at(main, path)
        assert command is not None, path
        assert getattr(command.callback, "_gflow_idempotent_generation", False), path


def test_two_processes_claim_exactly_one_row(tmp_path: Path) -> None:
    db = tmp_path / "catalog.db"
    with DataStore.open(db):
        pass
    fingerprint = "f" * 64
    barrier = threading.Barrier(2)
    results: list[tuple[bool, str]] = []

    def worker() -> None:
        with DataStore.open(db) as store:
            barrier.wait()
            inserted, record = CliIdempotencyRepository(store).claim(key_id_of(KEY), fingerprint)
            results.append((inserted, record.status))

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sorted(inserted for inserted, _ in results) == [False, True]
    assert all(status == "running" for _, status in results)
