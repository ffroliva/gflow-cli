"""The e2e skip helpers skip only on the signals of a missing precondition, never a bug."""

from __future__ import annotations

import json
import sqlite3
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from gflow_cli.api.transports.batchexecute import UNUSUAL_ACTIVITY_REASON
from gflow_cli.api.transports.migrated_video_upscale import (
    _unavailable_error as _menu_unavailable_error,  # pyright: ignore[reportPrivateUsage]
)
from gflow_cli.errors import (
    FlowHostMigratedError,
    UpscaleUnavailableError,
    WafRejectionError,
    WireFormatError,
)
from tests.e2e._redacted_env import RedactedEnv
from tests.e2e.conftest import (
    MODEL_ACCESS_DENIED,
    NANO_PRO_NOT_OFFERED,
    OMNI_AT_720P,
    add_saved_short_side,
    skip_if_1080p_refused_on_plan,
    skip_if_nano_pro_unavailable,
    skip_if_refused_and_scale_disabled,
    skip_if_run_refused_model,
    skip_on_migrated_host,
)


def _raising(exc: Exception):  # noqa: ANN202 - a throwaway coroutine factory
    @skip_on_migrated_host
    async def body() -> None:
        raise exc

    return body


async def test_the_migrated_host_error_skips() -> None:
    with pytest.raises(pytest.skip.Exception):
        await _raising(FlowHostMigratedError(detail="moved"))()


async def test_a_retired_labs_rpc_skips() -> None:
    exc = WireFormatError(detail="Flow RPCs have been deprecated and disabled. Flow has migrated.")
    with pytest.raises(pytest.skip.Exception):
        await _raising(exc)()


async def test_any_other_wire_error_still_fails() -> None:
    with pytest.raises(WireFormatError):
        try:
            await _raising(WireFormatError(detail="missing key 'workflows'"))()
        except pytest.skip.Exception:
            pytest.fail("a wire error that is not a retired RPC was skipped")


def _proc(returncode: int, stderr: str) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], returncode, stdout="", stderr=stderr)


def test_a_model_access_refusal_skips_a_failed_run() -> None:
    with pytest.raises(pytest.skip.Exception, match=MODEL_ACCESS_DENIED):
        skip_if_run_refused_model(_proc(1, f"reason={MODEL_ACCESS_DENIED}"), "nano-pro")


def test_a_successful_run_is_never_skipped() -> None:
    try:
        skip_if_run_refused_model(_proc(0, MODEL_ACCESS_DENIED), "nano-pro")
    except pytest.skip.Exception:
        pytest.fail("a successful run was skipped")


def test_any_other_failure_is_not_skipped() -> None:
    try:
        skip_if_run_refused_model(_proc(1, "PUBLIC_ERROR_UNSAFE_GENERATION"), "nano-pro")
    except pytest.skip.Exception:
        pytest.fail("a failure that is not a model-access refusal was skipped")


_PICKER = f"{NANO_PRO_NOT_OFFERED} on the migrated host; offered: "


def test_a_picker_with_no_pro_entry_skips_and_names_what_it_offered() -> None:
    reply = _PICKER + "Nano Banana 2 Lite, Nano Banana 3 -> Choose one... Docs: Pro tips"
    with pytest.raises(pytest.skip.Exception, match="Nano Banana 2 Lite, Nano Banana 3$"):
        skip_if_nano_pro_unavailable(True, reply)


def test_a_picker_refusal_wrapped_across_lines_still_skips() -> None:
    wrapped = _PICKER.replace(" matched ", "\n  matched ") + "Nano\nBanana 3"
    with pytest.raises(pytest.skip.Exception):
        skip_if_nano_pro_unavailable(True, wrapped)


def test_a_picker_that_lists_a_pro_entry_is_drift_not_a_skip() -> None:
    try:
        skip_if_nano_pro_unavailable(True, _PICKER + "Nano Banana Pro v2, Nano Banana 3")
    except pytest.skip.Exception:
        pytest.fail("a picker that lists a Pro entry was skipped; that is selector drift")


def test_a_completed_nano_pro_run_is_never_skipped() -> None:
    try:
        skip_if_nano_pro_unavailable(False, _PICKER + "Nano Banana 3")
    except pytest.skip.Exception:
        pytest.fail("a completed run was skipped")


def test_the_mcp_json_reply_ends_the_offered_list_at_its_quote() -> None:
    reply = '{"detail": "' + _PICKER + 'Nano Banana 3", "remediation_hint": "Pro"}'
    with pytest.raises(pytest.skip.Exception, match="Nano Banana 3$"):
        skip_if_nano_pro_unavailable(True, reply)


