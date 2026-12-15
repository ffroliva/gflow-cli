"""Generating a character from prompts on flow.google.com (#1587).

The ``ogiZ0b`` reader is pure; the driver's decisions are pinned with its I/O seams
replaced, as in ``test_migrated_character_create.py``. The gestures themselves are covered
by ``tests/e2e/test_character_create_from_prompts_bdd.py``.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest.mock import AsyncMock
from urllib.parse import urlencode

import pytest
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from gflow_cli.api.transports import migrated_character as mc
from gflow_cli.api.transports.batchexecute import UNUSUAL_ACTIVITY_REASON, RpcError
from gflow_cli.errors import (
    ConfigurationError,
    ContentPolicyError,
    GFlowError,
    ModelAccessDeniedError,
    ModelQuotaReachedError,
    ReferenceNotFoundError,
    UiSelectorDriftError,
    WafRejectionError,
    WireFormatError,
)
from tests.api.transports._ogiz0b import submit_body

PID = "00000000-0000-4000-8000-000000000003"
EID = "00000000-0000-4000-8000-000000000004"
_MEDIA, _WF = "00000000-0000-4000-8000-0000000000a1", "00000000-0000-4000-8000-0000000000a2"


def _create_reply() -> list[Any]:
    return [[PID, EID, None, [1, "Untitled character", []]]]


def _generate_reply(media: str = _MEDIA, workflow: str = _WF) -> list[Any]:
    # Measured 2026-12-08: [[[media, null, workflow, null, null, null, [[...prompt...]]]]]
    return [[[media, None, workflow, None, None, None, [[None, 1, None, None, "a face"]]]]]


def _rpc_error_body(rpcid: str, code: int, reason: str) -> str:
    detail = [["type.googleapis.com/google.rpc.ErrorInfo", [reason]]]
    row = ["wrb.fr", rpcid, None, None, None, [code, None, detail], "generic"]
    return ")]}'\n" + json.dumps([row]) + "\n"


class _Locator:
    def __init__(self, page: _Page, selector: str) -> None:
        self.page, self.selector, self.first = page, selector, self

    async def click(self, **_: Any) -> None:
        self.page.clicks.append(self.selector)
        self.page.events.append(("click", self.selector))
        if self.selector == mc.GENERATE_BUTTON:
            self.page.submitted.append(self.page.typed[-1])

    async def wait_for(self, **_: Any) -> None:
        self.page.events.append(("wait", self.selector))

    async def count(self) -> int:
        return 0

    async def is_visible(self) -> bool:
        return False


class _Page:
    def __init__(self, url: str = f"https://flow.google.com/project/{PID}/character") -> None:
        self.url = url
        self.clicks: list[str] = []
        self.typed: list[str] = []
        self.events: list[tuple[str, str]] = []
        self.submitted: list[str] = []
        self.keyboard = self

    async def goto(self, url: str, **_: Any) -> None:
        if "labs.google" not in self.url:
            self.url = url

    def locator(self, selector: str) -> Any:
        return _Locator(self, selector)

    async def wait_for_url(self, *_: Any, **__: Any) -> None:
        return None

    async def wait_for_load_state(self, *_: Any, **__: Any) -> None:
        return None

    async def wait_for_timeout(self, _ms: int) -> None:
        return None

    async def press(self, _key: str) -> None:
        return None

    async def type(self, text: str) -> None:
        raise AssertionError(f"keyboard.type presses Enter for a newline: {text!r}")

    async def insert_text(self, text: str) -> None:
        self.typed.append(text)
        self.events.append(("insert", text))

    async def evaluate(self, *_a: Any, **_kw: Any) -> Any:
        return None


def _replies(*answers: dict[str, Any], sent: tuple[str, ...] = ()) -> Any:
    """Each generate gesture gets the next reply set; ``action`` is run as the real one is."""
    queue = list(answers)

    async def replies(_page: Any, _rpcids: Any, action: Any, **kwargs: Any) -> dict[str, Any]:
        await action()
        if kwargs.get("sent") is not None:
            kwargs["sent"].update(sent)
        return queue.pop(0)

    return replies


async def _nothing(*_: Any, **__: Any) -> None:
    return None


@pytest.fixture(autouse=True)
def _seams(monkeypatch: pytest.MonkeyPatch) -> None:
    async def none(*_: Any) -> set[str]:
        return set()

    monkeypatch.setattr(mc, "_character_ids", none)
    monkeypatch.setattr(mc, "_open_editor", _nothing)
    monkeypatch.setattr(mc, "READ_SETTLE_S", 0.0)
    monkeypatch.setattr(mc, "_REREAD_S", 0.0)


async def _create(page: _Page, **kwargs: Any) -> mc.CreatedCharacter:
    return await mc.create_from_prompts(page, PID, name="Nora", face_prompt="a face", **kwargs)  # type: ignore[arg-type]


class TestGeneratedImage:
    def test_the_measured_reply_yields_workflow_and_media(self) -> None:
        assert mc.generated_image(_generate_reply()) == (_WF, _MEDIA)

    @pytest.mark.parametrize("payload", [None, [], [[]], [[["m"]]], RpcError("ogiZ0b", 3, ())])
    def test_any_other_shape_is_none(self, payload: Any) -> None:
        assert mc.generated_image(payload) is None


class TestCreateFromPrompts:
    async def test_explicit_locale_is_encoded_in_draft_route(self) -> None:
        page = _Page()

        await mc._open_draft(page, PID, locale="pt-BR")  # noqa: SLF001

        assert page.url == f"https://flow.google.com/project/{PID}/character?hl=pt"

    async def test_format_prompt_uses_the_shared_editor_rewrite_helper(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from gflow_cli.api.transports._ui_prompt import PromptInputMixin

        page = _Page()

        async def rewrite(_page: Any, *, typed_text: str, **_: Any) -> bool:
            page.typed[-1] = typed_text + " with a detailed cinematic description"
            return True

        formatter = AsyncMock(side_effect=rewrite)
        monkeypatch.setattr(PromptInputMixin, "format_character_prompt", formatter)
        monkeypatch.setattr(mc, "_open_draft", _nothing)
        monkeypatch.setattr(mc, "_prompt_created_id", AsyncMock(return_value=EID))
        monkeypatch.setattr(
            mc,
            "_fill_generated",
            AsyncMock(return_value=mc.CreatedCharacter(EID, (), ())),
        )
        monkeypatch.setattr(mc, "_rpc_replies", _replies({"C4BZMd": _create_reply()}))

        await _create(page, format_prompt=True)

        formatter.assert_awaited_once()
        assert formatter.await_args.kwargs["typed_text"] == "a face"
        assert page.typed[-1] == "a face with a detailed cinematic description"
        assert page.submitted == ["a face with a detailed cinematic description"]

    async def test_editor_reopens_keep_the_requested_locale(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        opens: list[str | None] = []

        async def open_editor(*_: Any, locale: str | None = None) -> None:
            opens.append(locale)

        async def settled(*_: Any, want: int) -> tuple[str, ...]:
            assert want == 1
            return (_WF,)

        monkeypatch.setattr(mc, "_follow_to_editor", _nothing)
        monkeypatch.setattr(mc, "_open_editor", open_editor)
        monkeypatch.setattr(mc, "patch_character", _nothing)
        monkeypatch.setattr(mc, "_settled_refs", settled)

        await mc._fill_generated(  # noqa: SLF001
            _Page(),
            PID,
            EID,
            None,
            mc._PromptFill("Nora", None, None, None),
            locale="pt-BR",  # noqa: SLF001
        )

        assert opens == ["pt-BR", "pt-BR"]

    async def test_the_project_is_read_before_the_draft_opens(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The project read navigates away, so read after the draft left no prompt box
        (live e2e, 2026-12-08: exit 23 waiting for the box)."""
        steps: list[str] = []

        async def ids(*_: Any) -> set[str]:
            steps.append("read")
            return set()

        async def draft(*_: Any, **__: Any) -> None:
            steps.append("draft")

        async def settled(*_: Any, want: int) -> tuple[str, ...]:
            return (_WF,)

        face = {"C4BZMd": _create_reply(), "ogiZ0b": _generate_reply()}
        monkeypatch.setattr(mc, "_character_ids", ids)
        monkeypatch.setattr(mc, "_open_draft", draft)
        monkeypatch.setattr(mc, "_rpc_replies", _replies(face))
        monkeypatch.setattr(mc, "patch_character", _nothing)
        monkeypatch.setattr(mc, "_settled_refs", settled)

        await _create(_Page())

        assert steps[:2] == ["read", "draft"]

    async def test_portrait_name_body_and_voice_in_that_order(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from gflow_cli.api.transports._ui_prompt import PromptInputMixin

        steps: list[str] = []
        formatter = AsyncMock(return_value=True)

        async def patch(*_: Any, **fields: Any) -> None:
            steps.append("patch:" + ",".join(k for k, v in fields.items() if v is not None))

        async def settled(*_: Any, want: int) -> tuple[str, ...]:
            steps.append(f"read:{want}")
            return (_WF, "wf-body")

        face = {"C4BZMd": _create_reply(), "ogiZ0b": _generate_reply()}
        body = {"ogiZ0b": _generate_reply("m-body", "wf-body")}
        monkeypatch.setattr(mc, "_rpc_replies", _replies(face, body))
        monkeypatch.setattr(PromptInputMixin, "format_character_prompt", formatter)
        monkeypatch.setattr(mc, "patch_character", patch)
        monkeypatch.setattr(mc, "_settled_refs", settled)
        page = _Page()

        created = await _create(
            page,
            body_prompt="red coat",
            personality="calm",
            voice="Aoede",
            format_prompt=True,
        )

        assert steps == ["patch:name,personality", "read:2", "patch:voice"]
        assert created == mc.CreatedCharacter(EID, (_WF, "wf-body"), (_MEDIA, "m-body"))
        assert page.typed == ["a face", mc.BODY_PREAMBLE + "red coat"]
        assert formatter.await_count == 2
        assert page.clicks.count(mc.GENERATE_BUTTON) == 2
        assert mc.BODY_CHIP in page.clicks

    async def test_a_lost_generation_reply_reads_the_portrait_back(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def settled(*_: Any, **__: Any) -> tuple[str, ...]:
            return ("wf-portrait",)

        monkeypatch.setattr(mc, "_rpc_replies", _replies({"C4BZMd": _create_reply()}))
        monkeypatch.setattr(mc, "patch_character", _nothing)
        monkeypatch.setattr(mc, "_settled_refs", settled)

        assert await _create(_Page()) == mc.CreatedCharacter(EID, ("wf-portrait",), ("",))

    async def test_no_portrait_bound_is_drift_naming_the_entity(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def unbound(*_: Any, **__: Any) -> tuple[str, ...]:
            return ()

        monkeypatch.setattr(mc, "_rpc_replies", _replies({"C4BZMd": _create_reply()}))
        monkeypatch.setattr(mc, "patch_character", _nothing)
        monkeypatch.setattr(mc, "_settled_refs", unbound)

        with pytest.raises(WireFormatError) as exc:
            await _create(_Page())
        assert EID in (exc.value.remediation_hint or "")
        assert exc.value.retryable is False

    async def test_a_refused_generation_names_the_created_entity(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        refused = {"C4BZMd": _create_reply(), "ogiZ0b": RpcError("ogiZ0b", 3, ("POLICY",))}
        monkeypatch.setattr(mc, "_rpc_replies", _replies(refused))

        with pytest.raises(WireFormatError) as exc:
            await _create(_Page())
        assert "ogiZ0b" in str(exc.value) and "POLICY" in str(exc.value)
        assert EID in (exc.value.remediation_hint or "")
        assert exc.value.retryable is False

    async def test_a_click_that_sent_nothing_created_nothing(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(mc, "_rpc_replies", _replies({}))

        with pytest.raises(WireFormatError, match="sent no request") as exc:
            await _create(_Page())
        assert exc.value.retryable is not False

    async def test_a_lost_create_reply_names_what_the_project_gained(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        reads = iter([set(), {EID}])

        async def ids(*_: Any) -> set[str]:
            return next(reads)

        monkeypatch.setattr(mc, "_character_ids", ids)
        monkeypatch.setattr(mc, "_rpc_replies", _replies({}, sent=("C4BZMd",)))

        with pytest.raises(WireFormatError) as exc:
            await _create(_Page())
        assert EID in (exc.value.remediation_hint or "")
        assert exc.value.next_action == "reconcile"

    async def test_the_editor_route_names_the_entity_when_the_create_reply_is_lost(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        page = _Page()
        page.url = f"https://flow.google.com/project/{PID}/character/{EID}"

        async def replies(*_: Any, **__: Any) -> dict[str, Any]:
            return {"ogiZ0b": _generate_reply()}

        async def stay(*_: Any, **__: Any) -> None:
            return None

        monkeypatch.setattr(mc, "_open_draft", stay)
        monkeypatch.setattr(mc, "_rpc_replies", replies)
        monkeypatch.setattr(mc, "patch_character", _nothing)
        assert await _create(page) == mc.CreatedCharacter(EID, (_WF,), (_MEDIA,))

    async def test_a_browser_timeout_after_the_create_keeps_the_orphan_id(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def broken(*_: Any, **__: Any) -> None:
            raise PlaywrightTimeoutError("Timeout 30000ms exceeded")

        face = {"C4BZMd": _create_reply(), "ogiZ0b": _generate_reply()}
        monkeypatch.setattr(mc, "_rpc_replies", _replies(face))
        monkeypatch.setattr(mc, "patch_character", broken)

        with pytest.raises(UiSelectorDriftError) as exc:
            await _create(_Page())
        assert EID in (exc.value.remediation_hint or "")

    async def test_a_browser_failure_before_any_request_is_plain_drift(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def broken(*_: Any, **__: Any) -> dict[str, Any]:
            raise PlaywrightTimeoutError("Timeout 30000ms exceeded")

        monkeypatch.setattr(mc, "_rpc_replies", broken)
        with pytest.raises(UiSelectorDriftError) as exc:
            await _create(_Page())
        assert exc.value.retryable is not False

    async def test_a_browser_failure_after_the_request_left_requires_reconciliation(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def broken(_p: Any, _r: Any, _a: Any, **kwargs: Any) -> dict[str, Any]:
            kwargs["sent"].add("C4BZMd")
            raise PlaywrightTimeoutError("Timeout 30000ms exceeded")

        monkeypatch.setattr(mc, "_rpc_replies", broken)
        with pytest.raises(UiSelectorDriftError) as exc:
            await _create(_Page())
        assert exc.value.next_action == "reconcile"

    async def test_a_project_served_on_labs_is_refused_before_any_click(self) -> None:
        page = _Page(url="https://labs.google/fx/tools/flow/project/x")
        with pytest.raises(ConfigurationError, match="not ported"):
            await _create(page)
        assert page.clicks == []

    async def test_a_body_that_never_binds_is_drift_naming_the_entity(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def one(*_: Any, **__: Any) -> tuple[str, ...]:
            return (_WF,)

        face = {"C4BZMd": _create_reply(), "ogiZ0b": _generate_reply()}
        monkeypatch.setattr(mc, "_rpc_replies", _replies(face, {"ogiZ0b": _generate_reply()}))
        monkeypatch.setattr(mc, "patch_character", _nothing)
        monkeypatch.setattr(mc, "_settled_refs", one)

        with pytest.raises(WireFormatError, match="no second image") as exc:
            await _create(_Page(), body_prompt="red coat")
        assert EID in (exc.value.remediation_hint or "")

    async def test_a_refused_body_generation_names_the_entity(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        face = {"C4BZMd": _create_reply(), "ogiZ0b": _generate_reply()}
        body = {"ogiZ0b": RpcError("ogiZ0b", 3, ())}
        monkeypatch.setattr(mc, "_rpc_replies", _replies(face, body))
        monkeypatch.setattr(mc, "patch_character", _nothing)

        with pytest.raises(WireFormatError) as exc:
            await _create(_Page(), body_prompt="red coat")
        assert EID in (exc.value.remediation_hint or "")


async def test_rpc_replies_starts_the_grace_wait_on_its_trigger(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A generation watch ends once ``ogiZ0b`` and ``C4BZMd`` both replied, not at the
    upload-shaped timeout."""
    handlers: dict[str, Any] = {}

    class _Resp:
        url = "https://flow.google.com/_/x/data/batchexecute?rpcids=ogiZ0b"

        async def text(self) -> str:
            return "frames"

    class _P:
        def on(self, event: str, fn: Any) -> None:
            handlers[event] = fn

        def remove_listener(self, *_: Any) -> None:
            return None

    async def act() -> None:
        await handlers["response"](_Resp())

    frames = [("ogiZ0b", _generate_reply()), ("C4BZMd", _create_reply())]
    monkeypatch.setattr(mc, "parse_frames", lambda _t: frames)
    monkeypatch.setattr(mc, "rpc_errors", lambda _t: [])
    got = await asyncio.wait_for(
        mc._rpc_replies(  # pyright: ignore[reportPrivateUsage]
            _P(),  # type: ignore[arg-type]
            ("C4BZMd", "ogiZ0b"),
            act,
            timeout_s=30,
            grace_s=30,
            trigger="ogiZ0b",
        ),
        timeout=5,
    )
    assert set(got) == {"C4BZMd", "ogiZ0b"}


def _safety_body(rpcid: str = "ogiZ0b") -> str:
    import json

    detail = [["type.googleapis.com/google.rpc.ErrorInfo", ["PUBLIC_ERROR_UNSAFE_FACE"]]]
    row = ["wrb.fr", rpcid, None, None, None, [3, None, detail], "generic"]
    return ")]}'\n" + json.dumps([row]) + "\n"


class TestReviewRound:
    """PR #1887 review: each case failed before its fix."""

    async def test_a_newline_in_the_prompt_is_inserted_never_pressed(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        face = {"C4BZMd": _create_reply(), "ogiZ0b": _generate_reply()}
        monkeypatch.setattr(mc, "_rpc_replies", _replies(face))
        monkeypatch.setattr(mc, "patch_character", _nothing)
        page = _Page()
        await mc.create_from_prompts(page, PID, name="Nora", face_prompt="line one\nline two")  # type: ignore[arg-type]
        assert page.typed == ["line one\nline two"]

    async def test_a_lost_create_reply_whose_reread_fails_is_not_retryable(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        reads = iter([set()])

        async def ids(*_: Any) -> set[str]:
            try:
                return next(reads)
            except StopIteration:
                raise PlaywrightTimeoutError("Timeout 45000ms exceeded") from None

        monkeypatch.setattr(mc, "_character_ids", ids)
        monkeypatch.setattr(mc, "_rpc_replies", _replies({}, sent=("C4BZMd",)))
        with pytest.raises(GFlowError) as exc:
            await _create(_Page())
        assert exc.value.retryable is False
        assert exc.value.next_action == "reconcile"

    async def test_a_lost_create_reply_whose_reread_lands_signed_out_is_possibly_billed(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        reads = iter([set()])

        async def ids(*_: Any) -> set[str]:
            try:
                return next(reads)
            except StopIteration:
                raise GFlowError(
                    detail="landed on the public page",
                    retryable=False,
                    charged="no",
                    next_action="reauth",
                ) from None

        monkeypatch.setattr(mc, "_character_ids", ids)
        monkeypatch.setattr(mc, "_rpc_replies", _replies({}, sent=("C4BZMd",)))
        with pytest.raises(GFlowError) as exc:
            await _create(_Page())
        # The portrait request left: it may have spent quota and created a character, but
        # nothing can be reconciled until the user signs in again.
        assert (exc.value.charged, exc.value.retryable) == ("maybe", False)
        assert exc.value.next_action == "reauth"
        assert "may have created a character" in (exc.value.remediation_hint or "")

    async def test_an_unreadable_create_reply_after_the_request_is_not_retryable(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            mc, "_rpc_replies", _replies({"C4BZMd": [["garbage"]]}, sent=("C4BZMd",))
        )
        with pytest.raises(GFlowError) as exc:
            await _create(_Page())
        assert exc.value.retryable is False
        assert exc.value.next_action == "reconcile"

    def test_a_safety_refusal_frame_is_typed_as_content_policy(self) -> None:
        got: dict[str, Any] = {}
        mc._collect_frames(got, _safety_body(), ("C4BZMd", "ogiZ0b"))  # pyright: ignore[reportPrivateUsage]
        refusal = mc._generation_refusal(got)  # pyright: ignore[reportPrivateUsage]
        assert isinstance(refusal, ContentPolicyError)  # exit 5

    async def test_a_policy_refused_portrait_is_exit_5_naming_the_entity(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        got: dict[str, Any] = {"C4BZMd": _create_reply()}
        mc._collect_frames(got, _safety_body(), ("ogiZ0b",))  # pyright: ignore[reportPrivateUsage]
        monkeypatch.setattr(mc, "_rpc_replies", _replies(got))
        with pytest.raises(ContentPolicyError) as exc:
            await _create(_Page())
        assert EID in (exc.value.remediation_hint or "")

    async def test_a_policy_refused_body_is_exit_5(self, monkeypatch: pytest.MonkeyPatch) -> None:
        face = {"C4BZMd": _create_reply(), "ogiZ0b": _generate_reply()}
        body: dict[str, Any] = {}
        mc._collect_frames(body, _safety_body(), ("ogiZ0b",))  # pyright: ignore[reportPrivateUsage]
        monkeypatch.setattr(mc, "_rpc_replies", _replies(face, body))
        monkeypatch.setattr(mc, "patch_character", _nothing)
        with pytest.raises(ContentPolicyError):
            await _create(_Page(), body_prompt="red coat")

    async def test_the_body_slot_is_active_before_its_prompt_is_typed(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def two(*_: Any, **__: Any) -> tuple[str, ...]:
            return (_WF, "wf-body")

        face = {"C4BZMd": _create_reply(), "ogiZ0b": _generate_reply()}
        monkeypatch.setattr(mc, "_rpc_replies", _replies(face, {"ogiZ0b": _generate_reply()}))
        monkeypatch.setattr(mc, "patch_character", _nothing)
        monkeypatch.setattr(mc, "_settled_refs", two)
        page = _Page()
        await _create(page, body_prompt="red coat")
        chip = page.events.index(("click", mc.BODY_CHIP))
        body = page.events.index(("insert", mc.BODY_PREAMBLE + "red coat"))
        assert ("wait", mc.SLOT_UPLOAD) in page.events[chip:body]

    async def test_a_click_that_sent_nothing_charged_nothing(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(mc, "_rpc_replies", _replies({}))
        with pytest.raises(WireFormatError) as exc:
            await _create(_Page())
        assert exc.value.charged == "no"

    async def test_a_browser_failure_before_any_request_charged_nothing(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def broken(*_: Any, **__: Any) -> dict[str, Any]:
            raise PlaywrightTimeoutError("Timeout 30000ms exceeded")

        monkeypatch.setattr(mc, "_rpc_replies", broken)
        with pytest.raises(UiSelectorDriftError) as exc:
            await _create(_Page())
        assert exc.value.charged == "no"

    async def test_the_labs_refusal_names_the_pin(self) -> None:
        with pytest.raises(ConfigurationError) as exc:
            await _create(_Page(url="https://labs.google/fx/tools/flow/project/x"))
        assert "GFLOW_CLI_FLOW_HOST=labs.google" in (exc.value.remediation_hint or "")

    async def test_a_quota_refusal_after_character_create_is_possibly_billed(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import json

        detail = [
            [
                "type.googleapis.com/google.rpc.ErrorInfo",
                ["PUBLIC_ERROR_PER_MODEL_DAILY_QUOTA_REACHED_UPGRADEABLE"],
            ]
        ]
        row = ["wrb.fr", "ogiZ0b", None, None, None, [8, None, detail], "generic"]
        quota_body = ")]}'\n" + json.dumps([row]) + "\n"
        got: dict[str, Any] = {"C4BZMd": _create_reply()}
        mc._collect_frames(got, quota_body, ("ogiZ0b",))  # pyright: ignore[reportPrivateUsage]
        monkeypatch.setattr(mc, "_rpc_replies", _replies(got))

        with pytest.raises(ModelQuotaReachedError) as exc:
            await _create(_Page())

        assert exc.value.charged == "maybe"
        assert exc.value.next_action == "reconcile"
        assert EID in exc.value.remediation_hint
        assert "nothing was generated" not in exc.value.remediation_hint
        assert "nothing was charged" not in exc.value.remediation_hint

    async def test_unusual_activity_refusal_on_body_is_possibly_billed(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        face = {"C4BZMd": _create_reply(), "ogiZ0b": _generate_reply()}
        body: dict[str, Any] = {}
        mc._collect_frames(  # pyright: ignore[reportPrivateUsage]
            body, _rpc_error_body("ogiZ0b", 7, UNUSUAL_ACTIVITY_REASON), ("ogiZ0b",)
        )
        monkeypatch.setattr(mc, "_rpc_replies", _replies(face, body))
        monkeypatch.setattr(mc, "patch_character", _nothing)

        with pytest.raises(WafRejectionError) as exc:
            await _create(_Page(), body_prompt="red coat")

        assert exc.value.charged == "maybe"
        assert exc.value.retryable is False
        assert exc.value.next_action == "reconcile"
        hint = exc.value.remediation_hint or ""
        assert EID in hint
        assert "nothing was charged" not in hint.lower()
        assert "image quota" in hint.lower()
        assert "credit balance" not in hint.lower()

    async def test_unusual_activity_refusal_on_portrait_after_create_is_possibly_billed(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        got: dict[str, Any] = {"C4BZMd": _create_reply()}
        mc._collect_frames(  # pyright: ignore[reportPrivateUsage]
            got, _rpc_error_body("ogiZ0b", 7, UNUSUAL_ACTIVITY_REASON), ("ogiZ0b",)
        )
        monkeypatch.setattr(mc, "_rpc_replies", _replies(got))

        with pytest.raises(WafRejectionError) as exc:
            await _create(_Page())

        assert exc.value.charged == "maybe"
        assert exc.value.retryable is False
        assert exc.value.next_action == "reconcile"
        hint = exc.value.remediation_hint or ""
        assert EID in hint
        assert "nothing was charged" not in hint.lower()
        assert "image quota" in hint.lower()
        assert "credit balance" not in hint.lower()

    async def test_quota_refusal_on_body_is_possibly_billed(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        face = {"C4BZMd": _create_reply(), "ogiZ0b": _generate_reply()}
        body: dict[str, Any] = {}
        mc._collect_frames(  # pyright: ignore[reportPrivateUsage]
            body,
            _rpc_error_body("ogiZ0b", 8, "PUBLIC_ERROR_PER_MODEL_DAILY_QUOTA_REACHED_UPGRADEABLE"),
            ("ogiZ0b",),
        )
        monkeypatch.setattr(mc, "_rpc_replies", _replies(face, body))
        monkeypatch.setattr(mc, "patch_character", _nothing)

        with pytest.raises(ModelQuotaReachedError) as exc:
            await _create(_Page(), body_prompt="red coat")

        assert exc.value.charged == "maybe"
        assert exc.value.retryable is False
        assert exc.value.next_action == "reconcile"
        assert EID in exc.value.remediation_hint
        assert "nothing was generated" not in exc.value.remediation_hint.lower()
        assert "nothing was charged" not in exc.value.remediation_hint.lower()

    async def test_model_access_refusal_on_body_is_possibly_billed(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        face = {"C4BZMd": _create_reply(), "ogiZ0b": _generate_reply()}
        body: dict[str, Any] = {}
        mc._collect_frames(  # pyright: ignore[reportPrivateUsage]
            body,
            _rpc_error_body("ogiZ0b", 7, "PUBLIC_ERROR_MODEL_ACCESS_DENIED"),
            ("ogiZ0b",),
        )
        monkeypatch.setattr(mc, "_rpc_replies", _replies(face, body))
        monkeypatch.setattr(mc, "patch_character", _nothing)

        with pytest.raises(ModelAccessDeniedError) as exc:
            await _create(_Page(), body_prompt="red coat")

        assert exc.value.charged == "maybe"
        assert exc.value.retryable is False
        assert exc.value.next_action == "reconcile"
        assert EID in (exc.value.remediation_hint or "")

    async def test_post_create_uncharged_error_on_prompts_is_possibly_billed(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def bad_voice(*_: Any, **__: Any) -> None:
            raise ReferenceNotFoundError(detail="no such voice", charged="no")

        face = {"C4BZMd": _create_reply(), "ogiZ0b": _generate_reply()}
        monkeypatch.setattr(mc, "_rpc_replies", _replies(face))
        monkeypatch.setattr(mc, "patch_character", bad_voice)

        with pytest.raises(ReferenceNotFoundError) as exc:
            await _create(_Page())

        assert exc.value.charged == "maybe"
        assert exc.value.retryable is False
        assert exc.value.next_action == "reconcile"
        assert EID in (exc.value.remediation_hint or "")


def _z9catf_body(model: str = "BELUGA_THINKING_MED") -> str:
    import json

    entry = [None, None, None, 872249884, 3, model, None, [None, 22, None, None, None, PID]]
    inner = [[entry]]
    return urlencode({"f.req": json.dumps([[["Z9cAtf", json.dumps(inner), None, "generic"]]])})


def _make_rpc_replies_harness(
    monkeypatch: pytest.MonkeyPatch,
    *,
    request_post_data: str | None = None,
    request_url: str = "https://flow.google.com/_/x/data/batchexecute?rpcids=ogiZ0b",
    response_body: str = "frames",
    frames: list[tuple[str, Any]] | None = None,
    fire_request: bool = True,
) -> dict[str, Any]:
    """Build a minimal Playwright Page harness to invoke ``mc._rpc_replies`` directly."""
    handlers: dict[str, Any] = {}

    class _Req:
        url = request_url
        post_data = request_post_data

    class _Resp:
        url = request_url
        request = _Req()

        async def text(self) -> str:
            return response_body

    class _P:
        def on(self, event: str, fn: Any) -> None:
            handlers[event] = fn

        def remove_listener(self, *_: Any) -> None:
            return None

    async def act() -> None:
        if fire_request:
            handlers["request"](_Req())
        await handlers["response"](_Resp())

    monkeypatch.setattr(mc, "parse_frames", lambda _t: frames or [])
    monkeypatch.setattr(mc, "rpc_errors", lambda _t: [])
    return asyncio.run(
        mc._rpc_replies(  # pyright: ignore[reportPrivateUsage]
            _P(),  # type: ignore[arg-type]
            ("C4BZMd", "ogiZ0b"),
            act,
            timeout_s=5,
            grace_s=5,
            trigger="ogiZ0b",
        )
    )


class TestObservedModelCapture:
    def test_ogiz0b_beluga_canonicalizes_to_narwhal(self, monkeypatch: pytest.MonkeyPatch) -> None:
        got = _make_rpc_replies_harness(
            monkeypatch,
            request_post_data=submit_body(model="BELUGA"),
            frames=[("ogiZ0b", _generate_reply()), ("C4BZMd", _create_reply())],
        )
        assert mc._observed_model(got) == "NARWHAL"  # pyright: ignore[reportPrivateUsage]

    def test_ogiz0b_pro_records_gem_pix_2(self, monkeypatch: pytest.MonkeyPatch) -> None:
        got = _make_rpc_replies_harness(
            monkeypatch,
            request_post_data=submit_body(model="GEM_PIX_2"),
            frames=[("ogiZ0b", _generate_reply()), ("C4BZMd", _create_reply())],
        )
        assert mc._observed_model(got) == "GEM_PIX_2"  # pyright: ignore[reportPrivateUsage]

    def test_z9catf_live_shape_records_beluga_thinking_med(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        got = _make_rpc_replies_harness(
            monkeypatch,
            request_post_data=_z9catf_body("BELUGA_THINKING_MED"),
            request_url="https://flow.google.com/_/x/data/batchexecute?rpcids=Z9cAtf",
            frames=[("ogiZ0b", _generate_reply()), ("C4BZMd", _create_reply())],
        )
        assert mc._observed_model(got) == "BELUGA_THINKING_MED"  # pyright: ignore[reportPrivateUsage]

    def test_a_token_that_is_no_image_model_is_not_recorded(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Z9cAtf's request layout is unmeasured: a non-model value at the model's index must
        # leave the image unattributed rather than open a bogus usage pool.
        for url, body in (
            ("Z9cAtf", _z9catf_body("a1b2c3d4-0000-4000-8000-000000000000")),
            ("ogiZ0b", submit_body(model="NOT_A_MODEL")),
        ):
            got = _make_rpc_replies_harness(
                monkeypatch,
                request_post_data=body,
                request_url=f"https://flow.google.com/_/x/data/batchexecute?rpcids={url}",
                frames=[("ogiZ0b", _generate_reply()), ("C4BZMd", _create_reply())],
            )
            assert mc._observed_model(got) is None, url  # pyright: ignore[reportPrivateUsage]

    def test_response_request_fallback_observes_when_on_request_missed(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        got = _make_rpc_replies_harness(
            monkeypatch,
            request_post_data=submit_body(model="GEM_PIX_2"),
            frames=[("ogiZ0b", _generate_reply()), ("C4BZMd", _create_reply())],
            fire_request=False,
        )
        assert mc._observed_model(got) == "GEM_PIX_2"  # pyright: ignore[reportPrivateUsage]

    def test_unreadable_or_missing_body_returns_none(self, monkeypatch: pytest.MonkeyPatch) -> None:
        for post_data in (None, "", "f.req=not-json"):
            got = _make_rpc_replies_harness(
                monkeypatch,
                request_post_data=post_data,
                frames=[("ogiZ0b", _generate_reply()), ("C4BZMd", _create_reply())],
            )
            assert mc._observed_model(got) is None  # pyright: ignore[reportPrivateUsage]

    async def test_portrait_and_body_carry_distinct_observed_models(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def settled(*_: Any, want: int) -> tuple[str, ...]:
            assert want == 2
            return (_WF, "wf-body")

        face = {
            "C4BZMd": _create_reply(),
            "ogiZ0b": _generate_reply(),
            mc._OBSERVED_MODEL: "NARWHAL",  # pyright: ignore[reportPrivateUsage]
        }
        body = {
            "ogiZ0b": _generate_reply("m-body", "wf-body"),
            mc._OBSERVED_MODEL: "GEM_PIX_2",  # pyright: ignore[reportPrivateUsage]
        }
        monkeypatch.setattr(mc, "_rpc_replies", _replies(face, body))
        monkeypatch.setattr(mc, "patch_character", _nothing)
        monkeypatch.setattr(mc, "_settled_refs", settled)

        created = await _create(_Page(), body_prompt="red coat")
        assert created == mc.CreatedCharacter(
            EID, (_WF, "wf-body"), (_MEDIA, "m-body"), ("NARWHAL", "GEM_PIX_2")
        )
