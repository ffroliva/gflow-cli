"""Unit tests for UiAutomationTransport character-editor navigation and
passive-capture entry (Phase 2 Task 4).

All tests use a faked Playwright ``page`` — no real browser is launched.
The fake-page pattern mirrors ``test_ui_automation_image_mode.py`` and
``test_ui_automation.py``: a ``MagicMock`` with ``AsyncMock`` helpers that
record calls, raise on demand, or stay silent.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest

from gflow_cli.api.character import CharacterImageRequest
from gflow_cli.api.image import Aspect, GenerateImageRequest, Model
from gflow_cli.api.transports.ui_automation import (
    PROMPT_FORMAT_SELECTORS,
    UiAutomationTransport,
)
from gflow_cli.errors import FlowAppError
from tests.fakes import AwaitableMock as MagicMock

# ---------------------------------------------------------------------------
# Helpers / shared fakes
# ---------------------------------------------------------------------------

_FIXTURE_PATH = Path(__file__).resolve().parents[1] / "fixtures" / "character_gen_response.json"


def _load_fixture() -> dict[str, Any]:
    return json.loads(_FIXTURE_PATH.read_text(encoding="utf-8"))


def _make_captured_response(
    fixture: dict[str, Any],
    *,
    project_id: str = "580a6bbf-d433-4153-80b9-1842b5a560ea",
    status: int = 200,
) -> dict[str, Any]:
    """Wrap the fixture body as a captured response dict (the shape _await_captured returns)."""
    return {
        "status": status,
        "url": (
            f"https://aisandbox-pa.googleapis.com/v1/projects/{project_id}"
            "/flowMedia:batchGenerateImages"
        ),
        "body": fixture,
    }


def _make_page(
    *,
    visible_selectors: set[str] | None = None,
    url: str = "https://labs.google/fx/pt/tools/flow/project/p1/character/e1",
) -> MagicMock:
    """Build a minimal fake Playwright page.

    ``visible_selectors``: selectors for which ``wait_for(state='visible')``
    succeeds.  All others raise ``Exception('not visible')``.
    """
    vis = visible_selectors or set()
    page = MagicMock()
    page.url = url
    page.goto = AsyncMock()
    page.wait_for_timeout = AsyncMock()
    page.keyboard = MagicMock()
    page.keyboard.press = AsyncMock()
    page.keyboard.insert_text = AsyncMock()
    page.screenshot = AsyncMock(return_value=b"")

    def _locator(sel: str) -> MagicMock:
        loc = MagicMock()
        loc.first = loc
        # A CSS selector list matches when ANY of its alternatives does. The fake
        # used to compare the whole string, so widening a production selector to
        # cover a second frontend silently stopped matching here — the mock, not
        # the code, decided the test. Split the list instead.
        parts = {p.strip() for p in sel.split(",")}
        if sel in vis or parts & vis:
            loc.wait_for = AsyncMock()
            loc.is_visible = AsyncMock(return_value=True)
        else:
            loc.wait_for = AsyncMock(side_effect=Exception("not visible"))
            loc.is_visible = AsyncMock(return_value=False)
        loc.click = AsyncMock()
        loc.count = AsyncMock(return_value=0)
        loc.text_content = AsyncMock(return_value="")

        def _nth(_n: int) -> MagicMock:
            inner = MagicMock()
            inner.wait_for = AsyncMock(side_effect=Exception("not visible"))
            inner.click = AsyncMock()
            return inner

        loc.nth = MagicMock(side_effect=_nth)
        return loc

    page.locator = MagicMock(side_effect=_locator)
    page.on = MagicMock()
    page.remove_listener = MagicMock()
    return page


def _make_transport(*, page: MagicMock | None = None) -> UiAutomationTransport:
    """Return a transport instance with setup already marked done."""
    t = UiAutomationTransport()
    t._setup_done = True  # type: ignore[attr-defined]
    if page is not None:
        t._page = page  # type: ignore[attr-defined]
    return t


# ---------------------------------------------------------------------------
# Tests: _workflows_from_responses
# ---------------------------------------------------------------------------


class TestWorkflowsFromResponses:
    def test_extracts_workflow_with_parent_entity_id(self) -> None:
        fixture = _load_fixture()
        response = _make_captured_response(fixture)
        result = UiAutomationTransport._workflows_from_responses([response])
        assert len(result) == 1
        wf = result[0]
        assert wf["name"] == "fed25ab9-30c3-4819-b2d2-a0c6a0e13241"
        assert wf["parentEntityId"] == "d73ef41a-5fa0-4cef-af3f-ee9f8b20390f"
        assert wf["metadata"]["primaryMediaId"] == "542e49ba-183b-4db9-812f-73c841c10673"
        assert wf["projectId"] == "580a6bbf-d433-4153-80b9-1842b5a560ea"

    def test_skips_non_200_responses(self) -> None:
        fixture = _load_fixture()
        response = _make_captured_response(fixture, status=500)
        result = UiAutomationTransport._workflows_from_responses([response])
        assert result == []

    def test_empty_workflows_key(self) -> None:
        response: dict[str, Any] = {"status": 200, "url": "http://x", "body": {"workflows": []}}
        assert UiAutomationTransport._workflows_from_responses([response]) == []

    def test_missing_workflows_key(self) -> None:
        response: dict[str, Any] = {"status": 200, "url": "http://x", "body": {"media": []}}
        assert UiAutomationTransport._workflows_from_responses([response]) == []

    def test_multiple_responses_accumulated(self) -> None:
        fixture = _load_fixture()
        r1 = _make_captured_response(fixture)
        r2 = _make_captured_response(fixture)
        result = UiAutomationTransport._workflows_from_responses([r1, r2])
        assert len(result) == 2


# ---------------------------------------------------------------------------
# Tests: _enter_character_editor
# ---------------------------------------------------------------------------


class TestEnterCharacterEditor:
    @pytest.mark.asyncio
    async def test_goto_uses_character_editor_url(self) -> None:
        """page.goto must be called with the correct /fx/ character editor URL."""
        ready_sel = UiAutomationTransport._CHARACTER_EDITOR_READY_SELECTOR
        page = _make_page(visible_selectors={ready_sel})
        t = _make_transport(page=page)

        # Stub out overlay dismiss (it looks for iframes)
        t._dismiss_blocking_overlays = AsyncMock(return_value=False)  # type: ignore[attr-defined]

        await t._enter_character_editor(page, project_id="p1", entity_id="e1", locale="pt")

        # Assert goto was called and the URL contains /fx/
        page.goto.assert_called_once()
        url_arg: str = page.goto.call_args[0][0]
        assert "/fx/" in url_arg
        assert "/project/p1/character/e1" in url_arg

    @pytest.mark.asyncio
    async def test_raises_when_editor_not_ready(self) -> None:
        """RuntimeError when the prompt textbox never becomes visible."""
        page = _make_page(visible_selectors=set())  # nothing visible
        t = _make_transport(page=page)
        t._dismiss_blocking_overlays = AsyncMock(return_value=False)  # type: ignore[attr-defined]

        with pytest.raises(RuntimeError, match="Character editor not ready"):
            await t._enter_character_editor(page, project_id="p", entity_id="e", locale="en")

    @pytest.mark.asyncio
    async def test_retries_when_flow_bounces_off_the_character_route(self) -> None:
        """Flow redirects the character route back to the project page when the
        entity is not yet queryable (live 2026-07-28). Re-navigate until it sticks.

        The project page mounts a Slate box too, so the editor-ready wait alone
        is satisfied on the WRONG surface — and generating there submits through
        the project composer, which sends no `entityContext`. Flow then files the
        portrait as a plain project image (#395).
        """
        ready_sel = UiAutomationTransport._CHARACTER_EDITOR_READY_SELECTOR
        page = _make_page(visible_selectors={ready_sel})
        project_url = "https://labs.google/fx/en/tools/flow/project/p1"
        entity_url = f"{project_url}/character/e1"
        # First load bounces to the project page; the retry lands on the entity.
        urls = iter([project_url, entity_url, entity_url, entity_url])

        async def _goto(*_a: object, **_kw: object) -> None:
            page.url = next(urls)

        page.goto = AsyncMock(side_effect=_goto)
        page.url = project_url
        t = _make_transport(page=page)
        t._dismiss_blocking_overlays = AsyncMock(return_value=False)  # type: ignore[attr-defined]

        await t._enter_character_editor(page, project_id="p1", entity_id="e1", locale="en")

        assert page.goto.await_count >= 2, "should have re-navigated after the bounce"
        assert "e1" in page.url

    @pytest.mark.asyncio
    async def test_raises_when_the_character_route_never_sticks(self) -> None:
        """Give up loudly rather than typing into the project composer (#395)."""
        ready_sel = UiAutomationTransport._CHARACTER_EDITOR_READY_SELECTOR
        page = _make_page(visible_selectors={ready_sel})
        page.url = "https://labs.google/fx/en/tools/flow/project/p1"
        page.goto = AsyncMock()  # every navigation keeps us on the project page
        t = _make_transport(page=page)
        t._dismiss_blocking_overlays = AsyncMock(return_value=False)  # type: ignore[attr-defined]

        with pytest.raises(FlowAppError, match="PROJECT composer"):
            await t._enter_character_editor(page, project_id="p1", entity_id="e1", locale="en")

    @pytest.mark.asyncio
    async def test_flow_app_crash_raises_typed_retryable_error(self) -> None:
        """A Flow client-side crash must surface as the retryable FlowAppError.

        Live 2026-07-27: `character create` failed repeatedly with "prompt
        textbox not visible", but the incident bundle's ui.json showed Flow's
        React error boundary (title category `flow_app_crash`, zero ligatures)
        — the editor never existed. A bare RuntimeError blames a selector and
        reads as a gflow bug; FlowAppError (exit 31) says "Flow broke, retry".
        """
        page = _make_page(visible_selectors=set())
        page.title = AsyncMock(
            return_value="Application error: a client-side exception has occurred"
        )
        t = _make_transport(page=page)
        t._dismiss_blocking_overlays = AsyncMock(return_value=False)  # type: ignore[attr-defined]

        with pytest.raises(FlowAppError, match="crashed"):
            await t._enter_character_editor(page, project_id="p", entity_id="e", locale="en")

    @pytest.mark.asyncio
    async def test_non_crash_still_raises_selector_runtime_error(self) -> None:
        """A normally-titled page that simply lacks the box keeps the old error."""
        page = _make_page(visible_selectors=set())
        page.title = AsyncMock(return_value="Google Flow")
        t = _make_transport(page=page)
        t._dismiss_blocking_overlays = AsyncMock(return_value=False)  # type: ignore[attr-defined]

        with pytest.raises(RuntimeError, match="Character editor not ready"):
            await t._enter_character_editor(page, project_id="p", entity_id="e", locale="en")

    @pytest.mark.asyncio
    async def test_ready_gate_accepts_the_migrated_prosemirror_editor(self) -> None:
        """The readiness gate must not be Slate-only.

        Recon 2026-09-06 (`scripts/dev/spike_migrated_character_editor_anchor.py`,
        live on ci-probe): flow.google.com renders the character editor in full —
        `input.name-input`, `textarea.personality-textarea`, a voice picker and an
        upload affordance — but as **Angular + ProseMirror**, where labs is
        React + Slate. `[data-slate-editor]` matched 0 elements there while
        `.ProseMirror[contenteditable="true"]` matched 1, with nothing occluding
        it. The 20 s timeout was never "no character editor on this host"; it was
        this gate asking for the wrong library's anchor.

        Both anchors are library/build artefacts, not display strings, so this
        stays inside the locale-invariance rule.
        """
        page = _make_page(visible_selectors={'div.ProseMirror[contenteditable="true"]'})
        t = _make_transport(page=page)
        t._dismiss_blocking_overlays = AsyncMock(return_value=False)  # type: ignore[attr-defined]

        await t._enter_character_editor(page, project_id="p1", entity_id="e1", locale="en")

    @pytest.mark.asyncio
    async def test_does_not_call_enter_editor(self) -> None:
        """_enter_character_editor must NOT invoke _enter_editor (no new-project creation)."""
        ready_sel = UiAutomationTransport._CHARACTER_EDITOR_READY_SELECTOR
        page = _make_page(visible_selectors={ready_sel})
        t = _make_transport(page=page)
        t._dismiss_blocking_overlays = AsyncMock(return_value=False)  # type: ignore[attr-defined]
        t._enter_editor = AsyncMock()  # type: ignore[attr-defined]

        await t._enter_character_editor(page, project_id="p", entity_id="e", locale="en")

        t._enter_editor.assert_not_called()


# ---------------------------------------------------------------------------
# Tests: generate_character_images — slot 0 (face) and slot 1 (body)
# ---------------------------------------------------------------------------


class TestGenerateCharacterImages:
    """Tests use recorder-style mocking (same pattern as TestModeSwitchCallSite)."""

    @staticmethod
    def _build_transport_with_recorder(
        *,
        fixture: dict[str, Any],
        project_id: str = "proj-1",
    ) -> tuple[UiAutomationTransport, list[str]]:
        """Wire a transport with all interactive steps replaced by recorders.

        The ``_await_captured`` mock returns a list containing one captured
        response built from the fixture, allowing ``_images_from_responses``
        and ``_workflows_from_responses`` to do real work.
        """
        t = UiAutomationTransport()
        t._setup_done = True  # type: ignore[attr-defined]
        page = MagicMock()
        page.url = f"https://labs.google/fx/pt/tools/flow/project/{project_id}/character/e1"
        t._page = page  # type: ignore[attr-defined]

        order: list[str] = []

        def _rec(name: str, return_value: object = None) -> AsyncMock:
            m = AsyncMock(return_value=return_value)
            m.side_effect = lambda *_a, **_kw: order.append(name) or return_value
            return m

        t._enter_character_editor = _rec("enter_character_editor")  # type: ignore[attr-defined]
        t._dismiss_blocking_overlays = _rec("dismiss_overlays")  # type: ignore[attr-defined]
        t._select_character_model = _rec("select_model")  # type: ignore[attr-defined]
        t._send_prompt = _rec("send_prompt")  # type: ignore[attr-defined]
        t._submit_body_prompt = _rec("submit_body_prompt")  # type: ignore[attr-defined]
        t._click_character_slot_add = _rec(  # type: ignore[attr-defined]
            "slot_add", return_value=True
        )
        t._count_character_prompt_boxes = _rec("count_boxes", return_value=1)  # type: ignore[attr-defined]

        # _attach_batch_response_listener is sync — seed it with the fixture response.
        captured_store: list[dict[str, Any]] = []

        def _attach(
            _page: Any, *, project_id: str | None = None
        ) -> tuple[list[dict[str, Any]], Any]:
            order.append("attach_listener")
            return captured_store, lambda: order.append("detach_listener")

        t._attach_batch_response_listener = MagicMock(side_effect=_attach)  # type: ignore[attr-defined]

        # _await_captured: seed the store then return it
        captured_response = _make_captured_response(fixture, project_id=project_id)
        # Add ts so post-submit-time filter passes
        captured_response_with_ts = {**captured_response, "ts": time.monotonic() + 1000}

        async def _await_captured(
            _captured: list[Any],
            _timeout: float = 180.0,
            **_kw: Any,
        ) -> list[dict[str, Any]]:
            order.append("await_captured")
            # Populate the store so workflows can be read
            captured_store.append(captured_response_with_ts)
            # Return the plain response (no ts key) as _await_captured normally would
            return [captured_response]

        t._await_captured = AsyncMock(side_effect=_await_captured)  # type: ignore[attr-defined]

        return t, order

    @pytest.mark.asyncio
    async def test_slot_0_does_not_click_slot_add(self) -> None:
        """Face slot (index 0): slot-add interaction must NOT fire and the
        face path uses _send_prompt (raw prompt), NOT the body template path."""
        fixture = _load_fixture()
        t, order = self._build_transport_with_recorder(fixture=fixture)
        req = GenerateImageRequest(
            prompt="portrait of a heroine", model=Model.NARWHAL, aspect=Aspect.LANDSCAPE
        )
        images, workflows = await t.generate_character_images(
            project_id="proj-1",
            entity_id="e1",
            request=req,
            image_reference_index=0,
            locale="pt",
        )

        assert "slot_add" not in order, f"slot_add must not fire for index 0; order={order}"
        assert "count_boxes" not in order, (
            f"the body-box mount gate must not run for the face slot; order={order}"
        )
        assert "send_prompt" in order, f"face slot must use _send_prompt; order={order}"
        assert "submit_body_prompt" not in order, (
            f"face slot must NOT use the body template path; order={order}"
        )
        # The raw face prompt is sent verbatim (no template substitution).
        t._send_prompt.assert_awaited_once()  # type: ignore[attr-defined]
        assert t._send_prompt.call_args.args[1] == "portrait of a heroine"  # type: ignore[attr-defined]
        assert len(images) >= 1
        assert len(workflows) >= 1

    @pytest.mark.asyncio
    async def test_slot_1_fires_slot_add_before_body_prompt(self) -> None:
        """Body slot (index 1): slot-add must fire before the body template
        submit, and the body path uses _submit_body_prompt (NOT _send_prompt)."""
        fixture = _load_fixture()
        t, order = self._build_transport_with_recorder(fixture=fixture)
        req = GenerateImageRequest(
            prompt="warrior outfit", model=Model.NARWHAL, aspect=Aspect.PORTRAIT
        )
        images, workflows = await t.generate_character_images(
            project_id="proj-1",
            entity_id="e1",
            request=req,
            image_reference_index=1,
            locale="pt",
        )

        assert "slot_add" in order, f"slot_add must fire for index 1; order={order}"
        assert "submit_body_prompt" in order, (
            f"body slot must use _submit_body_prompt; order={order}"
        )
        assert "send_prompt" not in order, (
            f"body slot must NOT use the generic _send_prompt (it would clear "
            f"Flow's pre-filled triptych template); order={order}"
        )
        slot_idx = order.index("slot_add")
        body_idx = order.index("submit_body_prompt")
        assert slot_idx < body_idx, f"slot_add must precede body submit; order={order}"
        assert "count_boxes" in order and order.index("count_boxes") < slot_idx, (
            f"the prompt-box count snapshot (the body-box mount gate's baseline) "
            f"must be taken BEFORE slot-add; order={order}"
        )
        body_kwargs = t._submit_body_prompt.call_args.kwargs  # type: ignore[attr-defined]
        assert body_kwargs.get("boxes_before") == 1, (
            f"the pre-slot-add box count must reach _submit_body_prompt as "
            f"boxes_before; got kwargs={body_kwargs}"
        )
        assert body_kwargs.get("shared_body_box") is True
        assert len(images) >= 1

    @pytest.mark.asyncio
    async def test_enter_editor_not_called(self) -> None:
        """_enter_editor (new-project path) must never be called."""
        fixture = _load_fixture()
        t, order = self._build_transport_with_recorder(fixture=fixture)
        req = GenerateImageRequest(prompt="test", model=Model.NARWHAL, aspect=Aspect.LANDSCAPE)
        await t.generate_character_images(
            project_id="proj-1",
            entity_id="e1",
            request=req,
            image_reference_index=0,
            locale="en",
        )
        assert "enter_editor" not in order, (
            f"_enter_editor (new-project path) must not be called; order={order}"
        )

    @pytest.mark.asyncio
    async def test_returns_workflow_parent_entity_id(self) -> None:
        """Returned workflows carry parentEntityId from the fixture."""
        fixture = _load_fixture()
        t, _ = self._build_transport_with_recorder(
            fixture=fixture,
            project_id="580a6bbf-d433-4153-80b9-1842b5a560ea",
        )
        req = GenerateImageRequest(
            prompt="character portrait", model=Model.NARWHAL, aspect=Aspect.LANDSCAPE
        )
        _images, workflows = await t.generate_character_images(
            project_id="580a6bbf-d433-4153-80b9-1842b5a560ea",
            entity_id="d73ef41a-5fa0-4cef-af3f-ee9f8b20390f",
            request=req,
            image_reference_index=0,
            locale="en",
        )
        assert len(workflows) == 1
        assert workflows[0]["parentEntityId"] == "d73ef41a-5fa0-4cef-af3f-ee9f8b20390f"

    @pytest.mark.asyncio
    async def test_listener_filtered_on_project_id(self) -> None:
        """_attach_batch_response_listener must be called with project_id."""
        fixture = _load_fixture()
        t, _ = self._build_transport_with_recorder(fixture=fixture, project_id="myproject")
        req = GenerateImageRequest(prompt="test", model=Model.NARWHAL, aspect=Aspect.LANDSCAPE)
        await t.generate_character_images(
            project_id="myproject",
            entity_id="e1",
            request=req,
            image_reference_index=0,
            locale="en",
        )
        t._attach_batch_response_listener.assert_called_once()
        call_kwargs = t._attach_batch_response_listener.call_args[1]
        assert call_kwargs.get("project_id") == "myproject"

    @pytest.mark.asyncio
    async def test_raises_when_setup_not_called(self) -> None:
        """generate_character_images raises RuntimeError if setup() not called."""
        t = UiAutomationTransport()  # _setup_done = False
        req = GenerateImageRequest(prompt="x", model=Model.NARWHAL, aspect=Aspect.LANDSCAPE)
        with pytest.raises(RuntimeError, match="setup.*must be called"):
            await t.generate_character_images(
                project_id="p",
                entity_id="e",
                request=req,
                image_reference_index=0,
                locale="en",
            )


# ---------------------------------------------------------------------------
# Regression: real CharacterImageRequest field access (issue caught by live e2e)
# ---------------------------------------------------------------------------


class TestCharacterImageRequestFieldContract:
    """Lock the wire between ``CharacterImageRequest`` and model selection.

    Characters have NO aspect-ratio control and NO per-generation settings
    panel — only the editor's own model picker.  ``_generate_character_images_locked``
    must drive a REAL ``CharacterImageRequest`` (no ``.count``, no ``.aspect``)
    without AttributeError, calling ``_select_character_model`` with the request's
    model alias and ``_await_captured`` with the per-slot ``expected_count`` of 1.

    These tests build a REAL ``CharacterImageRequest`` and replace
    ``_select_character_model`` with a spy, forcing the real attribute access to
    execute (a stray ``request.aspect`` / ``request.count`` would raise).
    """

    @staticmethod
    def _build_transport_with_model_spy(
        *,
        fixture: dict[str, Any],
        project_id: str = "proj-1",
    ) -> tuple[UiAutomationTransport, AsyncMock, list[Any]]:
        """Wire a transport where ``_select_character_model`` is a SPY.

        Returns ``(transport, model_spy, await_count_calls)`` where ``model_spy``
        records every ``(args, kwargs)`` it was called with and
        ``await_count_calls`` collects the ``expected_count`` passed to
        ``_await_captured``.  Only Playwright/browser-touching steps are stubbed.
        """
        t = UiAutomationTransport()
        t._setup_done = True  # type: ignore[attr-defined]
        page = MagicMock()
        page.url = f"https://labs.google/fx/pt/tools/flow/project/{project_id}/character/e1"
        t._page = page  # type: ignore[attr-defined]

        t._enter_character_editor = AsyncMock()  # type: ignore[attr-defined]
        t._dismiss_blocking_overlays = AsyncMock(return_value=False)  # type: ignore[attr-defined]
        t._send_prompt = AsyncMock()  # type: ignore[attr-defined]
        t._click_character_slot_add = AsyncMock()  # type: ignore[attr-defined]

        # The SPY: real signature is _select_character_model(page, model_alias,
        # out_dir).  Record everything and return None — no browser touched.
        model_spy = AsyncMock(return_value=None)
        t._select_character_model = model_spy  # type: ignore[attr-defined]

        captured_response = _make_captured_response(fixture, project_id=project_id)
        await_count_calls: list[Any] = []

        async def _await_captured(
            _captured: list[Any],
            _timeout: float = 180.0,
            *,
            expected_count: Any = None,
            **_kw: Any,
        ) -> list[dict[str, Any]]:
            await_count_calls.append(expected_count)
            return [captured_response]

        t._await_captured = AsyncMock(side_effect=_await_captured)  # type: ignore[attr-defined]

        def _attach(
            _page: Any, *, project_id: str | None = None
        ) -> tuple[list[dict[str, Any]], Any]:
            return [], lambda: None

        t._attach_batch_response_listener = MagicMock(side_effect=_attach)  # type: ignore[attr-defined]

        return t, model_spy, await_count_calls

    @pytest.mark.asyncio
    async def test_drives_model_picker_without_attribute_error(self) -> None:
        """A REAL CharacterImageRequest (no .count, no .aspect) must drive the
        locked method without AttributeError; _select_character_model receives
        the request's model alias and _await_captured the per-slot count 1."""
        fixture = _load_fixture()
        t, model_spy, await_count_calls = self._build_transport_with_model_spy(fixture=fixture)

        # REAL DTO — CLI alias model, NO .count and NO .aspect attributes.
        req = CharacterImageRequest(prompt="x", model="nanopro")
        assert not hasattr(req, "count"), "guard: CharacterImageRequest must NOT have .count"
        assert not hasattr(req, "aspect"), "guard: CharacterImageRequest must NOT have .aspect"

        images, workflows = await t.generate_character_images(
            project_id="proj-1",
            entity_id="e1",
            request=req,
            image_reference_index=0,
            locale="pt",
        )

        # _select_character_model(page, model_alias, out_dir)
        model_spy.assert_called_once()
        call = model_spy.call_args
        model_alias = call.args[1]
        assert model_alias == "nanopro", (
            f"the request's model alias must reach _select_character_model; got {model_alias!r}"
        )

        # _await_captured must receive the per-slot count of 1 (hardcoded).
        assert await_count_calls == [1], (
            f"expected_count passed to _await_captured must be 1; got {await_count_calls!r}"
        )
        assert len(images) >= 1
        assert len(workflows) >= 1


# ---------------------------------------------------------------------------
# Tests: _select_character_model — editor model picker (best-effort, non-fatal)
# The character model picker's own tests now live in
# tests/api/transports/test_character_model_picker.py. The class that stood here
# asserted `nano2` must NOT click the dropdown, on the belief that Nano Banana 2
# is the editor's default. flow.google.com opens on Nano Banana Pro, so that
# assertion pinned the bug: `--model nano2` silently generated on Pro. The
# replacement reads the chip instead of assuming, and covers the three-tier menu
# and the Lite-prefix ambiguity the old fake could not express.

# ---------------------------------------------------------------------------
# Tests: _click_character_slot_add selector logic (live-DOM grounded)
# ---------------------------------------------------------------------------


class _FakeCandidate:
    """One ``add_2``-bearing ``[role=button]`` candidate in the fake editor DOM.

    Records whether it was clicked.  ``inner_text`` returns the candidate's
    accessible text — icon-only candidates reduce to exactly ``"add_2"``; the
    decoy carries a hidden label so its inner_text is longer.
    """

    def __init__(self, *, inner_text: str, visible: bool = True) -> None:
        self._inner_text = inner_text
        self._visible = visible
        self.clicked = False
        self.click = AsyncMock(side_effect=self._record_click)
        if visible:
            self.wait_for = AsyncMock()
        else:
            self.wait_for = AsyncMock(side_effect=Exception("not visible"))

    async def _record_click(self, *_a: Any, **_kw: Any) -> None:
        self.clicked = True

    async def inner_text(self) -> str:
        return self._inner_text


class _FakeSlotLocator:
    """Fake locator over the slot-add candidate list.

    Models the live DOM: index 0 is the icon-only slot-add ``[role=button]``
    (inner_text == ``"add_2"``), index 1 is the decoy ``<button>`` whose hidden
    text label lengthens its inner_text.  This is the inverse of the old
    ``.nth(1)`` heuristic — a correct implementation MUST pick index 0 here, so
    the old code (which clicked nth(1)) would fail this test.
    """

    def __init__(self, candidates: list[_FakeCandidate]) -> None:
        self._candidates = candidates
        # ``.first`` is the readiness anchor — wires to candidate 0.
        self.first = candidates[0] if candidates else _FakeCandidate(inner_text="")

    async def count(self) -> int:
        return len(self._candidates)

    def nth(self, n: int) -> _FakeCandidate:
        return self._candidates[n]


def _make_slot_add_page(candidates: list[_FakeCandidate]) -> MagicMock:
    """Fake page whose slot-add selector resolves to ``candidates``.

    Any other locator returns a benign MagicMock so unrelated calls don't crash.
    """
    page = MagicMock()
    page.url = "https://labs.google/fx/pt/tools/flow/project/p1/character/e1"
    page.wait_for_timeout = AsyncMock()
    page.screenshot = AsyncMock(return_value=b"")

    slot_sel = UiAutomationTransport._CHARACTER_SLOT_ADD_SELECTOR
    slot_loc = _FakeSlotLocator(candidates)

    def _locator(sel: str) -> Any:
        if sel == slot_sel:
            return slot_loc
        other = MagicMock()
        other.first = other
        other.wait_for = AsyncMock(side_effect=Exception("not visible"))
        other.click = AsyncMock()
        return other

    page.locator = MagicMock(side_effect=_locator)
    return page


class TestClickCharacterSlotAddSelector:
    """Proves the icon-only ``[role=button]`` is chosen, not ``.nth(1)``."""

    @pytest.mark.asyncio
    async def test_activates_current_body_mode_and_waits_for_face_reference(self) -> None:
        """Live 2026-07-26: Create Body reuses one Slate box and mounts the
        generated face reference; both signals are language-independent icons."""
        body_mode = _FakeCandidate(inner_text="accessibility_new Create Body")
        face_reference = _FakeCandidate(inner_text="cancel")
        legacy = _FakeCandidate(inner_text="add_2")
        page = MagicMock()
        page.url = "https://labs.google/fx/en/tools/flow/project/p1/character/e1"
        page.wait_for_timeout = AsyncMock()
        page.screenshot = AsyncMock(return_value=b"")

        references: list[_FakeCandidate] = []

        async def _activate_body_mode() -> None:
            body_mode.clicked = True
            references.append(face_reference)

        body_mode.click = AsyncMock(side_effect=_activate_body_mode)
        body_loc = _FakeSlotLocator([body_mode])
        reference_loc = _FakeSlotLocator(references)
        legacy_loc = _FakeSlotLocator([legacy])

        def _locator(sel: str) -> Any:
            if sel == UiAutomationTransport._CHARACTER_BODY_MODE_SELECTOR:
                return body_loc
            if sel == UiAutomationTransport._CHARACTER_BODY_REFERENCE_SELECTOR:
                return reference_loc
            if sel == UiAutomationTransport._CHARACTER_SLOT_ADD_SELECTOR:
                return legacy_loc
            raise AssertionError(f"unexpected selector: {sel}")

        page.locator = MagicMock(side_effect=_locator)
        t = _make_transport(page=page)

        shared_body_box = await t._click_character_slot_add(page)  # type: ignore[attr-defined]

        assert shared_body_box is True
        assert body_mode.clicked
        assert references == [face_reference]
        assert not legacy.clicked

    @pytest.mark.asyncio
    async def test_ignores_unscoped_accessibility_button(self) -> None:
        """The project-level Characters control shares ``accessibility_new``;
        body activation must use the button beside the portrait image."""
        # The production selector is a list of SCOPED forms (one per host). The
        # bare form below is the trap: it must never be asked for, because the
        # project-level Characters nav carries the same ligature.
        scoped_selector = UiAutomationTransport._CHARACTER_BODY_MODE_SELECTOR
        unscoped_selector = "button:has(i.google-symbols:text-is('accessibility_new'))"
        assert unscoped_selector not in scoped_selector.split(", "), (
            "body activation must stay scoped; a bare accessibility_new selector "
            "matches the Characters navigation control"
        )
        assert "flow-slot-chip-button" in scoped_selector, (
            "the migrated host scopes body mode by its <flow-slot-chip-button> "
            "component boundary; without it the Characters nav matches"
        )
        body_mode = _FakeCandidate(inner_text="accessibility_new Create Body")
        navigation = _FakeCandidate(inner_text="accessibility_new Characters")
        face_reference = _FakeCandidate(inner_text="cancel")
        references: list[_FakeCandidate] = []

        async def _activate_body_mode() -> None:
            body_mode.clicked = True
            references.append(face_reference)

        body_mode.click = AsyncMock(side_effect=_activate_body_mode)
        page = MagicMock()
        page.url = "https://labs.google/fx/en/tools/flow/project/p1/character/e1"
        page.wait_for_timeout = AsyncMock()
        page.screenshot = AsyncMock(return_value=b"")

        def _locator(sel: str) -> Any:
            if sel == scoped_selector:
                return _FakeSlotLocator([body_mode])
            if sel == unscoped_selector:
                return _FakeSlotLocator([navigation])
            if sel == UiAutomationTransport._CHARACTER_BODY_REFERENCE_SELECTOR:
                return _FakeSlotLocator(references)
            if sel == UiAutomationTransport._CHARACTER_SLOT_ADD_SELECTOR:
                return _FakeSlotLocator([])
            raise AssertionError(f"unexpected selector: {sel}")

        page.locator = MagicMock(side_effect=_locator)
        t = _make_transport(page=page)

        assert await t._click_character_slot_add(page) is True  # type: ignore[attr-defined]
        assert body_mode.clicked
        assert not navigation.clicked

    @pytest.mark.asyncio
    async def test_current_mode_settle_failure_does_not_fall_back_to_legacy(self) -> None:
        """Once Create Body is clicked, a stale reference chip must fail
        closed instead of mixing cohorts through the legacy add_2 path."""
        body_mode = _FakeCandidate(inner_text="accessibility_new Create Body")
        stale_reference = _FakeCandidate(inner_text="cancel")
        legacy = _FakeCandidate(inner_text="add_2")
        page = MagicMock()
        page.url = "https://labs.google/fx/en/tools/flow/project/p1/character/e1"
        page.wait_for_timeout = AsyncMock()
        page.screenshot = AsyncMock(return_value=b"")

        def _locator(sel: str) -> Any:
            if sel == UiAutomationTransport._CHARACTER_BODY_MODE_SELECTOR:
                return _FakeSlotLocator([body_mode])
            if sel == UiAutomationTransport._CHARACTER_BODY_REFERENCE_SELECTOR:
                return _FakeSlotLocator([stale_reference])
            if sel == UiAutomationTransport._CHARACTER_SLOT_ADD_SELECTOR:
                return _FakeSlotLocator([legacy])
            raise AssertionError(f"unexpected selector: {sel}")

        page.locator = MagicMock(side_effect=_locator)
        t = _make_transport(page=page)

        with pytest.raises(RuntimeError, match="reference did not mount"):
            await t._click_character_slot_add(page)  # type: ignore[attr-defined]

        assert body_mode.clicked
        assert not legacy.clicked

    @pytest.mark.asyncio
    async def test_clicks_icon_only_candidate_not_decoy(self) -> None:
        # Live-DOM order: [0] = icon-only slot-add, [1] = labeled decoy button.
        icon_only = _FakeCandidate(inner_text="add_2")
        # Decoy: <i>add_2</i> + hidden <span> label → inner_text has extra text.
        decoy = _FakeCandidate(inner_text="add_2 Adicionar imagem do personagem")
        page = _make_slot_add_page([icon_only, decoy])
        t = _make_transport(page=page)

        await t._click_character_slot_add(page)  # type: ignore[attr-defined]

        assert icon_only.clicked, "the icon-only slot-add [role=button] must be clicked"
        assert not decoy.clicked, (
            "the labeled decoy must NOT be clicked; the old .nth(1) heuristic "
            "would have clicked it (it is at index 1)"
        )

    @pytest.mark.asyncio
    async def test_picks_icon_only_when_decoy_is_first(self) -> None:
        # Robustness: even if the decoy renders FIRST, inner_text filtering wins
        # (pure positional .nth(0) or .nth(1) would both be wrong here).
        decoy = _FakeCandidate(inner_text="add_2 some hidden label")
        icon_only = _FakeCandidate(inner_text="add_2")
        page = _make_slot_add_page([decoy, icon_only])
        t = _make_transport(page=page)

        await t._click_character_slot_add(page)  # type: ignore[attr-defined]

        assert icon_only.clicked, "must select the icon-only candidate by inner_text, not position"
        assert not decoy.clicked, "labeled decoy must never be clicked"

    @pytest.mark.asyncio
    async def test_no_icon_only_candidate_is_non_fatal(self) -> None:
        # Only a labeled decoy present → no icon-only match → log + skip, no raise.
        decoy = _FakeCandidate(inner_text="add_2 label")
        page = _make_slot_add_page([decoy])
        t = _make_transport(page=page)

        # MUST NOT raise — best-effort slot-add.
        await t._click_character_slot_add(page)  # type: ignore[attr-defined]

        assert not decoy.clicked, "no icon-only candidate → nothing clicked"


# ---------------------------------------------------------------------------
# Tests: _submit_body_prompt — self-contained triptych prompt (locale-safe)
# ---------------------------------------------------------------------------


class _FakeSlateBox:
    """One Slate prompt box: focusable via click, holding mutable text.

    ``click`` records focus on the page. Locator-level ``press`` and
    ``press_sequentially`` re-focus this exact box before editing, while the
    page-level keyboard fakes follow the ambient focus. This distinction models
    the live focus-bounce race. ``inner_text`` reads are recorded in
    ``page.events`` so tests can assert the pre-fill is never read before the
    replacement.
    """

    def __init__(self, page: MagicMock, *, text: str, name: str) -> None:
        self._page = page
        self.text = text
        self.name = name
        self.wait_for = AsyncMock()
        self.click = AsyncMock(side_effect=lambda: setattr(page, "focused_box", self))

    async def inner_text(self) -> str:
        self._page.events.append(("read", self.name))
        return self.text

    async def evaluate(self, _expression: str) -> bool:
        self._page.events.append(("focus-check", self.name))
        return self._page.focused_box is self

    async def press(self, key: str) -> None:
        self._page.focused_box = self
        self._page.events.append(("press", self.name, key))
        if key == "Delete":
            self.text = ""

    async def press_sequentially(self, text: str) -> None:
        self._page.focused_box = self
        self._page.inserted.append(text)
        self._page.events.append(("insert", text))
        self.text += text


class _FakeSlateBoxList:
    """The locator for the character readiness anchor: N mounted prompt boxes."""

    def __init__(self, boxes: list[_FakeSlateBox]) -> None:
        self.boxes = boxes

    async def count(self) -> int:
        return len(self.boxes)

    def nth(self, index: int) -> _FakeSlateBox:
        return self.boxes[index]

    @property
    def first(self) -> _FakeSlateBox:
        return self.boxes[0]


_PORTRAIT_PREFILL = "portrait of a heroine"


def _make_body_prompt_page(
    *,
    body_prefill: str = "localized Flow triptych template",
    box_count: int = 2,
) -> tuple[MagicMock, list[_FakeSlateBox], list[str], list[str]]:
    """Fake two-composer character-editor page (Portrait / Create Body).

    Returns ``(page, boxes, inserted, submit_clicks)``: ``boxes[0]`` is the
    PORTRAIT prompt box (pre-filled with the portrait prompt), ``boxes[1]``
    (when ``box_count >= 2``) the body composer's own box pre-filled with
    Flow's localized template.  ``inserted`` collects every
    ``keyboard.insert_text`` argument; typing/clearing are routed to the
    currently-FOCUSED box; ``submit_clicks`` records submit-button clicks.
    """
    from gflow_cli.api.transports.ui_automation import (
        SUBMIT_BUTTON_SELECTORS,
    )

    page = MagicMock()
    page.url = "https://labs.google/fx/pt/tools/flow/project/p1/character/e1"
    page.events = []
    page.focused_box = None
    page.wait_for_timeout = AsyncMock()
    page.screenshot = AsyncMock(return_value=b"")
    page.keyboard = MagicMock()

    inserted: list[str] = []
    page.inserted = inserted

    def _press(key: str) -> None:
        # Ctrl+A selects all inside the focused Slate box; Delete clears it.
        if key == "Delete" and page.focused_box is not None:
            page.focused_box.text = ""

    def _insert(txt: str) -> None:
        inserted.append(txt)
        page.events.append(("insert", txt))
        if page.focused_box is not None:
            page.focused_box.text += txt

    page.keyboard.press = AsyncMock(side_effect=_press)
    page.keyboard.insert_text = AsyncMock(side_effect=_insert)

    portrait = _FakeSlateBox(page, text=_PORTRAIT_PREFILL, name="portrait")
    body = _FakeSlateBox(page, text=body_prefill, name="body")
    boxes = [portrait, body][:box_count]
    box_list = _FakeSlateBoxList(boxes)

    # The body path now counts through the readiness anchor, which covers BOTH
    # frontends (labs Slate, migrated ProseMirror) — not PROMPT_INPUT_SELECTORS[0],
    # which is Slate-only and reported 0 boxes on a migrated editor.
    prompt_sel = UiAutomationTransport._CHARACTER_EDITOR_READY_SELECTOR
    submit_sels = set(SUBMIT_BUTTON_SELECTORS)
    submit_clicks: list[str] = []

    def _locator(sel: str) -> Any:
        if sel == prompt_sel:
            return box_list
        loc = MagicMock()
        loc.first = loc
        if sel in submit_sels:
            loc.wait_for = AsyncMock()
            loc.click = AsyncMock(side_effect=lambda: submit_clicks.append(sel))
        else:
            loc.wait_for = AsyncMock(side_effect=Exception("not visible"))
            loc.click = AsyncMock()
        return loc

    page.locator = MagicMock(side_effect=_locator)
    return page, boxes, inserted, submit_clicks


class TestSubmitBodyPrompt:
    """Self-contained triptych behavior — typed into the body slot's OWN box.

    The body slot must submit ``_BODY_TRIPTYCH_PREAMBLE + body_description``
    regardless of whatever Flow pre-filled the box with — it must NOT depend on
    reading/parsing the pre-filled text (locale-safe, timing-safe) — and it must
    NEVER touch the PORTRAIT prompt box (live corruption 2026-07-25, 0.43.0:
    the triptych prompt replaced the portrait prompt in the two-button
    Portrait / Create Body editor).
    """

    @pytest.mark.asyncio
    async def test_submits_self_contained_prompt_replacing_prefill(self) -> None:
        """The submitted text equals PREAMBLE + description, REPLACING whatever
        Flow pre-filled the body box with (here a localized template string)."""
        from gflow_cli.api.transports.ui_automation import _BODY_TRIPTYCH_PREAMBLE

        # The body box is pre-filled with a (Portuguese) Flow template carrying
        # a bracketed placeholder — none of which must leak into the submission.
        flow_prefill = (
            "Tríptico de corpo inteiro em três ângulos diferentes: de frente, "
            "visualização lateral (3/4) e de costas. fundo branco sólido. "
            "[DESCREVA O CORPO E A ROUPA]"
        )
        page, _boxes, inserted, _clicks = _make_body_prompt_page(body_prefill=flow_prefill)
        t = _make_transport(page=page)

        await t._submit_body_prompt(  # type: ignore[attr-defined]
            page, "red raincoat, rubber boots", boxes_before=1
        )

        expected = _BODY_TRIPTYCH_PREAMBLE + "red raincoat, rubber boots"
        assert inserted == [expected], (
            f"submitted text must be the self-contained triptych prompt + "
            f"description, independent of the pre-fill; got {inserted}"
        )
        # None of Flow's pre-filled template leaked through.
        assert "Tríptico" not in inserted[0]
        assert "[DESCREVA O CORPO E A ROUPA]" not in inserted[0]
        assert "red raincoat, rubber boots" in inserted[0]

    @pytest.mark.asyncio
    async def test_triptych_instruction_always_present(self) -> None:
        """The front/side/back triptych instruction is guaranteed in the
        submitted prompt regardless of what the box was pre-filled with."""
        # Pre-fill the box with an empty string AND a totally different language
        # template across two runs — the triptych instruction must appear both
        # times because it comes from gflow, not from the box.
        for prefill in ("", "Some unrelated localized template text."):
            page, _boxes, inserted, _clicks = _make_body_prompt_page(body_prefill=prefill)
            t = _make_transport(page=page)

            await t._submit_body_prompt(  # type: ignore[attr-defined]
                page, "warrior outfit", boxes_before=1
            )

            submitted = inserted[0]
            assert "front, side (3/4), and back" in submitted, (
                f"front/side/back triptych instruction must always be present; got {submitted!r}"
            )
            assert submitted.endswith("warrior outfit")

    @pytest.mark.asyncio
    async def test_types_into_body_box_not_portrait(self) -> None:
        """Regression (live 2026-07-25, 0.43.0): the triptych prompt must land
        in the body slot's OWN box; the portrait prompt box stays untouched."""
        from gflow_cli.api.transports.ui_automation import _BODY_TRIPTYCH_PREAMBLE

        page, boxes, _inserted, submit_clicks = _make_body_prompt_page()
        portrait, body = boxes
        t = _make_transport(page=page)

        await t._submit_body_prompt(page, "red raincoat", boxes_before=1)  # type: ignore[attr-defined]

        assert portrait.text == _PORTRAIT_PREFILL, (
            f"portrait prompt box must NOT be overwritten; got {portrait.text!r}"
        )
        assert body.text == _BODY_TRIPTYCH_PREAMBLE + "red raincoat"
        assert len(submit_clicks) == 1, "the body prompt must be submitted exactly once"

    @pytest.mark.asyncio
    async def test_types_into_shared_box_after_body_mode_settles(self) -> None:
        """Live 2026-07-26: Create Body reuses the one mounted Slate editor;
        the attached-face settle signal makes that shared box safe to use."""
        from gflow_cli.api.transports.ui_automation import _BODY_TRIPTYCH_PREAMBLE

        page, boxes, inserted, submit_clicks = _make_body_prompt_page(box_count=1)
        shared_box = boxes[0]
        shared_box.text = "Describe body and outfit...."
        shared_box.name = "shared-body"
        t = _make_transport(page=page)

        await t._submit_body_prompt(  # type: ignore[attr-defined]
            page,
            "red raincoat",
            boxes_before=1,
            shared_body_box=True,
        )

        assert inserted == [_BODY_TRIPTYCH_PREAMBLE + "red raincoat"]
        assert shared_box.text == _BODY_TRIPTYCH_PREAMBLE + "red raincoat"
        assert len(submit_clicks) == 1

    @pytest.mark.asyncio
    async def test_raises_when_body_box_never_mounts(self, monkeypatch: Any) -> None:
        """If no NEW box mounts after slot-add, the body step must ABORT before
        typing — typing would land in the portrait box (the live corruption)."""
        from gflow_cli.api.transports import _ui_prompt as _uip

        monkeypatch.setattr(_uip, "_BODY_SLOT_MOUNT_TIMEOUT_S", 0.05)
        page, _boxes, inserted, submit_clicks = _make_body_prompt_page(box_count=1)
        t = _make_transport(page=page)

        with pytest.raises(RuntimeError, match="portrait"):
            await t._submit_body_prompt(  # type: ignore[attr-defined]
                page, "warrior outfit", boxes_before=1
            )

        assert inserted == [], "nothing may be typed when the body box is missing"
        assert submit_clicks == [], "nothing may be submitted when the body box is missing"

    @pytest.mark.asyncio
    async def test_waits_for_body_box_to_mount(self) -> None:
        """The mount gate POLLS: a body box appearing a beat after slot-add
        (mode switch settling) is bound once mounted — no fixed-sleep race."""
        page, boxes, _inserted, submit_clicks = _make_body_prompt_page(box_count=1)
        body = _FakeSlateBox(page, text="localized template", name="body")

        ticks: list[int] = []

        def _tick(_ms: int) -> None:
            ticks.append(_ms)
            if len(ticks) == 2 and len(boxes) == 1:
                boxes.append(body)  # the body composer mounts on the 2nd poll

        page.wait_for_timeout = AsyncMock(side_effect=_tick)
        t = _make_transport(page=page)

        await t._submit_body_prompt(page, "warrior outfit", boxes_before=1)  # type: ignore[attr-defined]

        assert "warrior outfit" in body.text
        assert len(submit_clicks) == 1

    @pytest.mark.asyncio
    async def test_aborts_before_edit_when_body_box_does_not_retain_focus(self) -> None:
        """If Flow bounces focus back to the portrait composer, abort before
        any destructive input because Flow autosaves prompt edits via PATCH."""
        page, boxes, inserted, submit_clicks = _make_body_prompt_page()
        portrait, body = boxes
        # Simulate the live race: clicking the body box leaves focus on PORTRAIT.
        body.click = AsyncMock(side_effect=lambda: setattr(page, "focused_box", portrait))
        t = _make_transport(page=page)

        with pytest.raises(RuntimeError, match="wrong prompt box"):
            await t._submit_body_prompt(  # type: ignore[attr-defined]
                page, "red raincoat", boxes_before=1
            )

        assert portrait.text == _PORTRAIT_PREFILL, "wrong focus must not mutate the portrait"
        assert body.text == "localized Flow triptych template"
        assert inserted == [], "must abort before typing into any prompt box"
        assert submit_clicks == [], "must abort BEFORE submit on a wrong-box landing"

    @pytest.mark.asyncio
    async def test_aborts_before_edit_when_focus_cannot_be_verified(self) -> None:
        """A detached/unstable body box must fail closed before autosaved edits."""
        page, boxes, inserted, submit_clicks = _make_body_prompt_page()
        portrait, body = boxes
        body.evaluate = AsyncMock(side_effect=RuntimeError("detached during focus check"))
        t = _make_transport(page=page)

        with pytest.raises(RuntimeError, match="Could not verify body prompt focus"):
            await t._submit_body_prompt(  # type: ignore[attr-defined]
                page, "red raincoat", boxes_before=1
            )

        assert portrait.text == _PORTRAIT_PREFILL
        assert inserted == []
        assert submit_clicks == []

    @pytest.mark.asyncio
    async def test_locator_scoped_input_survives_focus_bounce_after_precheck(self) -> None:
        """A focus bounce cannot redirect locator-scoped edits to the portrait."""
        from gflow_cli.api.transports.ui_automation import _BODY_TRIPTYCH_PREAMBLE

        page, boxes, inserted, submit_clicks = _make_body_prompt_page()
        portrait, body = boxes

        def _verify_then_bounce(_expression: str) -> bool:
            page.focused_box = portrait
            return True

        body.evaluate = AsyncMock(side_effect=_verify_then_bounce)
        t = _make_transport(page=page)

        await t._submit_body_prompt(  # type: ignore[attr-defined]
            page, "red raincoat", boxes_before=1
        )

        expected = _BODY_TRIPTYCH_PREAMBLE + "red raincoat"
        assert portrait.text == _PORTRAIT_PREFILL
        assert body.text == expected
        assert inserted == [expected]
        assert len(submit_clicks) == 1
        page.keyboard.press.assert_not_awaited()
        page.keyboard.insert_text.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_readback_failure_aborts_before_submit(self) -> None:
        """An unstable/detached Slate box must fail closed after typing."""
        page, boxes, _inserted, submit_clicks = _make_body_prompt_page()
        _portrait, body = boxes
        body.inner_text = AsyncMock(side_effect=RuntimeError("detached during readback"))
        t = _make_transport(page=page)

        with pytest.raises(RuntimeError, match="Could not verify body prompt isolation"):
            await t._submit_body_prompt(  # type: ignore[attr-defined]
                page, "red raincoat", boxes_before=1
            )

        assert submit_clicks == []

    @pytest.mark.asyncio
    async def test_prefill_read_only_after_replacement(self) -> None:
        """The body path must not DEPEND on the pre-filled template: no box is
        read before the replacement text is inserted (the post-type readback
        guard is the only reader)."""
        page, _boxes, _inserted, _clicks = _make_body_prompt_page()
        t = _make_transport(page=page)

        await t._submit_body_prompt(page, "body desc", boxes_before=1)  # type: ignore[attr-defined]

        events = page.events
        insert_at = next(i for i, ev in enumerate(events) if ev[0] == "insert")
        early_reads = [ev for ev in events[:insert_at] if ev[0] == "read"]
        assert early_reads == [], (
            f"pre-fill must never be read before the replacement; events={events}"
        )

    @pytest.mark.asyncio
    async def test_logs_self_contained_template(self, monkeypatch: Any) -> None:
        """``ui_automation.body_prompt_templated`` is logged with
        ``template='self_contained'`` and a length — NO body text."""
        from gflow_cli.api.transports import _ui_prompt as _uip

        events: list[tuple[str, dict[str, Any]]] = []
        monkeypatch.setattr(
            _uip.log,
            "info",
            lambda event, **kw: events.append((event, kw)),
        )

        page, _boxes, _inserted, _clicks = _make_body_prompt_page(body_prefill="template")
        t = _make_transport(page=page)

        await t._submit_body_prompt(page, "red raincoat", boxes_before=1)  # type: ignore[attr-defined]

        templated = [kw for ev, kw in events if ev == "ui_automation.body_prompt_templated"]
        assert len(templated) == 1, f"templated event must be logged once; got {events}"
        kw = templated[0]
        assert kw.get("template") == "self_contained"
        assert isinstance(kw.get("prompt_len"), int) and kw["prompt_len"] > 0
        # No raw body text in the log payload.
        assert "red raincoat" not in str(kw)


# ---------------------------------------------------------------------------
# Tests: format_character_prompt — editor "Format" button (best-effort, non-fatal)
#
# The button is labelled "Format" in EN, but the label is NOT the anchor: Flow
# renders UI text in the Chrome profile language, so the cascade leads with the
# locale-stable Material Symbols ligature and keeps EN text as a last resort
# ([[flow-locale-leak-icon-ligatures]], incident #56).
# ---------------------------------------------------------------------------


class _FakeFormatButton:
    """The prompt-format button, matched by one selector in the cascade."""

    def __init__(self, *, visible: bool = True, enabled: bool = True) -> None:
        self.clicked = False
        self.first = self
        self.last = self
        self.count = AsyncMock(return_value=1)
        self.is_visible = AsyncMock(return_value=visible)
        self.is_enabled = AsyncMock(return_value=enabled)
        self.click = AsyncMock(side_effect=self._record)

    async def _record(self, *_a: Any, **_kw: Any) -> None:
        self.clicked = True


TYPED = "girl, red hair, sad"
REWRITTEN = (
    "Medium studio shot of a young girl with vibrant red hair and a sorrowful, "
    "melancholic expression, captured with a 50mm lens on a neutral background."
)


class _FakePromptBox:
    """The composer, whose text is replaced once Flow's rewrite lands.

    Models the ONE thing the live measurement established: the swap is discrete
    (19 -> 651 chars in a single step, 2026-09-07), and it happens some polls
    after the click rather than within the click itself.
    """

    def __init__(self, before: str, after: str | None, *, change_after_reads: int = 2) -> None:
        self._before = before
        self._after = after
        self._change_after_reads = change_after_reads
        self.reads = 0

    async def inner_text(self) -> str:
        self.reads += 1
        if self._after is not None and self.reads > self._change_after_reads:
            return self._after
        return self._before


class _FakeClearingPromptBox:
    """Models Flow's real sequence: typed -> "" (cleared) -> rewritten.

    The empty window is what a fixed-cadence poll can land in, and what the original
    `abs()` gate accepted as a rewrite.
    """

    def __init__(self, before: str, after: str) -> None:
        self._seq = [before, before, "", "", after]
        self.reads = 0
        self.saw_empty = False

    async def inner_text(self) -> str:
        v = self._seq[min(self.reads, len(self._seq) - 1)]
        self.reads += 1
        if v == "":
            self.saw_empty = True
        return v


def _make_format_page(
    *,
    matching_selector: str | None = PROMPT_FORMAT_SELECTORS[0],
    enabled: bool = True,
    disabled_selectors: tuple[str, ...] = (),
    box_count: int = 1,
) -> tuple[MagicMock, _FakeFormatButton]:
    """Fake page where only ``matching_selector`` resolves to a visible button.

    ``disabled_selectors`` resolve to a visible-but-DISABLED button, so a cascade
    that aborts on the first disabled entry can be told apart from one that keeps
    walking. ``box_count`` drives the prompt-box count the locator scoping reads.
    """
    button = _FakeFormatButton(enabled=enabled)

    page = MagicMock()
    page.url = "https://labs.google/fx/pt/tools/flow/project/p1/character/e1"
    page.wait_for_timeout = AsyncMock()

    def _locator(sel: str) -> Any:
        if sel == matching_selector:
            return button
        if sel in disabled_selectors:
            blocked = _FakeFormatButton(enabled=False)
            return blocked
        miss = MagicMock()
        miss.first = miss
        miss.last = miss
        miss.count = AsyncMock(return_value=box_count if "textbox" in sel else 0)
        miss.is_visible = AsyncMock(return_value=False)
        miss.is_enabled = AsyncMock(return_value=False)
        miss.click = AsyncMock()
        return miss

    page.locator = MagicMock(side_effect=_locator)
    return page, button


class TestFormatCharacterPrompt:
    @pytest.fixture(autouse=True)
    def _fast_rewrite_budget(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Shrink the 30s production budget, and count it in reads, not wall time.

        `page.wait_for_timeout` is a mock here, so the poll loop never sleeps. On the
        real clock it spun for the whole budget in the never-lands cases, and a case
        whose rewrite lands after a few polls failed whenever a loaded CI runner
        stalled the test for longer than the budget. Each `time.monotonic()` read now
        advances 1 ms, so the budget is a fixed number of polls on any machine. The
        VALUE is not what these tests are about; the observe-or-report-failure
        behaviour is.
        """
        from gflow_cli.api.transports import _ui_prompt as mod

        class _TickingClock:
            now = 0.0

            def monotonic(self) -> float:
                self.now += 0.001
                return self.now

        monkeypatch.setattr(mod, "time", _TickingClock())
        monkeypatch.setattr(mod, "_FORMAT_REWRITE_TIMEOUT_S", 0.3)
        monkeypatch.setattr(mod, "_FORMAT_REWRITE_POLL_MS", 1)

    @pytest.mark.asyncio
    async def test_clicks_structural_selector_first(self) -> None:
        """The custom element is the primary anchor — not a ligature, not the EN label.

        `<flow-format-prompt-button>` is a component boundary rather than a layout
        accident, so it survives both a carrier-tag change and a translation. The
        ligature entries behind it are the per-frontend fallbacks (#727).
        """
        page, button = _make_format_page()
        t = _make_transport(page=page)

        box = _FakePromptBox(TYPED, REWRITTEN)
        assert await t.format_character_prompt(page, prompt_box=box, typed_text=TYPED) is True
        assert button.clicked
        # The structural selector is tried before any ligature/aria-label/text
        # selector. Filtered to the cascade because the first locator() call is now
        # the prompt-box count that decides first-vs-last scoping.
        tried = [
            c.args[0] for c in page.locator.call_args_list if c.args[0] in PROMPT_FORMAT_SELECTORS
        ]
        assert tried and tried[0] == PROMPT_FORMAT_SELECTORS[0]
        assert "flow-format-prompt-button" in PROMPT_FORMAT_SELECTORS[0]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("index", range(len(PROMPT_FORMAT_SELECTORS)))
    async def test_falls_through_cascade_to_later_selector(self, index: int) -> None:
        """A miss on an earlier anchor keeps walking — every entry must be reachable.

        Parametrized over the WHOLE cascade rather than just the last entry: #727's
        `<mat-icon>` carrier sits at index 1, and a fall-through test pinned to
        ``[-1]`` would never have driven it.
        """
        page, button = _make_format_page(matching_selector=PROMPT_FORMAT_SELECTORS[index])
        t = _make_transport(page=page)

        box = _FakePromptBox(TYPED, REWRITTEN)
        assert await t.format_character_prompt(page, prompt_box=box, typed_text=TYPED) is True
        assert button.clicked

    @pytest.mark.asyncio
    async def test_button_not_found_is_non_fatal(self) -> None:
        """No button anywhere → False, no raise: the prompt still submits as typed."""
        page, button = _make_format_page(matching_selector=None)
        t = _make_transport(page=page)

        box = _FakePromptBox(TYPED, REWRITTEN)
        assert await t.format_character_prompt(page, prompt_box=box, typed_text=TYPED) is False
        assert not button.clicked

    @pytest.mark.asyncio
    async def test_disabled_button_is_never_clicked(self) -> None:
        """Flow ships this button ``disabled`` on an empty prompt, and a disabled
        button is still visible — clicking it would stall on Playwright's
        actionability wait instead of failing fast."""
        page, button = _make_format_page(enabled=False)
        t = _make_transport(page=page)

        box = _FakePromptBox(TYPED, REWRITTEN)
        assert await t.format_character_prompt(page, prompt_box=box, typed_text=TYPED) is False
        assert not button.clicked, "a disabled button must never be handed to click()"

    @pytest.mark.asyncio
    async def test_click_carries_explicit_timeout(self) -> None:
        """Never inherit Playwright's 30s default on a nicety in front of submit."""
        page, button = _make_format_page()
        t = _make_transport(page=page)

        box = _FakePromptBox(TYPED, REWRITTEN)
        await t.format_character_prompt(page, prompt_box=box, typed_text=TYPED)

        assert button.click.await_args is not None
        assert button.click.await_args.kwargs.get("timeout") is not None

    @pytest.mark.asyncio
    async def test_locator_exception_does_not_escape(self) -> None:
        """A selector Playwright rejects is skipped, not propagated."""
        page, _button = _make_format_page(matching_selector=None)
        page.locator = MagicMock(side_effect=Exception("invalid selector"))
        t = _make_transport(page=page)

        box = _FakePromptBox(TYPED, REWRITTEN)
        assert await t.format_character_prompt(page, prompt_box=box, typed_text=TYPED) is False

    @pytest.mark.asyncio
    async def test_no_ligature_selector_uses_has_text(self) -> None:
        """``:has-text()`` is invalid inside ``:has()`` — the cascade must use ``:text``."""
        inside_has = [s for s in PROMPT_FORMAT_SELECTORS if ":has(" in s]
        assert inside_has, "cascade must carry at least one :has() ligature selector"
        assert all(":has-text(" not in s for s in inside_has)

    @pytest.mark.asyncio
    async def test_returns_true_only_when_the_rewrite_is_observed(self) -> None:
        """#727 part 2: the click is not the effect.

        Flow rewrites server-side — measured landing at ~5.4s via a `batchexecute`
        round trip, while the old code waited ~0.5s and returned True. So a click
        that succeeded still meant the reshaped prompt was discarded by the submit
        on the very next line. `True` must now mean the composer's text actually
        changed, not that a button was pressed.
        """
        page, button = _make_format_page()
        box = _FakePromptBox(TYPED, REWRITTEN)
        t = _make_transport(page=page)

        assert await t.format_character_prompt(page, prompt_box=box, typed_text=TYPED) is True
        assert button.clicked
        assert box.reads > 1, "must poll the box, not return on the click"

    @pytest.mark.asyncio
    async def test_a_cleared_box_is_not_a_rewrite(self) -> None:
        """#745: Flow CLEARS the box before repopulating it. An empty read is not success.

        The gate was `abs(len(current) - len(typed)) >= MIN_DELTA`, and `abs` accepts
        change in EITHER direction. A poll landing in the clear-then-repopulate window
        reads "" -> abs(0 - 19) = 19 >= 16 -> passes. `prompt_formatted` would log
        `prompt_len_after=0` and `_send_prompt` calls `_click_submit` on the very next
        line, submitting an EMPTY prompt on a path that spends image quota.

        A success signal that fires on the ABSENCE of the thing it measures is the exact
        defect #727 was about, rebuilt inside its own fix.
        """
        page, _button = _make_format_page()
        box = _FakePromptBox(TYPED, "", change_after_reads=1)
        t = _make_transport(page=page)

        assert await t.format_character_prompt(page, prompt_box=box, typed_text=TYPED) is False, (
            "an emptied box must never count as a rewrite"
        )

    @pytest.mark.asyncio
    async def test_a_rewrite_seen_after_a_clear_still_counts(self) -> None:
        """The clear is transient — the real rewrite that follows must still be observed."""
        page, _button = _make_format_page()
        box = _FakeClearingPromptBox(TYPED, REWRITTEN)
        t = _make_transport(page=page)

        assert await t.format_character_prompt(page, prompt_box=box, typed_text=TYPED) is True
        assert box.saw_empty, "fixture must actually exercise the empty window"

    @pytest.mark.asyncio
    async def test_returns_false_when_the_rewrite_never_lands(self) -> None:
        """A click with no observable effect is a failure, reported as one.

        This is the case the old code called success: it is the absence of a
        completion inside a window we chose, and recording that as a completion
        is the defect class, not the timeout value.
        """
        page, button = _make_format_page()
        box = _FakePromptBox(TYPED, None)
        t = _make_transport(page=page)

        assert await t.format_character_prompt(page, prompt_box=box, typed_text=TYPED) is False
        assert button.clicked, "the button was still clicked — only the effect is missing"

    @pytest.mark.asyncio
    async def test_whitespace_churn_is_not_a_rewrite(self) -> None:
        """Slate/ProseMirror re-render and normalise; raw `!=` would fire on that.

        A length delta is the guard: the observed rewrite was 19 -> 651 chars, so
        real reshaping moves the length by far more than normalisation can.
        """
        page, _button = _make_format_page()
        box = _FakePromptBox(TYPED, TYPED + "  ")
        t = _make_transport(page=page)

        assert await t.format_character_prompt(page, prompt_box=box, typed_text=TYPED) is False

    @pytest.mark.asyncio
    async def test_a_disabled_entry_does_not_abort_the_cascade(self) -> None:
        """A disabled match means THAT anchor is wrong, not that the feature is gone.

        The old code `return False`d on the first visible-but-disabled entry, so a
        stale anchor resolving to some other disabled button killed every remaining
        selector — including the one that would have worked.
        """
        page, button = _make_format_page(
            matching_selector=PROMPT_FORMAT_SELECTORS[2],
            disabled_selectors=(PROMPT_FORMAT_SELECTORS[0],),
        )
        box = _FakePromptBox(TYPED, REWRITTEN)
        t = _make_transport(page=page)

        assert await t.format_character_prompt(page, prompt_box=box, typed_text=TYPED) is True
        assert button.clicked

    @pytest.mark.asyncio
    async def test_never_logs_the_prompt_text(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Flow ELABORATES a terse description into a detailed physical one.

        The rewrite is more PII-dense than the user's input, and structlog is not
        governed by GFLOW_CLI_HISTORY_PROMPTS, so no operator control applies to it.
        Lengths and the stable hash only — never the text, and never a truncated
        head, which is exactly where the physical description lands.
        """
        from gflow_cli.api.transports import _ui_prompt as mod

        recorded: list[tuple[str, dict[str, Any]]] = []

        class _Spy:
            def _capture(self, event: str, **kw: Any) -> None:
                recorded.append((event, kw))

            info = warning = debug = error = _capture

        monkeypatch.setattr(mod, "log", _Spy())

        page, _button = _make_format_page()
        box = _FakePromptBox(TYPED, REWRITTEN)
        t = _make_transport(page=page)
        await t.format_character_prompt(page, prompt_box=box, typed_text=TYPED)

        assert recorded, "expected telemetry"
        for event, kw in recorded:
            blob = repr(kw)
            assert TYPED not in blob, f"{event} leaked the typed prompt: {kw}"
            for fragment in REWRITTEN.split(", "):
                assert fragment not in blob, f"{event} leaked the rewritten prompt: {kw}"

    def test_cascade_covers_both_ligature_carriers(self) -> None:
        """#727: labs renders the ligature in ``<i class=google-symbols>``, the
        migrated Angular frontend in ``<mat-icon>``.  Anchoring on one host's
        carrier is what made this flag a silent no-op — the whole cascade
        returned 0 matches on ``flow.google.com`` while the button was visible
        (measured 2026-09-07, ``scripts/dev/spike_character_prompt_format.py``)."""
        joined = " ".join(PROMPT_FORMAT_SELECTORS)
        assert "mat-icon:text-is('personal_recommendations')" in joined, (
            "cascade must carry the migrated-host <mat-icon> carrier"
        )
        assert "i.google-symbols:text-is('personal_recommendations')" in joined, (
            "cascade must keep the labs <i class=google-symbols> carrier"
        )

    def test_cascade_carries_no_display_label_anchor(self) -> None:
        """#727: the EN ``span:text-is('Format')`` fallback was dead weight — Flow
        localises that span (``"Formatar"`` on a pt account), so it can never
        match a non-EN profile.  Display labels are banned as anchors by the
        locale-invariance rule in AGENTS.md; the cascade must stay structural.

        Enforced by whitelist, not by banning one spelling.  A guard that rejected
        only the literal ``'Format'`` passed for ``"Format"``, for
        ``[aria-label*="Format"]``, and — worst — for ``'Formatar'``, the exact
        string this spike observed live.  Banning spellings loses to translation
        by construction, so every text argument in the cascade must instead BE a
        known Material Symbols ligature.
        """
        allowed_text_args = {"personal_recommendations"}
        for selector in PROMPT_FORMAT_SELECTORS:
            assert "aria-label" not in selector, (
                f"{selector!r} anchors on aria-label, which Flow localises "
                '(observed: aria-label="Formatar" on a pt account)'
            )
            for match in re.finditer(r"""(?:text-is|text|has-text)\(\s*['"](.*?)['"]""", selector):
                arg = match.group(1)
                assert arg in allowed_text_args, (
                    f"{selector!r} matches on the text {arg!r}, which is not a known "
                    f"locale-invariant ligature {sorted(allowed_text_args)} — Flow "
                    "translates display labels, so this can only ever match one locale"
                )
