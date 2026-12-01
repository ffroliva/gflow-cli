"""`charged`, `next_action` and `operation_id` on every error envelope (#1201).

Two questions an automation pipeline must answer without reading prose: *was I
charged?* and *what do I do next?* Every class in ``EXIT_CODE_MAP`` declares its own
answer; raise sites may override it; ``retryable`` must never contradict
``next_action`` — not on a class, and not on an instance whose raise site flipped
``retryable`` either way.
"""

from __future__ import annotations

import importlib
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from gflow_cli.errors import (
    CHARGED_VALUES,
    EXIT_CODE_MAP,
    NEXT_ACTION_VALUES,
    RETRY_ACTIONS,
    RETRYABLE_ERRORS,
    ChainPartialError,
    CreditCapExceededError,
    GFlowError,
    MediaAttributionError,
    MediaDownloadError,
    RateLimitError,
    TransportTimeoutError,
    is_retryable,
)
from gflow_cli.json_output import error_payload, exit_code_for, unexpected_payload

_DOC = Path(__file__).resolve().parents[1] / "docs" / "ERRORS.md"


_SRC = Path(__file__).resolve().parents[1] / "src" / "gflow_cli"


def _import_error_modules() -> None:
    """Import every module that subclasses an ``errors.py`` class, so the walk below sees
    those classes whatever other tests ran first (#1663)."""
    names = set(re.findall(r"^class (\w+)\(", (_SRC / "errors.py").read_text("utf-8"), re.M))
    base = re.compile(r"^class \w+\((?:\w+\.)?(\w+)\)", re.M)
    for path in _SRC.rglob("*.py"):
        if path.name != "errors.py" and names & set(base.findall(path.read_text("utf-8"))):
            parts = path.relative_to(_SRC).with_suffix("").parts
            importlib.import_module(".".join(("gflow_cli", *parts)).removesuffix(".__init__"))


def _all_error_classes() -> list[type[GFlowError]]:
    _import_error_modules()
    seen: list[type[GFlowError]] = []
    stack: list[type[GFlowError]] = [GFlowError]
    while stack:
        cls = stack.pop()
        if cls not in seen:
            seen.append(cls)
            stack.extend(cls.__subclasses__())
    # Shipped classes only: other test modules define throwaway subclasses.
    return [c for c in seen if c.__module__.startswith("gflow_cli")]


def _bare(cls: type[GFlowError], retryable: bool | None) -> GFlowError:
    """An instance of *cls* built through the base constructor, so classes with their own
    required arguments (``BatchPartialError``…) can be checked the same way."""
    exc = cls.__new__(cls)
    GFlowError.__init__(exc, "detail", retryable=retryable)
    return exc


_SUBCLASSES = [c for c in _all_error_classes() if c is not GFlowError]


def test_the_walk_sees_error_classes_defined_outside_errors_py() -> None:
    # Run alone, the walk must still see them (#1663): no other test imports their modules.
    names = {c.__name__ for c in _SUBCLASSES}
    assert {"CharacterNotFoundError", "RelaunchFailed"} <= names


@pytest.mark.parametrize("cls", _SUBCLASSES, ids=lambda c: c.__name__)
def test_every_subclass_declares_its_own_defaults(cls: type[GFlowError]) -> None:
    # Own __dict__, not inheritance: a class added without a decision fails here.
    assert cls.__dict__.get("charged") in CHARGED_VALUES, cls.__name__
    assert cls.__dict__.get("next_action") in NEXT_ACTION_VALUES, cls.__name__


def test_every_mapped_class_is_covered() -> None:
    assert set(EXIT_CODE_MAP) <= set(_SUBCLASSES)


def test_credit_cap_problem_details_contains_quote_and_limit() -> None:
    details = CreditCapExceededError(quoted=8, max_credits=4).to_problem_details()
    assert (
        details.items()
        >= {
            "type": "https://gflow-cli.dev/errors/credit-cap-exceeded",
            "title": "Credit cap exceeded",
            "status": 422,
            "detail": "Flow quoted 8 credits, exceeding the maximum of 4.",
            "charged": "no",
            "next_action": "fix_input",
            "quoted": 8,
            "max_credits": 4,
        }.items()
    )