def test_a_direct_access_refusal_skips_a_failed_nano_pro_run() -> None:
    with pytest.raises(pytest.skip.Exception, match=MODEL_ACCESS_DENIED):
        skip_if_nano_pro_unavailable(True, f"reason: {MODEL_ACCESS_DENIED}")


@pytest.mark.parametrize(
    "offered",
    ["", "Nano Banana 3, " * 30 + "Nano Banana Pro", "Nano-Banana PRO"],
    ids=["empty-list", "pro-past-200-chars", "relabelled-uppercase"],
)
def test_a_picker_miss_that_may_be_drift_is_not_skipped(offered: str) -> None:
    try:
        skip_if_nano_pro_unavailable(True, _PICKER + offered)
    except pytest.skip.Exception:
        pytest.fail(f"skipped a picker miss that may be selector drift: {offered!r}")


_DIRECT = f"Flow refused the 1080p upscale of m ({MODEL_ACCESS_DENIED}, gRPC 7)"


@pytest.mark.parametrize(
    "error",
    [
        UpscaleUnavailableError(detail=_DIRECT, route="batchexecute:p0UkFb"),
        _menu_unavailable_error("1080p"),
    ],
    ids=["direct_model_access_denied", "menu_disabled_on_plan"],
)
def test_a_named_1080p_plan_refusal_skips(error: UpscaleUnavailableError) -> None:
    with pytest.raises(pytest.skip.Exception):
        skip_if_1080p_refused_on_plan(error.to_problem_details())


@pytest.mark.parametrize(
    "problem",
    [
        None,
        WafRejectionError(detail=f"{UNUSUAL_ACTIVITY_REASON} twice; 1080p").to_problem_details(),
        UpscaleUnavailableError(
            detail="Flow refused the 1080p upscale of m (PUBLIC_ERROR_X, gRPC 9)", route="r"
        ).to_problem_details(),
        _menu_unavailable_error("4k").to_problem_details(),
    ],
    ids=["success", "unusual_activity", "other_refusal", "other_scale"],
)
def test_anything_else_does_not_skip(problem: object) -> None:
    try:
        skip_if_1080p_refused_on_plan(problem)
    except pytest.skip.Exception:
        pytest.fail(f"skipped a problem that is not a named 1080p plan refusal: {problem!r}")


_WAF = WafRejectionError(detail="PUBLIC_ERROR_UNUSUAL_ACTIVITY").to_problem_details()
_ENV = {"GFLOW_CLI_PROFILE": "p"}


def _menu_lists(monkeypatch: pytest.MonkeyPatch, *items: tuple[str, bool]) -> None:
    async def read(env: object, project_id: str, media_id: str) -> list[tuple[str, bool]]:
        return list(items)

    monkeypatch.setattr("tests.e2e.conftest._download_menu", read)


def _assert_no_skip(error: object) -> None:
    try:
        skip_if_refused_and_scale_disabled(error, _ENV, "project", "media", "1080p")
    except pytest.skip.Exception as skipped:
        pytest.fail(f"skipped: {skipped}")


@pytest.mark.parametrize(
    "detail", ["HTTP 403", f"{UNUSUAL_ACTIVITY_REASON}_OTHER", f"NOT_{UNUSUAL_ACTIVITY_REASON}"]
)
def test_a_403_requires_the_exact_refusal_reason(
    monkeypatch: pytest.MonkeyPatch, detail: str
) -> None:
    _menu_lists(monkeypatch, ("720p Original size", False), ("1080p Upscaled", True))
    _assert_no_skip(WafRejectionError(detail=detail, status=403).to_problem_details())


def test_a_refused_scale_flows_menu_disables_skips(monkeypatch: pytest.MonkeyPatch) -> None:
    _menu_lists(monkeypatch, ("720p Original size", False), ("1080p Upscaled", True))
    with pytest.raises(pytest.skip.Exception, match="1080p disabled"):
        skip_if_refused_and_scale_disabled(_WAF, _ENV, "project", "media", "1080p")


@pytest.mark.parametrize(
    "items",
    [
        [("1080p Upscaled", False)],
        [("1080p", False), ("1080p", True)],
        [("720p Original size", False), ("720p Upscaled", True)],
        [("1080p Upscaled", True)],
        [],
    ],
    ids=["offered", "ambiguous", "not-listed", "nothing-enabled", "empty"],
)
def test_a_refused_scale_the_menu_does_not_disable_stays_a_failure(
    items: list[tuple[str, bool]], monkeypatch: pytest.MonkeyPatch
) -> None:
    _menu_lists(monkeypatch, *items)
    _assert_no_skip(_WAF)


