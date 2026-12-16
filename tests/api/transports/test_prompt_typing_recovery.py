"""Regression tests for prompt-typing focus recovery when late dialogs open (#1939)."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from gflow_cli.api.transports import (
    migrated_character,
    migrated_extend,
    migrated_video_edit,
)
from gflow_cli.api.transports._mc_common import _CARET_TO_END_JS, COMPOSER
from gflow_cli.api.transports._mc_page_guards import (
    CHANGELOG_DISMISS,
    PROMO_DIALOG_CLOSE,
    PROMPT_TEXT_JS,
    _read_prompt_state,
    dismiss_late_overlays,
    insert_prompt_text,
    normalize_prompt,
)
from gflow_cli.api.transports.migrated_composer import MigratedComposer
from gflow_cli.api.video import EditVideoRequest
from gflow_cli.errors import UiSelectorDriftError


class _FakeLocator:
    def __init__(self, page: _FakePromptPage, selector: str) -> None:
        self._page = page
        self._selector = selector

    @property
    def first(self) -> _FakeLocator:
        return self

    def locator(self, _sel: str) -> _FakeLocator:
        return self

    async def count(self) -> int:
        if self._selector in (CHANGELOG_DISMISS, PROMO_DIALOG_CLOSE):
            return 1 if self._page.visible_overlay == self._selector else 0
        return 1

    async def is_visible(self) -> bool:
        return self._page.visible_overlay == self._selector

    async def wait_for(self, **_kw: Any) -> None:
        return None

    async def click(self, **_kw: Any) -> None:
        self._page.clicks.append(self._selector)
        if self._selector in (CHANGELOG_DISMISS, PROMO_DIALOG_CLOSE):
            if self._page.overlay_click_fails:
                raise RuntimeError("overlay click failed")
            self._page.visible_overlay = None
            self._page.focus = "none"
            return
        if self._selector == self._page.box_selector:
            if self._page.steal_on_box_click and not self._page.stole_once:
                # The dialog opens as the click settles, before the caller's clear.
                self._page.stole_once = True
                self._page.visible_overlay = self._page.steal_overlay
                self._page.focus = "dialog"
                return
            self._page.focus = "box"


class _FakeKeyboard:
    def __init__(self, page: _FakePromptPage) -> None:
        self._page = page

    async def insert_text(self, text: str) -> None:
        self._page.inserts.append(text)
        if self._page.force_box_text is not None:
            return
        if self._page.mangle is not None:
            self._page.box_text += self._page.mangle
            return
        if self._page.focus != "box":
            self._page.dialog_text += text
            return
        if self._page.steal_on_first_insert and not self._page.stole_once:
            # Input.insertText is one call: the late dialog takes all of it or none.
            self._page.visible_overlay = self._page.steal_overlay
            self._page.focus = "dialog"
            self._page.stole_once = True
            self._page.dialog_text += text
            return
        self._page.box_text += text

    async def press(self, key: str) -> None:
        self._page.presses.append(key)
        if self._page.focus != "box":
            return
        if key == "ControlOrMeta+a":
            self._page.selected_all = True
        elif key == "Backspace":
            if self._page.selected_all:
                self._page.box_text = ""
                self._page.selected_all = False
            else:
                self._page.box_text = self._page.box_text[:-1]


class _FakePromptPage:
    def __init__(
        self,
        box_selector: str,
        *,
        initial_text: str = "",
        steal_overlay: str = CHANGELOG_DISMISS,
        steal_immediately: bool = False,
        steal_on_first_insert: bool = False,
        steal_on_box_click: bool = False,
        mangle: str | None = None,
        force_box_text: str | None = None,
        missing_dom: bool = False,
        overlay_click_fails: bool = False,
    ) -> None:
        self.box_selector = box_selector
        self.box_text = initial_text
        self.dialog_text = ""
        self.visible_overlay: str | None = steal_overlay if steal_immediately else None
        self.steal_overlay = steal_overlay
        self.steal_on_first_insert = steal_on_first_insert
        self.steal_on_box_click = steal_on_box_click
        self.mangle = mangle
        self.stole_once = False
        self.force_box_text = force_box_text
        self.missing_dom = missing_dom
        self.overlay_click_fails = overlay_click_fails
        self.focus = "dialog" if steal_immediately else "box"
        self.selected_all = False
        self.clicks: list[str] = []
        self.presses: list[str] = []
        self.inserts: list[str] = []
        self.evaluates: list[tuple[str, Any]] = []
        self.keyboard = _FakeKeyboard(self)

    def locator(self, selector: str) -> _FakeLocator:
        return _FakeLocator(self, selector)

    async def evaluate(self, expression: str, argument: Any = None) -> Any:
        self.evaluates.append((expression, argument))
        if expression == PROMPT_TEXT_JS:
            if self.missing_dom:
                return {"found": False, "text": None}
            text = self.force_box_text if self.force_box_text is not None else self.box_text
            return {"found": True, "text": text}
        return None


@pytest.mark.asyncio
async def test_composer_send_prompt_happy_path_skips_recovery() -> None:
    page = _FakePromptPage(COMPOSER)
    composer = MigratedComposer()

    await composer.send_prompt(page, "golden sunrise over misty hills")

    assert page.box_text == "golden sunrise over misty hills"
    assert page.inserts == ["golden sunrise over misty hills"]
    assert page.clicks == [COMPOSER]
    assert CHANGELOG_DISMISS not in page.clicks


@pytest.mark.asyncio
async def test_composer_send_prompt_recovers_when_changelog_takes_focus_before_typing(
    install_log_capture: Any,
) -> None:
    page = _FakePromptPage(COMPOSER, steal_immediately=True)
    composer = MigratedComposer()

    async def focus_then_steal(_p: Any, _loc: Any, **_kw: Any) -> None:
        # Simulate dialog opening right after composer click settled focus.
        page.clicks.append(COMPOSER)
        page.visible_overlay = CHANGELOG_DISMISS
        page.focus = "dialog"

    # After dialog dismissal, recovery restores focus cleanly.
    real_click = composer._click  # noqa: SLF001
    calls = 0

    async def scripted_click(p: Any, loc: Any, **kw: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == 1:
            await focus_then_steal(p, loc, **kw)
            return None
        return await real_click(p, loc, **kw)

    composer._click = scripted_click  # type: ignore[method-assign]  # noqa: SLF001

    await composer.send_prompt(page, "golden sunrise over misty hills")

    assert page.box_text == "golden sunrise over misty hills"
    assert CHANGELOG_DISMISS in page.clicks
    assert page.visible_overlay is None
    assert page.presses == []  # recovery never clears the box
    recovered = [
        e
        for e in install_log_capture.entries
        if e.get("event") == "migrated.prompt_typing_recovered"
    ]
    assert len(recovered) == 1
    assert recovered[0]["overlay_dismissed"] is True


@pytest.mark.asyncio
async def test_composer_append_recovers_without_clobbering_chips() -> None:
    page = _FakePromptPage(
        COMPOSER,
        initial_text=" ",
        steal_overlay=PROMO_DIALOG_CLOSE,
        steal_on_first_insert=True,
    )
    composer = MigratedComposer()

    await composer.send_prompt(page, "slowly panning left", append=True)

    assert page.box_text == " slowly panning left"
    assert PROMO_DIALOG_CLOSE in page.clicks
    assert page.presses == []  # never Ctrl+A / Backspace over existing mention chips
    assert any(expr == _CARET_TO_END_JS for expr, _ in page.evaluates)
    assert page.inserts == ["slowly panning left", "slowly panning left"]


@pytest.mark.asyncio
async def test_extend_prepare_prompt_recovers_with_and_without_references(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(migrated_extend, "_anchor", AsyncMock())

    # Without reference chips (append=False)
    page_plain = _FakePromptPage(
        migrated_extend.EXTEND_PROMPT,
        steal_on_first_insert=True,
    )
    await migrated_extend._prepare_extend_prompt(  # noqa: SLF001
        MigratedComposer(), page_plain, prompt="smooth dolly forward", ref_names=()
    )
    assert page_plain.box_text == "smooth dolly forward"
    assert CHANGELOG_DISMISS in page_plain.clicks

    # With reference chips (append=True): never presses Ctrl+A/Backspace
    page_refs = _FakePromptPage(
        migrated_extend.EXTEND_PROMPT,
        steal_on_first_insert=True,
    )
    composer = MagicMock(_mention_by_name=AsyncMock())
    await migrated_extend._prepare_extend_prompt(  # noqa: SLF001
        composer, page_refs, prompt="keep character walking", ref_names=("hero-a1b2c3d4.png",)
    )
    assert page_refs.box_text == "keep character walking"
    assert page_refs.presses == []
    assert CHANGELOG_DISMISS in page_refs.clicks


@pytest.mark.asyncio
async def test_clip_editor_edit_recovers_when_dialog_steals_focus(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # This fake counts every selector, so say the clip editor is not the agent-centric layout.
    monkeypatch.setattr(
        migrated_video_edit, "is_direct_command_surface", AsyncMock(return_value=False)
    )
    page = _FakePromptPage(
        migrated_video_edit.CLIP_EDITOR_PROMPT,
        initial_text="old clip prompt",
    )
    monkeypatch.setattr(migrated_video_edit, "_source_clip", AsyncMock(return_value={"wf": "1"}))
    monkeypatch.setattr(migrated_video_edit, "require_video_source", lambda *_a, **_k: "wf-1")
    monkeypatch.setattr(migrated_video_edit, "_confirm_editor", lambda *_a, **_k: None)
    monkeypatch.setattr(migrated_video_edit, "_anchor", AsyncMock())
    monkeypatch.setattr(migrated_video_edit, "_select_clip_editor_model", AsyncMock())
    monkeypatch.setattr(migrated_video_edit, "_caret_to_end", AsyncMock())

    async def fake_require_prompt(p: Any, _sel: str, prompt: str) -> None:
        assert " ".join(p.box_text.split()) == " ".join(prompt.split())

    monkeypatch.setattr(migrated_video_edit, "_require_prompt", fake_require_prompt)

    async def fake_clear(p: Any, sel: str) -> None:
        await p.locator(sel).first.click()
        p.box_text = ""
        # Simulate changelog popping up right after clearing, before insert_text
        p.visible_overlay = CHANGELOG_DISMISS
        p.focus = "dialog"

    monkeypatch.setattr(migrated_video_edit, "_clear_editor_prompt", fake_clear)

    req = EditVideoRequest(
        source_media_id="22222222-2222-2222-2222-222222222222", prompt="turn night into dawn"
    )
    wf, refs, _quote = await migrated_video_edit._prepare_clip_editor_edit(  # noqa: SLF001
        MigratedComposer(), page, req, project_id="11111111-1111-1111-1111-111111111111"
    )
    assert wf == "wf-1" and refs == ()
    assert page.box_text == "turn night into dawn"
    assert CHANGELOG_DISMISS in page.clicks


@pytest.mark.asyncio
async def test_character_generate_recovers_when_changelog_takes_focus(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = _FakePromptPage(
        migrated_character.PROMPT_BOX,
        initial_text="template placeholder",
        steal_on_first_insert=True,
    )
    captured_rpc: list[str] = []

    async def fake_rpc_replies(_p: Any, _r: Any, _click: Any, **_kw: Any) -> dict[str, Any]:
        captured_rpc.append(page.box_text)
        return {}

    monkeypatch.setattr(migrated_character, "_rpc_replies", fake_rpc_replies)

    await migrated_character._generate(  # noqa: SLF001
        page, "cyberpunk detective portrait", ("ogiZ0b",)
    )
    assert captured_rpc == ["cyberpunk detective portrait"]
    assert CHANGELOG_DISMISS in page.clicks


@pytest.mark.asyncio
async def test_unrecoverable_prompt_mismatch_raises_drift_after_single_retry() -> None:
    page = _FakePromptPage(COMPOSER, force_box_text="corrupted prompt")

    with pytest.raises(UiSelectorDriftError, match="corrupted prompt"):
        await insert_prompt_text(page, "intended prompt", selector=COMPOSER)

    assert len(page.inserts) == 2


@pytest.mark.asyncio
async def test_unexpected_text_raises_drift_without_retyping() -> None:
    # Something other than the prompt landed: retyping would duplicate it, so refuse.
    page = _FakePromptPage(COMPOSER, initial_text="intro ", mangle="garbled")

    with pytest.raises(UiSelectorDriftError, match="intro garbled"):
        await insert_prompt_text(page, "intended prompt", selector=COMPOSER)

    assert page.inserts == ["intended prompt"]
    assert CHANGELOG_DISMISS not in page.clicks


@pytest.mark.asyncio
async def test_missing_dom_editor_raises_drift_instead_of_bypassing_verification() -> None:
    page = _FakePromptPage(COMPOSER, missing_dom=True)

    with pytest.raises(UiSelectorDriftError, match="was not found in DOM"):
        await insert_prompt_text(page, "intended prompt", selector=COMPOSER)

    assert len(page.inserts) == 1


@pytest.mark.asyncio
async def test_failed_overlay_dismiss_reports_false_and_logs_un_dismissed(
    install_log_capture: Any,
) -> None:
    page = _FakePromptPage(COMPOSER, steal_immediately=True, overlay_click_fails=True)
    assert await dismiss_late_overlays(page) is False

    # Force a retry that still fails to dismiss the overlay, while refocus restores typing.
    await insert_prompt_text(page, "recovered text", selector=COMPOSER)
    assert page.box_text == "recovered text"
    recovered = [
        e
        for e in install_log_capture.entries
        if e.get("event") == "migrated.prompt_typing_recovered"
    ]
    assert len(recovered) == 1
    assert recovered[0]["overlay_dismissed"] is False


@pytest.mark.asyncio
async def test_character_portrait_prompt_mismatch_marks_charged_no(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = _FakePromptPage(
        migrated_character.PROMPT_BOX,
        force_box_text="corrupted portrait",
    )
    submit_clicks = 0
    monkeypatch.setattr(migrated_character, "_character_ids", AsyncMock(return_value=set()))
    monkeypatch.setattr(migrated_character, "_open_draft", AsyncMock())
    monkeypatch.setattr(migrated_character, "clear_overlays", AsyncMock())

    async def counting_rpc_replies(*_a: Any, **_kw: Any) -> dict[str, Any]:
        nonlocal submit_clicks
        submit_clicks += 1
        return {}

    monkeypatch.setattr(migrated_character, "_rpc_replies", counting_rpc_replies)

    with pytest.raises(UiSelectorDriftError) as info:
        await migrated_character._create_from_prompt(  # noqa: SLF001
            page, "proj-1", "portrait prompt"
        )

    assert info.value.charged == "no"
    assert submit_clicks == 0


@pytest.mark.asyncio
async def test_character_body_prompt_mismatch_preserves_orphan_reconcile_hint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = _FakePromptPage(
        migrated_character.PROMPT_BOX,
        force_box_text="corrupted body",
    )
    monkeypatch.setattr(
        migrated_character, "_create_from_prompt", AsyncMock(return_value=("char-123", None, None))
    )
    monkeypatch.setattr(migrated_character, "_follow_to_editor", AsyncMock())
    monkeypatch.setattr(migrated_character, "_open_editor", AsyncMock())
    monkeypatch.setattr(migrated_character, "patch_character", AsyncMock())
    monkeypatch.setattr(
        migrated_character, "_settled_refs", AsyncMock(return_value=["wf-portrait"])
    )

    with pytest.raises(UiSelectorDriftError) as info:
        await migrated_character.create_from_prompts(
            page,
            "proj-1",
            name="Aria",
            face_prompt="portrait prompt",
            body_prompt="body prompt",
        )

    assert info.value.retryable is False
    assert "Aria" in info.value.remediation_hint
    assert info.value.charged != "no"


@pytest.mark.asyncio
async def test_local_video_edit_binds_send_prompt_to_main_composer_and_multiline_require_prompt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_composer = MagicMock(
        clear_composer=AsyncMock(),
        upload=AsyncMock(return_value=("ref-1", "ref.png")),
        send_prompt=AsyncMock(),
    )
    monkeypatch.setattr(migrated_video_edit, "_require_classic_composer", AsyncMock())
    monkeypatch.setattr(
        migrated_video_edit,
        "upload_video_for_mention",
        AsyncMock(
            return_value=MagicMock(query_name="clip.mp4", media_id="m-1", workflow_id="wf-1")
        ),
    )
    monkeypatch.setattr(
        migrated_video_edit, "_apply_main_edit_settings", AsyncMock(return_value=None)
    )
    monkeypatch.setattr(migrated_video_edit, "_clear_main_composer_chips", AsyncMock())
    monkeypatch.setattr(migrated_video_edit, "_attach_by_click", AsyncMock())
    monkeypatch.setattr(migrated_video_edit, "_caret_to_end", AsyncMock())
    monkeypatch.setattr(migrated_video_edit, "_require_chips", AsyncMock())

    page = _FakePromptPage(
        migrated_video_edit.MAIN_COMPOSER_SELECTOR,
        force_box_text="line one\nline two",
    )
    req = EditVideoRequest(
        source_video=__import__("pathlib").Path("clip.mp4"), prompt="line one\nline two"
    )
    await migrated_video_edit._prepare_local_edit(  # noqa: SLF001
        fake_composer, page, req, project_id="proj-1"
    )

    fake_composer.send_prompt.assert_awaited_once_with(
        page,
        "line one\nline two",
        append=True,
        selector=migrated_video_edit.MAIN_COMPOSER_SELECTOR,
    )


@pytest.mark.asyncio
async def test_read_prompt_state_rejects_non_dict_payloads_as_unavailable() -> None:
    class _MalformedPage:
        async def evaluate(self, _expr: str, _arg: Any = None) -> Any:
            return "bare string"

    assert await _read_prompt_state(_MalformedPage(), COMPOSER) == ("unavailable", None)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_replace_mode_clears_again_when_the_dialog_took_the_clear_too() -> None:
    # The dialog opened before the caller's Ctrl+A/Backspace, so the old text survived.
    page = _FakePromptPage(COMPOSER, initial_text="template text", steal_immediately=True)

    await insert_prompt_text(page, "new prompt", selector=COMPOSER, replace=True)

    assert page.box_text == "new prompt"
    assert page.presses == ["ControlOrMeta+a", "Backspace"]
    assert CHANGELOG_DISMISS in page.clicks


@pytest.mark.asyncio
async def test_replace_mode_refuses_when_the_retry_still_leaves_other_text() -> None:
    page = _FakePromptPage(COMPOSER, initial_text="template ", force_box_text="template new")

    with pytest.raises(UiSelectorDriftError, match="template new"):
        await insert_prompt_text(page, "new", selector=COMPOSER, replace=True)


def test_normalize_prompt_drops_invisible_format_characters() -> None:
    assert normalize_prompt("line\u200b one\ufeff\n two\u2060 \u00ad") == "line one two"


@pytest.mark.asyncio
async def test_character_generate_recovers_when_the_dialog_takes_the_clear(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = _FakePromptPage(
        migrated_character.PROMPT_BOX,
        initial_text="body template",
        steal_on_box_click=True,
    )
    captured: list[str] = []

    async def fake_rpc_replies(_p: Any, _r: Any, _click: Any, **_kw: Any) -> dict[str, Any]:
        captured.append(page.box_text)
        return {}

    monkeypatch.setattr(migrated_character, "_rpc_replies", fake_rpc_replies)

    await migrated_character._generate(page, "tall courier in a red coat", ("ogiZ0b",))  # noqa: SLF001

    assert captured == ["tall courier in a red coat"]
    assert CHANGELOG_DISMISS in page.clicks


@pytest.mark.asyncio
async def test_clip_editor_replaces_text_left_by_a_lost_clear(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # This fake counts every selector, so say the clip editor is not the agent-centric layout.
    monkeypatch.setattr(
        migrated_video_edit, "is_direct_command_surface", AsyncMock(return_value=False)
    )
    page = _FakePromptPage(migrated_video_edit.CLIP_EDITOR_PROMPT, initial_text="old clip prompt")
    monkeypatch.setattr(migrated_video_edit, "_source_clip", AsyncMock(return_value={"wf": "1"}))
    monkeypatch.setattr(migrated_video_edit, "require_video_source", lambda *_a, **_k: "wf-1")
    monkeypatch.setattr(migrated_video_edit, "_confirm_editor", lambda *_a, **_k: None)
    monkeypatch.setattr(migrated_video_edit, "_anchor", AsyncMock())
    monkeypatch.setattr(migrated_video_edit, "_select_clip_editor_model", AsyncMock())
    monkeypatch.setattr(migrated_video_edit, "_caret_to_end", AsyncMock())
    # The clear was lost (a dialog took it and was closed again), so the prompt lands after
    # the old text.
    monkeypatch.setattr(migrated_video_edit, "_clear_editor_prompt", AsyncMock())

    req = EditVideoRequest(
        source_media_id="22222222-2222-2222-2222-222222222222", prompt="turn night into dawn"
    )
    await migrated_video_edit._prepare_clip_editor_edit(  # noqa: SLF001
        MigratedComposer(), page, req, project_id="11111111-1111-1111-1111-111111111111"
    )

    assert page.box_text == "turn night into dawn"
    assert page.presses == ["ControlOrMeta+a", "Backspace"]