def test_credit_cap_problem_details_keeps_unreadable_quote() -> None:
    error = CreditCapExceededError(quoted=None, max_credits=4)
    assert error.quoted is None
    assert error.to_problem_details()["quoted"] is None


@pytest.mark.parametrize("cls", _SUBCLASSES, ids=lambda c: c.__name__)
def test_declared_next_action_agrees_with_retryable_errors(cls: type[GFlowError]) -> None:
    """The resolver cannot hide a bad declaration: the class default itself must agree."""
    assert (cls.next_action in RETRY_ACTIONS) is issubclass(cls, RETRYABLE_ERRORS), cls.__name__


@pytest.mark.parametrize("cls", _all_error_classes(), ids=lambda c: c.__name__)
@pytest.mark.parametrize("retryable", [None, True, False])
def test_retryable_agrees_with_next_action(cls: type[GFlowError], retryable: bool | None) -> None:
    exc = _bare(cls, retryable)
    pd = exc.to_problem_details()
    assert pd["charged"] in CHARGED_VALUES
    assert (pd["next_action"] in RETRY_ACTIONS) is is_retryable(exc)


def test_agreement_survives_a_post_construction_flip() -> None:
    """``client.py`` sets ``exc.retryable = False`` after building the error."""
    exc = TransportTimeoutError("poll")
    assert exc.to_problem_details()["next_action"] == "retry"
    exc.retryable = False
    assert exc.to_problem_details()["next_action"] not in RETRY_ACTIONS


def test_a_raise_site_override_is_emitted() -> None:
    exc = TransportTimeoutError("x", charged="yes", next_action="reconcile", operation_id="op-1")
    pd = exc.to_problem_details()
    assert (pd["charged"], pd["next_action"], pd["operation_id"]) == ("yes", "reconcile", "op-1")
    assert is_retryable(exc) is False


def test_operation_id_is_absent_when_there_is_none() -> None:
    assert "operation_id" not in TransportTimeoutError("x").to_problem_details()


def test_rate_limit_says_retry_after() -> None:
    assert RateLimitError("quota").to_problem_details()["next_action"] == "retry_after"


def test_rate_limit_emits_its_retry_after_seconds() -> None:
    assert RateLimitError("quota", retry_after=30.0).to_problem_details()["retry_after"] == 30.0
    assert "retry_after" not in RateLimitError("quota").to_problem_details()


class TestChainPartial:
    def test_a_chain_that_failed_before_any_clip_is_not_proven_billed(self) -> None:
        pd = ChainPartialError("link 0 failed", partial_results=[]).to_problem_details()
        assert (pd["charged"], pd["next_action"]) == ("maybe", "reconcile")

    def test_completed_links_were_billed(self, tmp_path: Path) -> None:
        pd = ChainPartialError("x", partial_results=[tmp_path / "a.mp4"]).to_problem_details()
        assert (pd["charged"], pd["next_action"]) == ("yes", "reconcile")


def test_media_attribution_is_not_assumed_billed() -> None:
    """Its canonical raise sites are image paths, which spend no credits."""
    assert MediaAttributionError("ambiguous").to_problem_details()["charged"] == "maybe"


def test_profile_lock_says_wait() -> None:
    from gflow_cli.errors import ProfileLockedError

    assert ProfileLockedError.next_action == "wait"


@pytest.mark.asyncio
async def test_a_failed_asset_write_after_generation_is_reconciled(tmp_path: Path) -> None:
    from gflow_cli.storage import write_asset_async

    blocker = tmp_path / "file"
    blocker.write_bytes(b"")
    with pytest.raises(GFlowError) as info:
        await write_asset_async(blocker / "sub" / "out.mp4", b"data")  # parent is a file
    pd = info.value.to_problem_details()
    assert (pd["charged"], pd["next_action"]) == ("maybe", "reconcile")


class TestMediaDownload:
    def test_billed_clip_download_is_charged_and_reconciled(self) -> None:
        """The issue's own example: a download that fails after a successful poll."""
        pd = MediaDownloadError(
            media_id="m-1", detail="HTTP 403", retryable=False
        ).to_problem_details()
        assert (pd["charged"], pd["next_action"], pd["operation_id"]) == ("yes", "reconcile", "m-1")

    def test_free_recovery_read_stays_a_plain_retry(self) -> None:
        """`gflow data download` builds it without `retryable`: nothing is billed there."""
        pd = MediaDownloadError(media_id="m-1", detail="reset").to_problem_details()
        assert (pd["charged"], pd["next_action"], pd["operation_id"]) == ("no", "retry", "m-1")