@pytest.mark.parametrize("adapter", ["cli", "mcp"])
@pytest.mark.parametrize(
    ("states", "charged", "action", "after", "skips", "attempts"),
    [
        ((False, True), "no", "retry", 5, False, 2),
        ((True, False), "no", "retry", 5, False, 2),
        ((None, True), "no", "retry", 5, False, 2),
        ((True, True), "no", "retry", 5, True, 1),
        ((True, True), "maybe", "retry", 5, False, 1),
        ((False, True), "no", "wait", 5, False, 1),
        ((None, True), "no", "wait", 5, False, 1),
        ((True, True), "no", "wait", 5, True, 1),
        ((True, True), "no", "wait", 4, False, 1),
    ],
)
def test_direct_upscale_skip_requires_all_candidates_disabled(
    adapter: str,
    states: tuple[bool | None, bool | None],
    charged: str,
    action: str,
    after: int,
    skips: bool,
    attempts: int,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from tests.e2e import test_direct_upscale_scales_e2e as direct

    env = RedactedEnv(_ENV, GFLOW_CLI_DB_PATH="unused", GFLOW_CLI_OUTPUT_DIR=str(tmp_path))
    rows = [("a", "p"), ("b", "q")]
    monkeypatch.setattr(direct, "_real_rows", lambda *_: rows)
    monkeypatch.setattr(direct, "_seed", lambda *_: None)
    balance = Mock(side_effect=[5, after])
    monkeypatch.setattr(direct, "_balance", balance)

    async def menu(env: object, project: str, media: str) -> list[tuple[str, bool]]:
        state = states[rows.index((media, project))]
        return [("720p", False)] + ([] if state is None else [("1080p", state)])

    monkeypatch.setattr("tests.e2e.conftest._download_menu", menu)
    error = {**_WAF, "charged": charged, "next_action": action, "retryable": action == "retry"}
    result = {"status": "error", "error": error}
    cli = Mock(return_value=subprocess.CompletedProcess([], 10, json.dumps(result), ""))
    mcp = AsyncMock(return_value=result)
    monkeypatch.setattr(direct, "_gflow", cli)
    monkeypatch.setattr(direct.mcp_tools, "gflow_upscale_video", mcp)
    with pytest.raises((pytest.skip.Exception, pytest.fail.Exception)) as raised:
        if adapter == "cli":
            direct.test_cli_upscale_goes_direct(
                "1080p_portrait_or_long", env, monkeypatch, tmp_path
            )
        else:
            direct.test_mcp_upscale_goes_direct("1080p_portrait_or_long", env, monkeypatch)
    assert isinstance(raised.value, pytest.skip.Exception) is skips
    assert cli.call_count + mcp.call_count == attempts
    if skips or after != 5:
        assert balance.call_count == 2
    if after != 5:
        assert "balance" in str(raised.value)
    elif action == "wait" and not skips:
        assert UNUSUAL_ACTIVITY_REASON in str(raised.value)


@pytest.mark.parametrize(
    "error", [None, WireFormatError(detail="drift").to_problem_details()], ids=["ok", "drift"]
)
def test_anything_but_a_refusal_never_reads_the_menu(
    error: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def read(env: object, project_id: str, media_id: str) -> list[tuple[str, bool]]:
        raise AssertionError("the menu was read")

    monkeypatch.setattr("tests.e2e.conftest._download_menu", read)
    _assert_no_skip(error)


def test_only_clips_saved_at_720p_or_more_are_1080p_candidates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sizes = {b"360p": (640, 360), b"720p": (720, 1280), b"unreadable": None}
    monkeypatch.setattr(
        "gflow_cli.api.transports.migrated_video_upscale.mp4_track_dimensions", sizes.__getitem__
    )
    with sqlite3.connect(":memory:") as conn:
        conn.execute("CREATE TABLE assets (id INTEGER, model TEXT)")
        conn.execute("CREATE TABLE local_files (asset_id INTEGER, path TEXT)")
        for asset_id, content in enumerate([*sizes, b"gone"]):
            path = tmp_path / str(asset_id)
            if content != b"gone":
                path.write_bytes(content)
            conn.execute("INSERT INTO assets VALUES (?, 'omni_1_2_flash')", (asset_id,))
            conn.execute("INSERT INTO local_files VALUES (?, ?)", (asset_id, str(path)))
        conn.execute("INSERT INTO assets VALUES (9, 'omni_1_2_flash')")  # never downloaded
        add_saved_short_side(conn)
        rows = conn.execute(f"SELECT id FROM assets WHERE 1 {OMNI_AT_720P}").fetchall()
    assert rows == [(1,)]