class TestCliJson:
    def test_error_payload_carries_the_members(self) -> None:
        err = error_payload(RateLimitError("quota"))["error"]
        assert err["charged"] == "no"
        assert err["next_action"] == "retry_after"
        assert err["retryable"] is True
        assert err["docs"] == "gflow docs account-safety"

    def test_unexpected_payload_carries_the_members(self) -> None:
        err = unexpected_payload()["error"]
        assert (err["charged"], err["next_action"]) == ("maybe", "none")
        assert err["docs"] == "gflow docs debugging"


class TestMcp:
    def test_gflow_error_dict_carries_the_same_members(self) -> None:
        from gflow_cli.mcp.tools import _gflow_error_dict  # pyright: ignore[reportPrivateUsage]

        exc = MediaDownloadError(media_id="m-1", retryable=False)
        mcp = _gflow_error_dict(exc)
        cli = error_payload(exc)["error"]
        for key in ("charged", "next_action", "operation_id", "retryable"):
            assert mcp[key] == cli[key], key
        assert cli["docs"] == "gflow docs errors"
        assert mcp["docs"] == "gflow://docs/errors"

    def test_masked_unexpected_dict_carries_the_members(self) -> None:
        from gflow_cli.mcp.tools import (
            _masked_unexpected_dict,  # pyright: ignore[reportPrivateUsage]
        )

        masked: dict[str, Any] = _masked_unexpected_dict(RuntimeError("boom"))
        assert (masked["charged"], masked["next_action"]) == ("maybe", "none")
        assert masked["docs"] == "gflow://docs/debugging"


def _doc_rows() -> dict[str, tuple[str, str, str]]:
    """``type`` -> (exit, charged, next_action) for every row of the table."""
    return {
        m[1]: (m[2], m[3], m[4])
        for m in re.finditer(
            r"^\| `(https://gflow-cli\.dev/errors/[a-z0-9-]+)` \| [^|]+ \| (\S+) \| "
            r"`(\w+)` \| `(\w+)` \|$",
            _DOC.read_text(encoding="utf-8"),
            flags=re.MULTILINE,
        )
    }


def test_errors_doc_lists_every_type_uri() -> None:
    rows = _doc_rows()
    missing = [
        c.__name__
        for c in _all_error_classes()
        if c.problem_type != "about:blank" and c.problem_type not in rows
    ]
    assert not missing, f"docs/ERRORS.md is missing: {missing}"


@pytest.mark.parametrize(
    "cls", [c for c in _SUBCLASSES if c.problem_type != "about:blank"], ids=lambda c: c.__name__
)
def test_errors_doc_row_matches_what_the_class_emits(cls: type[GFlowError]) -> None:
    exc = _bare(cls, None)
    pd = exc.to_problem_details()
    expected = (str(exit_code_for(exc)), pd["charged"], pd["next_action"])
    assert _doc_rows()[cls.problem_type] == expected, cls.__name__


def _hand_built_envelopes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[dict[str, Any]]:
    """Every envelope built by hand instead of from a GFlowError (MCP, worker queue)."""
    from gflow_cli.data.store import DataStore
    from gflow_cli.mcp import tools
    from gflow_cli.profile_store import NoDefaultProfileError, NoProfilesError
    from gflow_cli.worker.queue import _recovery_error  # pyright: ignore[reportPrivateUsage]

    missing_db = tmp_path / "missing_task.db"
    with DataStore.open(missing_db):
        pass
    invalid = tools._adapt_tools([{"options": {}}])  # pyright: ignore[reportPrivateUsage]
    assert isinstance(invalid, dict)
    out: list[dict[str, Any]] = [
        tools._masked_unexpected_dict(RuntimeError("x")),  # pyright: ignore[reportPrivateUsage]
        tools._bad_param("Bad", "bad")["error"],  # pyright: ignore[reportPrivateUsage]
        invalid["error"],
        tools.task_payload("default", "missing-task", missing_db)["error"],
        _recovery_error("indeterminate", "crash"),
        _recovery_error("failed", "crash"),
        _recovery_error("failed", "cancelled"),
    ]
    for exc in (NoProfilesError(), NoDefaultProfileError(["a", "b"])):

        def _raise(_flag: Any, exc: Exception = exc) -> str:
            raise exc

        monkeypatch.setattr(tools, "resolve_profile", _raise)
        resolved: Any = tools._resolve_and_validate_profile("default")  # pyright: ignore[reportPrivateUsage]
        out.append(resolved["error"])
    monkeypatch.setattr(tools, "resolve_profile", lambda _flag: "ghost")
    monkeypatch.setattr(
        tools,
        "get_settings",
        lambda: SimpleNamespace(profile_subdir=lambda name: tmp_path / "missing" / name),
    )
    resolved = tools._resolve_and_validate_profile("ghost")  # pyright: ignore[reportPrivateUsage]
    out.append(resolved["error"])
    # The CLI's --json twins of the same failures (#1589).
    from gflow_cli.json_output import preflight_payload

    for kind in ("no-profile", "no-default-profile", "bad-parameter"):
        out.append(preflight_payload("x", kind=kind, cls="X")["error"])
    return out


_EXPECTED_HAND_BUILT = {
    "https://gflow-cli.dev/errors/unknown": ("maybe", "none"),
    "https://gflow-cli.dev/errors/bad-parameter": ("no", "fix_input"),
    "https://gflow-cli.dev/errors/indeterminate-outcome": ("maybe", "reconcile"),
    "https://gflow-cli.dev/errors/daemon-recovery": ("no", "retry"),
    "https://gflow-cli.dev/errors/cancelled": ("no", "none"),
    "https://gflow-cli.dev/errors/no-profile": ("no", "reauth"),
    "https://gflow-cli.dev/errors/no-default-profile": ("no", "fix_input"),
}


def test_hand_built_envelopes_carry_the_members_and_their_doc_rows(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from gflow_cli import docs_catalog

    rows = _doc_rows()
    envelopes = _hand_built_envelopes(monkeypatch, tmp_path)
    assert {e["type"] for e in envelopes} == set(_EXPECTED_HAND_BUILT)
    for env in envelopes:
        assert env.get("type"), env
        got = (env.get("charged"), env.get("next_action"))
        assert got == _EXPECTED_HAND_BUILT[env["type"]], env["type"]
        assert env["retryable"] is (env["next_action"] in RETRY_ACTIONS), env["type"]
        assert env["type"] in rows, env["type"]
        assert rows[env["type"]][1:] == got, env["type"]
        docs_ptr = env.get("docs", "")
        assert docs_ptr.startswith(("gflow docs ", "gflow://docs/")), env
        topic_slug = docs_ptr.removeprefix("gflow docs ").removeprefix("gflow://docs/")
        assert docs_catalog.resolve(topic_slug).slug == topic_slug


@pytest.mark.parametrize(
    ("uri", "expected"),
    [
        ("https://gflow-cli.dev/errors/profile-marker-missing", ("no", "reauth")),
        ("https://gflow-cli.dev/errors/cookie-store-unreadable", ("no", "reauth")),
        ("https://gflow-cli.dev/errors/profile-unavailable", ("no", "retry")),
        ("https://gflow-cli.dev/errors/verification-error", ("no", "retry")),
    ],
)
def test_auth_status_uris_are_documented(uri: str, expected: tuple[str, str]) -> None:
    assert _doc_rows()[uri][1:] == expected


def test_attached_submit_evidence_reaches_the_envelope() -> None:
    """A failure after Flow accepted the submit names the accepted media (#1201, #1529).

    ``attach_submit_evidence`` marks the error ``maybe`` / ``reconcile`` and records the
    accepted media on ``completed_media_ids``; the envelope must carry those ids too, or a
    caller told to reconcile has nothing to reconcile against.
    """
    from gflow_cli.api.transports.migrated_composer import attach_submit_evidence
    from gflow_cli.errors import WafRejectionError

    exc = TransportTimeoutError("poll timed out")
    started_ids = ["media-1"]
    attach_submit_evidence(exc, quoted_credits=None, started_ids=started_ids)
    started_ids.clear()
    for env in (exc.to_problem_details(), error_payload(exc)["error"]):
        assert (env["charged"], env["next_action"]) == ("maybe", "reconcile")
        assert env["completed_media_ids"] == ["media-1"]
    # A timeout is retryable by class; after Flow accepted the submit a retry may bill twice.
    assert is_retryable(exc) is False
    assert error_payload(exc)["error"]["retryable"] is False

    refusal = WafRejectionError("refused")
    attach_submit_evidence(refusal, quoted_credits=None, started_ids=["media-2"])
    assert refusal.to_problem_details()["completed_media_ids"] == ["media-2"]


def test_envelope_omits_completed_media_ids_without_accepted_media() -> None:
    exc = TransportTimeoutError("poll timed out")
    assert "completed_media_ids" not in exc.to_problem_details()
    exc.completed_media_ids = []  # type: ignore[attr-defined]
    assert "completed_media_ids" not in exc.to_problem_details()


def test_attached_submit_evidence_keeps_a_user_action() -> None:
    from gflow_cli.api.transports.migrated_composer import attach_submit_evidence

    exc = TransportTimeoutError("x", next_action="reauth")
    attach_submit_evidence(exc, quoted_credits=None, started_ids=["media-1"])
    env = exc.to_problem_details()
    assert (env["charged"], env["next_action"]) == ("maybe", "reauth")
    assert env["completed_media_ids"] == ["media-1"]


def test_attached_submit_evidence_without_accepted_media_changes_nothing() -> None:
    from gflow_cli.api.transports.migrated_composer import attach_submit_evidence

    exc = TransportTimeoutError("x")
    before = exc.to_problem_details()
    attach_submit_evidence(exc, quoted_credits=3, started_ids=[])
    assert exc.to_problem_details() == before
    assert is_retryable(exc) is True


def test_task_payload_rewrites_worker_cli_docs_pointer_to_mcp(tmp_path: Path) -> None:
    from gflow_cli.data.repository import DataRepository
    from gflow_cli.data.store import DataStore
    from gflow_cli.mcp.tools import task_payload
    from gflow_cli.worker.daemon import _error_payload_for  # pyright: ignore[reportPrivateUsage]
    from gflow_cli.worker.queue import QueueRepository

    db_path = tmp_path / "worker.db"
    with DataStore.open(db_path) as store:
        DataRepository(store).upsert_profile("default", tmp_path / "profile")
        repo = QueueRepository(store)
        repo.enqueue_task(
            task_id="t-1",
            profile_name="default",
            task_type="image",
            payload={"prompt": "test"},
        )
        worker_err = _error_payload_for(RateLimitError("429"))
        assert worker_err["docs"] == "gflow docs account-safety"
        repo.update_task_status("t-1", status="failed", error=worker_err)
    res = task_payload("default", "t-1", db_path)
    assert res["status"] == "failed"
    assert res["error"]["docs"] == "gflow://docs/account-safety"


@pytest.mark.asyncio
async def test_auth_status_and_media_trash_envelopes_carry_mcp_docs_pointer() -> None:
    from gflow_cli.auth.verification import FlowSessionOutcome
    from gflow_cli.mcp.auth_status_errors import auth_status_error
    from gflow_cli.mcp.media_trash_tools import gflow_media_trash

    for outcome in (
        FlowSessionOutcome.PROFILE_MARKER_MISSING,
        FlowSessionOutcome.COOKIE_STORE_UNREADABLE,
        FlowSessionOutcome.PROFILE_UNAVAILABLE,
        FlowSessionOutcome.VERIFICATION_ERROR,
    ):
        env = auth_status_error(SimpleNamespace(outcome=outcome, detail="probe detail"))
        assert env is not None
        assert env["docs"] == "gflow://docs/authentication"

    trash_res = await gflow_media_trash(media_id="m-1", confirm=False)
    assert trash_res["status"] == "error"
    assert trash_res["error"]["docs"] == "gflow://docs/errors"


@pytest.mark.asyncio
async def test_all_mcp_error_envelope_producers_emit_valid_mcp_docs_pointer(
    tmp_path: Path,
) -> None:
    from gflow_cli.auth.verification import FlowSessionOutcome
    from gflow_cli.errors import AuthExpiredError
    from gflow_cli.mcp import generation_params
    from gflow_cli.mcp.auth_status_errors import auth_status_error
    from gflow_cli.mcp.media_trash_tools import gflow_media_trash
    from gflow_cli.mcp.resources import MCP_DOC_SLUGS
    from gflow_cli.mcp.tools import (
        _error_payload,
        _gflow_error_dict,
        _masked_unexpected_dict,
        _rate_limited_envelope,
        task_payload,
    )

    envelopes: list[tuple[str, dict[str, Any]]] = [
        ("gflow_error", _error_payload(_gflow_error_dict(AuthExpiredError("expired")))["error"]),
        ("unexpected", _error_payload(_masked_unexpected_dict(RuntimeError("boom")))["error"]),
        ("bad_param", generation_params.bad_param("Bad Param", "bad")["error"]),
        (
            "profile_error",
            generation_params.profile_error(
                "no-profile", "No Profile", "missing", next_action="reauth"
            )["error"],
        ),
        ("rate_limited", _rate_limited_envelope()["error"]),
        ("task_missing", task_payload("default", "missing-id", tmp_path / "missing.db")["error"]),
    ]
    auth_env = auth_status_error(
        SimpleNamespace(outcome=FlowSessionOutcome.VERIFICATION_ERROR, detail="probe")
    )
    assert auth_env is not None
    envelopes.append(("auth_status", auth_env))
    trash_res = await gflow_media_trash(media_id="m-1", confirm=False)
    envelopes.append(("media_trash", trash_res["error"]))

    for label, err in envelopes:
        docs_val = err.get("docs")
        assert isinstance(docs_val, str) and docs_val.startswith("gflow://docs/"), (
            f"{label}: expected gflow://docs/<topic>, got {docs_val!r}"
        )
        slug = docs_val.removeprefix("gflow://docs/")
        assert slug in MCP_DOC_SLUGS, f"{label}: {slug!r} not in MCP_DOC_SLUGS"


@pytest.mark.asyncio
async def test_mcp_server_call_tool_normalizes_missing_or_cli_docs_fail_closed() -> None:
    import json

    import pydantic_core
    from mcp.types import TextContent

    from gflow_cli.mcp.server import GflowMCPServer

    probe_server = GflowMCPServer(name="docs-normalizer-probe", version="0.0.0")

    @probe_server.tool(name="dummy_cli_docs")
    async def dummy_cli_docs() -> dict[str, Any]:
        return {
            "status": "error",
            "error": {
                "type": "https://gflow-cli.dev/errors/rate-limit",
                "detail": "Limite atingido — réessayez",
                "docs": "gflow docs account-safety",
            },
        }

    @probe_server.tool(name="dummy_missing_docs")
    async def dummy_missing_docs() -> dict[str, Any]:
        return {
            "status": "failed",
            "error": {"type": "https://gflow-cli.dev/errors/auth-expired"},
        }

    @probe_server.tool(name="dummy_ok_with_error_field")
    async def dummy_ok_with_error_field() -> dict[str, Any]:
        return {"status": "completed", "error": {"type": "https://gflow-cli.dev/errors/x"}}

    for tool_name, expected_docs in (
        ("dummy_cli_docs", "gflow://docs/account-safety"),
        ("dummy_missing_docs", "gflow://docs/authentication"),
    ):
        res = await probe_server.call_tool(tool_name, {})
        assert res.is_error is True
        assert res.structured_content is not None
        assert res.structured_content["error"]["docs"] == expected_docs
        assert res.content and isinstance(res.content[0], TextContent)
        assert json.loads(res.content[0].text)["error"]["docs"] == expected_docs
        # Same serialization the SDK uses for a dict return, so the text block reads the
        # same whether or not the envelope was rewritten.
        sdk_text = pydantic_core.to_json(res.structured_content, fallback=str, indent=2).decode()
        assert res.content[0].text == sdk_text

    ok = await probe_server.call_tool("dummy_ok_with_error_field", {})
    assert ok.is_error is False
    assert ok.structured_content == {
        "status": "completed",
        "error": {"type": "https://gflow-cli.dev/errors/x"},
    }
