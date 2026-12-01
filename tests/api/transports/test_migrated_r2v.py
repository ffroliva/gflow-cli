"""R2V on the migrated host: routing, upload, mention attach, and the submit rpc.

Deliberately NOT built on `test_migrated_composer.py`'s fake DOM. That fake models the
settings pane and the model menu; the reference path needs a mention picker, an upload
chooser and chips, and bolting those onto it would make one fake serve two very different
surfaces. These are small purpose-built doubles instead, each modelling exactly one
measured behaviour from
`docs/superpowers/spikes/2026-09-05-migrated-r2v-attach-surface.md`.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from gflow_cli.api.transports.migrated_composer import FRAME_SEARCH_ATTEMPTS
from gflow_cli.api.video import Aspect, GenerateVideoRequest, Mode
from gflow_cli.errors import ReferenceNotFoundError

pytestmark = pytest.mark.anyio


def _r2v(**kw: Any) -> GenerateVideoRequest:
    base: dict[str, Any] = {
        "prompt": "a woman holding the product",
        "mode": Mode.R2V,
        "aspect": Aspect.PORTRAIT,
    }
    base.update(kw)
    return GenerateVideoRequest(**base)


# --- routing ----------------------------------------------------------------


def test_migrated_can_serve_takes_r2v_from_local_files_only() -> None:
    from gflow_cli.api.transports.migrated_composer import _unported_form, migrated_can_serve

    assert migrated_can_serve(_r2v(reference_images=(Path("a.png"),)), "p1")
    # By NAME is refused for the same reason i2v refuses a UUID frame: the picker lists
    # assets by display name with no media id, so a reference gflow did not upload has
    # nothing to anchor on — and nothing to assert on the submit body.
    assert _unported_form(_r2v(ref_names=("product1.png",))) is not None
    assert not migrated_can_serve(_r2v(ref_names=("product1.png",)), "p1")
    # Character entities are a different attach surface (a chip with an entity_id, in a
    # different wire slot) and stay on labs.
    assert not migrated_can_serve(_r2v(reference_entities=("abc",)), "p1")
    # Creating a fresh project is not ported to that composer, so the gate keeps
    # requiring an existing one here.
    assert not migrated_can_serve(_r2v(reference_images=(Path("a.png"),)), None)


def test_a_submit_that_lost_the_references_is_a_wire_problem() -> None:
    """The expensive failure: the picker closes having inserted nothing, the app submits
    anyway, and Flow bills a clip with none of the user's references on it."""
    from gflow_cli.api.transports.migrated_composer import _r2v_body_problem

    good = '["veo_3_1_r2v_lite_low_priority", "aaaaaaaa-1111-2222-3333-444444444444"]'
    assert _r2v_body_problem(good, "MZZa6b", ("aaaaaaaa-1111-2222-3333-444444444444",)) is None

    t2v_key = '["veo_3_1_lite_low_priority", "aaaaaaaa-1111-2222-3333-444444444444"]'
    problem = _r2v_body_problem(t2v_key, "MZZa6b", ("aaaaaaaa-1111-2222-3333-444444444444",))
    assert problem is not None and "no reference was bound" in problem

    other_id = '["veo_3_1_r2v_lite_low_priority", "bbbbbbbb-1111-2222-3333-444444444444"]'
    problem = _r2v_body_problem(other_id, "MZZa6b", ("aaaaaaaa-1111-2222-3333-444444444444",))
    assert problem is not None and "missing 1 of 1" in problem

    assert "could not be read" in (_r2v_body_problem("", "MZZa6b", ("x",)) or "")

    # The migrated host's t2v key carries no mode infix at all, and it is the key the
    # r2v diagnostic most needs to name: it is what the body says when the picker
    # inserted nothing. A mode-only MODEL_KEY reported "no model key" here.
    bare = '["veo_3_1_lite_lower_priority", "aaaaaaaa-1111-2222-3333-444444444444"]'
    problem = _r2v_body_problem(bare, "MZZa6b", ("aaaaaaaa-1111-2222-3333-444444444444",))
    assert problem is not None and "veo_3_1_lite_lower_priority" in problem


def test_a_t2v_key_carrying_a_duration_names_the_duration_as_the_cause() -> None:
    """The measured cause of a degraded r2v submit, not a guess: below 8s this host
    flattens the mentions and goes out as t2v. "No reference was bound" on its own sent
    the first reporter reading the attach code, which was working correctly."""
    from gflow_cli.api.transports.migrated_composer import _r2v_body_problem

    ref = "aaaaaaaa-1111-2222-3333-444444444444"
    degraded = f'["veo_3_1_t2v_lite_4s_low_priority", "{ref}"]'
    problem = _r2v_body_problem(degraded, "MZZa6b", (ref,))
    assert problem is not None
    assert "veo_3_1_t2v_lite_4s_low_priority" in problem
    assert "only at 8s" in problem and "--duration" in problem

    # A t2v key with no duration segment is a different fault and must not blame duration.
    plain = f'["veo_3_1_lite_lower_priority", "{ref}"]'
    other = _r2v_body_problem(plain, "MZZa6b", (ref,))
    assert other is not None and "only at 8s" not in other


def test_the_submit_body_is_form_decoded_before_it_is_quoted_back() -> None:
    """`batchexecute` sends `f.req=<percent-encoded JSON>`. Raw, the key reads as
    `%5C%22veo_...%5C%22` and a real run quoted it back to the user as
    `22veo_3_1_t2v_lite_4s_low_priority`."""
    from gflow_cli.api.transports.migrated_composer import request_body

    class _Req:
        post_data = (
            "f.req=%5B%5B%5B%22MZZa6b%22%2C%22%5B%5C%22veo_3_1_r2v_lite%5C%22%5D%22%5D%5D%5D"
        )

    body = request_body(_Req())
    # The nested JSON keeps its own backslash escapes; what must be gone is the percent
    # encoding, whose `%5C%22` is what MODEL_KEY was matching as a leading "22".
    assert "%5C%22" not in body and "%22" not in body
    assert "veo_3_1_r2v_lite" in body and body.startswith('f.req=[[["MZZa6b"')

    class _Boom:
        @property
        def post_data(self) -> str:
            raise RuntimeError("undecodable bytes")

    assert request_body(_Boom()) == ""  # a listener must never raise


def test_submit_rpcs_cover_the_ingredients_submit() -> None:
    """An Ingredients run submits on MZZa6b, not YhhmEf. Watching only the latter is why
    every early capture reported "no submit" while the request was plainly being made."""
    from gflow_cli.api.transports.migrated_composer import SUBMIT_RPCS

    assert "YhhmEf" in SUBMIT_RPCS  # t2v
    assert "MZZa6b" in SUBMIT_RPCS  # r2v / ingredients


# --- a tiny composer double -------------------------------------------------


class FakeLoc:
    def __init__(self, page: FakeComposerPage, kind: str, items: list[Any]) -> None:
        self.page, self.kind, self.items = page, kind, items

    @property
    def first(self) -> FakeLoc:
        return FakeLoc(self.page, self.kind, self.items[:1])

    def filter(self, *, has: Any = None, has_text: Any = None) -> FakeLoc:
        if has_text == "Upload media":
            return FakeLoc(self.page, "upload", ["upload"] if self.page.upload_button else [])
        return self

    async def count(self) -> int:
        return len(self.items)

    async def all_text_contents(self) -> list[str]:
        return [str(i) for i in self.items]

    async def press(self, key: str, **_: Any) -> None:
        assert self.kind == "picker-input"
        await self.page.keyboard.press(key)

    async def click(self, **_: Any) -> None:
        if self.kind == "upload":
            self.page.upload_clicked += 1
        if self.kind == "composer":
            self.page.composer_clicks += 1


class FakeKeyboard:
    def __init__(self, page: FakeComposerPage) -> None:
        self.page = page

    async def type(self, text: str, **_: Any) -> None:
        self.page.typed.append(text)
        if text not in ("@", " "):
            self.page.query = text
            self.page.query_age_ms = 0
            self.page.active = 0

    async def press(self, key: str) -> None:
        self.page.typed.append(f"<{key}>")
        if key == "Enter":
            self.page.on_enter()
        if key == "ArrowDown":
            self.page.active += 1

    async def insert_text(self, text: str) -> None:
        self.page.typed.append(text)


class FakeComposerPage:
    """Only what the reference path touches: a composer, an asset list, chips."""

    def __init__(
        self,
        *,
        assets: list[str] | None = None,
        chips_per_enter: int = 1,
        upload_button: bool = True,
        miss_first: int = 0,
        search_delay_ms: int = 0,
    ) -> None:
        self.search_delay_ms = search_delay_ms
        self.query_age_ms = 0
        self.keyboard = FakeKeyboard(self)
        self.typed: list[str] = []
        self.chips: list[dict[str, str]] = []
        self.assets = assets
        self.query = ""
        #: The highlighted picker row; the search box starts it on the first row.
        self.active = 0
        self.chips_per_enter = chips_per_enter
        self.upload_button = upload_button
        #: How many leading ENTERs insert nothing — the search index not yet holding a
        #: fresh upload, which `_pick_frame_by_name` already retries through.
        self.miss_first = miss_first
        self.enters = 0
        self.upload_clicked = 0
        self.composer_clicks = 0

    def on_enter(self) -> None:
        self.enters += 1
        if self.enters <= self.miss_first:
            return
        for _ in range(self.chips_per_enter):
            text = self.active_title() or self.query
            self.chips.append({"text": text, "entity_id": "", "reference_type": "media"})

    def locator(self, css: str) -> FakeLoc:
        if css == "[contenteditable='true']":
            return FakeLoc(self, "composer", ["composer"])
        if css == "input:focus":
            return FakeLoc(self, "picker-input", ["search"])
        if css in (
            "button.asset-item[role='option']",
            "button.asset-item[role='option']:visible .asset-title",
        ):
            return FakeLoc(self, "asset", self.titles())
        if css == "button":
            return FakeLoc(self, "button", ["button"])
        if css == ".cdk-overlay-backdrop":
            return FakeLoc(self, "backdrop", [])
        raise AssertionError(f"unmodelled selector: {css!r}")

    async def wait_for_timeout(self, ms: float) -> None:
        self.query_age_ms += ms

    def titles(self) -> list[str]:
        if self.query_age_ms < self.search_delay_ms:
            return []
        return self.assets if self.assets is not None else [self.query]

    def active_title(self) -> str | None:
        titles = self.titles()
        return titles[self.active] if self.active < len(titles) else None

    async def wait_for_function(self, _script: str, *, arg: dict[str, str], timeout: int) -> None:
        self.query_age_ms += min(timeout, max(0, self.search_delay_ms - self.query_age_ms))
        if self.active_title() != arg["name"]:
            raise PlaywrightTimeoutError("the requested upload is not active")

    async def evaluate(self, script: str, arg: Any = None) -> Any:
        from gflow_cli.api.transports._mc_mention import _UPLOAD_OPTION_STEPS_JS

        if isinstance(arg, dict) and "name" in arg:
            titles = self.titles()
            if script == _UPLOAD_OPTION_STEPS_JS:
                return titles.index(arg["name"]) - self.active if arg["name"] in titles else 0
            return self.active_title() == arg["name"]
        return self.chips


# --- attach -----------------------------------------------------------------


async def test_each_reference_must_land_as_its_own_chip() -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakeComposerPage()
    composer = MigratedComposer()
    await composer._mention_by_name(page, "me.jpg", expect_chips=1)  # noqa: SLF001
    await composer._mention_by_name(page, "product1.png", expect_chips=2)  # noqa: SLF001
    # ENTER is what commits a mention — a typed query alone inserts nothing.
    assert page.typed.count("<Enter>") == 2
    assert len(page.chips) == 2


async def test_a_picker_that_misses_the_first_query_is_retried() -> None:
    """Same measured failure `_pick_frame_by_name` retries through: the asset search is
    server-side and does not always index a fresh upload by the first query. One query
    behind a fixed wait would fail a reference that is merely late."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakeComposerPage(miss_first=1)
    await MigratedComposer()._mention_by_name(page, "me.jpg", expect_chips=1)  # noqa: SLF001
    assert page.enters == 2 and len(page.chips) == 1
    # The failed query is cancelled with Escape before re-querying, or the composer keeps
    # a literal "@me.jpg" alongside the chip that eventually lands.
    assert page.typed.count("<Escape>") == 1
    assert "<Backspace>" not in page.typed


async def test_a_late_upload_option_can_land_on_the_first_query() -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakeComposerPage(assets=["og-image-test.png"], search_delay_ms=3500)
    await MigratedComposer()._mention_by_name(page, "og-image-test.png", expect_chips=1)  # noqa: SLF001

    assert len(page.chips) == 1
    assert page.typed.count("@") == 1


async def test_the_exact_upload_below_another_row_is_reached_with_arrowdown() -> None:
    """An earlier upload sharing the stem is listed first and highlighted; the requested
    row is moved to with the keyboard (a click commits nothing), then committed."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakeComposerPage(assets=["sheet copy.png", "sheet.png"])
    await MigratedComposer()._mention_by_name(page, "sheet.png", expect_chips=1)  # noqa: SLF001

    assert [chip["text"] for chip in page.chips] == ["sheet.png"]
    assert page.typed.count("<ArrowDown>") == 1
    assert page.enters == 1


async def test_a_patchright_timeout_in_the_picker_wait_is_a_miss_not_a_crash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Patchright raises its own TimeoutError class; it must take the same retry path."""
    from gflow_cli.api import _engine
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    class PatchrightTimeoutError(Exception):
        pass

    monkeypatch.setattr(
        _engine, "retryable_engine_errors", lambda: (PlaywrightTimeoutError, PatchrightTimeoutError)
    )

    class PatchrightPage(FakeComposerPage):
        async def wait_for_function(
            self, script: str, *, arg: dict[str, str], timeout: int
        ) -> None:
            try:
                await super().wait_for_function(script, arg=arg, timeout=timeout)
            except PlaywrightTimeoutError as exc:
                raise PatchrightTimeoutError(str(exc)) from None

    page = PatchrightPage(assets=["another-image.png"])
    with pytest.raises(ReferenceNotFoundError):
        await MigratedComposer()._mention_by_name(page, "og-image-test.png", expect_chips=1)  # noqa: SLF001
    assert page.typed.count("@") == FRAME_SEARCH_ATTEMPTS


@pytest.mark.parametrize("delay", [0, 3500])
async def test_an_unrelated_option_is_not_committed(delay: int) -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakeComposerPage(assets=["another-image.png"], search_delay_ms=delay)
    with pytest.raises(ReferenceNotFoundError):
        await MigratedComposer()._mention_by_name(page, "og-image-test.png", expect_chips=1)  # noqa: SLF001
    assert "<Enter>" not in page.typed


async def test_option_replaced_after_the_wait_is_not_committed() -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    class ChangingPage(FakeComposerPage):
        async def wait_for_function(
            self, script: str, *, arg: dict[str, str], timeout: int
        ) -> None:
            self.assets = [arg["name"]]
            await super().wait_for_function(script, arg=arg, timeout=timeout)
            self.assets = ["replacement.png"]

    page = ChangingPage()
    with pytest.raises(ReferenceNotFoundError):
        await MigratedComposer()._mention_by_name(page, "requested.png", expect_chips=1)  # noqa: SLF001
    assert "<Enter>" not in page.typed


class RenderedPickerPage(FakeComposerPage):
    """The fake's picker state rendered into a real page, so the picker JS itself runs.

    Flow renders an upload's title trimmed while the search box keeps the typed name.
    """

    def __init__(self, real: Any, **kw: Any) -> None:
        super().__init__(**kw)
        self.real = real

    async def _render(self) -> None:
        rows = "".join(
            f'<button role="option" class="asset-item{" asset-item-active" * (i == self.active)}">'
            f'<span class="asset-title">{t}</span></button>'
            for i, t in enumerate(self.titles())
        )
        await self.real.set_content(f'<input value="{self.query}">{rows}')
        await self.real.locator("input").focus()

    async def wait_for_function(self, script: str, *, arg: dict[str, str], timeout: int) -> None:
        await self._render()
        if not await self.real.evaluate(script, arg):
            raise PlaywrightTimeoutError("the requested upload is not active")

    async def evaluate(self, script: str, arg: Any = None) -> Any:
        if isinstance(arg, dict) and "name" in arg:
            await self._render()
            return await self.real.evaluate(script, arg)
        return self.chips


async def test_uploaded_filename_with_leading_spaces_matches_the_rendered_chip() -> None:
    """The typed name keeps its spaces; the rendered row and chip are trimmed. Without the
    picker JS's trim the row never qualifies and Enter is never pressed."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    playwright_api = pytest.importorskip("playwright.async_api")
    # Own browser: this module runs under anyio, and the shared `page` fixture is bound to
    # pytest-asyncio's module loop, which Playwright refuses to cross on Linux.
    async with playwright_api.async_playwright() as pw:
        try:
            browser = await pw.chromium.launch()
        except Exception as exc:  # pragma: no cover - environment-dependent
            pytest.skip(f"chromium unavailable: {type(exc).__name__}: {exc}")
        try:
            fake = RenderedPickerPage(await browser.new_page(), assets=["sheet.png"])
            await MigratedComposer()._mention_by_name(fake, "  sheet.png", expect_chips=1)  # noqa: SLF001
        finally:
            await browser.close()
    assert [chip["text"] for chip in fake.chips] == ["sheet.png"]
    assert fake.enters == 1


async def test_enter_waits_for_the_highlight_to_settle_even_with_no_arrowdown() -> None:
    """An Enter sent before the highlighted row's detail settles commits nothing, whether
    ArrowDown moved the highlight or the search put it on the exact row from the start."""
    from gflow_cli.api.transports._mc_common import ARROW_SETTLE_MS
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    class WaitLog(FakeComposerPage):
        async def wait_for_timeout(self, ms: float) -> None:
            self.typed.append(f"wait:{ms}")
            await super().wait_for_timeout(ms)

    page = WaitLog(assets=["sheet.png"])
    await MigratedComposer()._mention_by_name(page, "sheet.png", expect_chips=1)  # noqa: SLF001
    before_enter = page.typed[: page.typed.index("<Enter>")]
    assert "<ArrowDown>" not in before_enter
    assert before_enter[-1] == f"wait:{ARROW_SETTLE_MS}"


async def test_an_enter_press_that_raises_is_not_reported_as_never_pressed() -> None:
    """The row WAS highlighted; a press that raises may still have delivered the key."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    class RaisingEnter(FakeComposerPage):
        def locator(self, css: str) -> FakeLoc:
            loc = super().locator(css)
            if css == "input:focus":

                async def press(key: str, **_: Any) -> None:
                    if key == "Enter":
                        raise PlaywrightTimeoutError("the picker lost focus mid-press")
                    await self.keyboard.press(key)

                loc.press = press  # type: ignore[method-assign]
            return loc

    page = RaisingEnter()
    with pytest.raises(ReferenceNotFoundError) as exc_info:
        await MigratedComposer()._mention_by_name(page, "me.jpg", expect_chips=1)  # noqa: SLF001
    assert "never the highlighted row" not in str(exc_info.value)
    assert "unknown whether" in str(exc_info.value)


def test_the_e2e_submit_guard_sees_a_submit_batched_behind_another_rpc() -> None:
    """The $0 r2v e2e aborts every submit; one riding second in a batch must not bill."""
    from tests.e2e.test_migrated_host_e2e import _submit_rpcid

    base = "https://flow.google.com/_/AisandboxUi/data/batchexecute"
    assert _submit_rpcid(f"{base}?rpcids=uwAyfb%2CMZZa6b&rt=c", "") == "MZZa6b"
    assert _submit_rpcid(f"{base}?rpcids=uwAyfb,MZZa6b", "") == "MZZa6b"
    body = 'f.req=[[["uwAyfb","[]",null,"1"],["MZZa6b","[]",null,"2"]]]'
    assert _submit_rpcid(f"{base}?rpcids=uwAyfb", body) == "MZZa6b"
    assert _submit_rpcid(f"{base}?rpcids=uwAyfb", 'f.req=[[["uwAyfb","[]"]]]') is None


async def test_unexpected_committed_chip_stops_before_a_second_attempt() -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    class WrongChipPage(FakeComposerPage):
        def on_enter(self) -> None:
            super().on_enter()
            self.chips[-1]["text"] = "replacement.png"

    page = WrongChipPage()
    with pytest.raises(
        ReferenceNotFoundError, match="migrated host: the picker committed a different reference"
    ):
        await MigratedComposer()._mention_by_name(page, "requested.png", expect_chips=1)  # noqa: SLF001
    assert page.enters == 1


async def test_enter_is_never_pressed_when_the_picker_offers_nothing() -> None:
    """With no picker open, Enter submits the composer: it would start a billed generation
    with the references missing. An empty result is retried and then refused."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakeComposerPage(assets=[])
    with pytest.raises(ReferenceNotFoundError) as exc_info:
        await MigratedComposer()._mention_by_name(page, "me.jpg", expect_chips=1)  # noqa: SLF001
    assert "<Enter>" not in page.typed
    # Enter was never pressed, so the message must not blame the commit gesture.
    assert "commit gesture" not in str(exc_info.value)
    assert "never the highlighted row" in str(exc_info.value)


async def test_an_enter_that_inserts_nothing_blames_the_commit_gesture() -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakeComposerPage(miss_first=99)
    with pytest.raises(ReferenceNotFoundError, match="commit gesture"):
        await MigratedComposer()._mention_by_name(page, "me.jpg", expect_chips=1)  # noqa: SLF001
    assert page.enters == FRAME_SEARCH_ATTEMPTS


async def test_a_retry_that_would_eat_an_attached_chip_refuses_instead() -> None:
    """If cancelling the failed query takes a reference someone already attached, the
    prompt is no longer the one that was built — abandon rather than submit a silently
    different generation."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakeComposerPage(miss_first=99)
    page.chips = [{"text": "first", "entity_id": "", "reference_type": "media"}]

    async def eat_a_chip(_script: str, _arg: Any = None) -> Any:
        if page.typed.count("<Escape>"):
            page.chips = []
        return page.chips

    page.evaluate = eat_a_chip  # type: ignore[method-assign]
    with pytest.raises(ReferenceNotFoundError, match="already-attached reference"):
        await MigratedComposer()._mention_by_name(page, "second.png", expect_chips=2)  # noqa: SLF001


async def test_the_last_attempt_also_cancels_its_query_and_checks_the_chips() -> None:
    """The final miss must clean up too: the caller may keep the page, and a chip lost to
    that last Escape has to be reported as lost, not as a plain miss."""
    from gflow_cli.api.transports.migrated_composer import (
        FRAME_SEARCH_ATTEMPTS,
        MigratedComposer,
    )

    page = FakeComposerPage(miss_first=99)
    page.chips = [{"text": "first", "entity_id": "", "reference_type": "media"}]

    async def lose_the_chip_on_the_last_escape(_script: str, _arg: Any = None) -> Any:
        if page.typed.count("<Escape>") == FRAME_SEARCH_ATTEMPTS:
            page.chips = []
        return page.chips

    page.evaluate = lose_the_chip_on_the_last_escape  # type: ignore[method-assign]
    with pytest.raises(ReferenceNotFoundError, match="already-attached reference"):
        await MigratedComposer()._mention_by_name(page, "second.png", expect_chips=2)  # noqa: SLF001
    assert page.typed.count("<Escape>") == FRAME_SEARCH_ATTEMPTS


async def test_a_reference_that_does_not_attach_is_refused_before_submit() -> None:
    """The picker silently inserting nothing is the failure mode that would otherwise
    generate — and bill — a clip with none of the user's references on it."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakeComposerPage(assets=["somethingelseImage"], chips_per_enter=0)
    with pytest.raises(ReferenceNotFoundError) as exc_info:
        await MigratedComposer()._mention_by_name(page, "me.jpg", expect_chips=1)  # noqa: SLF001
    message = str(exc_info.value)
    assert "me.jpg" in message
    assert "somethingelse" in message  # says what the picker DID offer
    assert page.typed.count("@") == FRAME_SEARCH_ATTEMPTS
    assert page.enters == 0  # An unrelated row may never be committed.


async def test_the_prompt_is_appended_so_the_mentions_survive() -> None:
    """Clicking the composer would move the caret away from the last mention; an r2v run
    must add its text after the chips, not on top of them."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakeComposerPage()
    await MigratedComposer().send_prompt(page, "a woman holding it", append=True)
    assert page.composer_clicks == 0
    assert "a woman holding it" in page.typed


# --- character entities (#723) ----------------------------------------------


class FakePickerKeyboard(FakeKeyboard):
    async def type(self, text: str, **_: Any) -> None:
        self.page.typed.append(text)
        self.page.on_type(text)

    async def press(self, key: str) -> None:
        self.page.typed.append(f"<{key}>")
        self.page.on_press(key)


class FakeEntityPage(FakeComposerPage):
    """The `@` picker as measured: characters and media in ONE list, unranked.

    Modelled on the 2026-09-07 capture (`@` + name + Enter inserts
    ``<span class="mention-chip" data-reference-type="entity" data-entity-id="...">``)
    and the 2026-10-13 one (``scripts/dev/spike_picker_entity_marker.py``): options are
    structurally identical whatever their kind, each has an ``.asset-title`` holding the
    asset's own name, the first is highlighted, ArrowDown moves the highlight and Enter
    commits the highlighted one. ``options`` is ``(title, entity_id)``; an empty id is
    media. ``committed`` records every option ever committed — a chip deleted later
    still rides the submit, so a test must see every commit, not only the final chips.
    """

    def __init__(
        self,
        *,
        entities: dict[str, str] | None = None,
        options: list[tuple[str, str]] | None = None,
        late_options: list[tuple[str, str]] | None = None,
        **kw: Any,
    ) -> None:
        super().__init__(**kw)
        # The lazy list growing AFTER gflow read the titles, before it pressed Enter.
        self.late_options = late_options
        self.keyboard = FakePickerKeyboard(self)
        self.options = options if options is not None else list((entities or {}).items())
        self.query: str | None = None
        self.highlight = 0
        self.committed: list[str] = []

    def _visible(self) -> list[tuple[str, str]]:
        q = (self.query or "").casefold()
        return [o for o in self.options if q in o[0].casefold()]

    def on_type(self, text: str) -> None:
        if text == "@":
            self.query, self.highlight = "", 0
        elif self.query is not None and text != " ":
            self.query += text

    def on_press(self, key: str) -> None:
        if key == "ArrowDown":
            self.highlight += 1
        elif key == "Escape":
            self.query = None
        elif key == "Enter" and self.query is not None:
            self.enters += 1
            visible = self._visible()
            if self.enters > self.miss_first and self.highlight < len(visible):
                title, entity_id = visible[self.highlight]
                kind = "entity" if entity_id else "media"
                self.chips.append({"text": title, "entity_id": entity_id, "reference_type": kind})
                self.committed.append(title)
            self.query = None

    def locator(self, css: str) -> FakeLoc:
        if css == "button.asset-item[role='option']":
            return FakeLoc(self, "asset", [t for t, _ in self._visible()])
        return super().locator(css)

    async def evaluate(self, script: str, _arg: Any = None) -> Any:
        if "asset-title" in script:  # _OPTION_TITLES_JS: each option's own name
            titles = [t for t, _ in self._visible()]
            if self.late_options is not None:
                self.options, self.late_options = self.late_options, None
            return titles
        return self.chips


async def test_character_mentions_land_as_entity_chips() -> None:
    """The whole point: the chip must carry the ENTITY id, not merely exist."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakeEntityPage(entities={"Kael": "ent-kael", "Naia": "ent-naia"})
    await MigratedComposer().attach_character_entities(
        page, entity_ids=("ent-kael", "ent-naia"), names=("Kael", "Naia")
    )
    assert [c["entity_id"] for c in page.chips] == ["ent-kael", "ent-naia"]
    assert {c["reference_type"] for c in page.chips} == {"entity"}


@pytest.mark.parametrize("history_prompts", ["store", "redacted"])
async def test_character_attachment_logs_respect_prompt_history(
    monkeypatch: pytest.MonkeyPatch, history_prompts: str
) -> None:
    from structlog.testing import capture_logs

    from gflow_cli.api.transports.migrated_composer import MigratedComposer
    from gflow_cli.config import get_settings

    monkeypatch.setattr(get_settings(), "history_prompts", history_prompts)
    page = FakeEntityPage(entities={"Kael": "ent-kael"})
    with capture_logs() as logs:
        committed = await MigratedComposer().attach_character_entities(
            page, entity_ids=("ent-kael",), names=("Kael",)
        )
    assert committed == ("ent-kael",)
    assert page.committed == ["Kael"]
    (event,) = [entry for entry in logs if entry["event"] == "migrated.character_entities_attached"]
    assert event["entity_ids"] == ["ent-kael"]
    if history_prompts == "redacted":
        assert "names" not in event
    else:
        assert event["names"] == ["Kael"]


async def test_the_option_titled_exactly_the_name_is_committed_directly() -> None:
    """Measured 2026-10-13: images captioned "Sussy …" ranked ABOVE the character "Sussy".
    The option whose own title IS the name is reached in one ArrowDown run and committed
    once — no media option is ever committed, because a deleted chip still rides the
    submit."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakeEntityPage(
        options=[
            ("Sussy cooking looking at recipe", ""),
            ("Sussy reading potions book", ""),
            ("Sussy", "ent-sussy"),
            ("sussy_pasillo_v3_b.jpg", ""),
        ]
    )
    committed = await MigratedComposer().attach_character_entities(
        page, entity_ids=(), names=("Sussy",)
    )
    assert committed == ("ent-sussy",)
    assert page.committed == ["Sussy"]
    assert page.typed.count("<ArrowDown>") == 2
    assert page.typed.count("<Enter>") == 1
    after_mention = page.typed[page.typed.index("@") :]
    assert "<Backspace>" not in after_mention  # nothing is committed and then deleted


async def test_media_chips_already_on_the_prompt_are_kept() -> None:
    """i2i: the uploaded reference's chip is legitimate and stays."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakeEntityPage(options=[("Sussy cooking", ""), ("Sussy", "ent-sussy")])
    page.chips = [{"text": "style.jpg", "entity_id": "", "reference_type": "media"}]
    await MigratedComposer().attach_character_entities(
        page, entity_ids=(), names=("Sussy",), clear=False
    )
    assert [c["reference_type"] for c in page.chips] == ["media", "entity"]


async def test_no_option_titled_the_name_is_refused_without_committing() -> None:
    """Media that merely CONTAIN the name are never tried: refuse before submit and say
    what the picker offered."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakeEntityPage(options=[("kael_ref.jpg", ""), ("Kael on a hill", "")])
    with pytest.raises(ReferenceNotFoundError, match="no option is titled exactly") as exc:
        await MigratedComposer().attach_character_entities(
            page, entity_ids=("ent-kael",), names=("Kael",)
        )
    # Titles are asset names, often prompt-like captions: counted, never echoed.
    assert "kael_ref.jpg" not in str(exc.value)
    assert "2 option(s)" in str(exc.value)
    assert page.committed == []


async def test_a_different_character_landing_under_the_highlight_is_refused() -> None:
    """The list can grow between reading titles and pressing Enter; a by-name character
    has no id to check, so the chip's own name is what catches the wrong person."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakeEntityPage(
        options=[("Sussy cooking", ""), ("Sussy", "ent-sussy")],
        late_options=[("Sussy cooking", ""), ("Sussy Two", "ent-two"), ("Sussy", "ent-sussy")],
    )
    with pytest.raises(ReferenceNotFoundError, match="different names"):
        await MigratedComposer().attach_character_entities(page, entity_ids=(), names=("Sussy",))
    assert page.committed == ["Sussy Two"]


async def test_several_options_titled_the_name_are_refused_without_committing() -> None:
    """A media asset literally titled the name cannot be told apart from the character
    before one is committed, and a trial commit would leak — so refuse instead."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakeEntityPage(options=[("Sussy", ""), ("Sussy", "ent-sussy")])
    with pytest.raises(ReferenceNotFoundError, match="2 options are titled exactly"):
        await MigratedComposer().attach_character_entities(page, entity_ids=(), names=("Sussy",))
    assert page.committed == []


async def test_a_single_exact_title_that_commits_media_is_refused() -> None:
    """The kind check stays as the backstop: a lone media asset titled exactly the name
    commits a media chip, and the run is refused before submit."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakeEntityPage(options=[("Sussy", "")])
    with pytest.raises(ReferenceNotFoundError, match="media"):
        await MigratedComposer().attach_character_entities(page, entity_ids=(), names=("Sussy",))


async def test_the_wrong_entity_is_refused_even_though_a_chip_landed() -> None:
    """A chip of the right KIND is not proof it is the right PERSON."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakeEntityPage(entities={"Kael": "ent-someone-else"})
    with pytest.raises(ReferenceNotFoundError, match="ent-kael"):
        await MigratedComposer().attach_character_entities(
            page, entity_ids=("ent-kael",), names=("Kael",)
        )


async def test_a_character_named_without_an_id_attaches_as_an_entity() -> None:
    """#723: with no catalog to look the character up in, only its name is known; the
    chip's KIND is what is verified."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakeEntityPage(entities={"Sussy": "ent-sussy"})
    committed = await MigratedComposer().attach_character_entities(
        page, entity_ids=(), names=("Sussy",)
    )
    assert committed == ("ent-sussy",)


def test_named_character_references_are_served_on_r2v() -> None:
    """#723: the gate rested on a null entity-submit reply measured on 2026-09-07. On
    2026-10-26 an entity-bound r2v run completed end to end through the stock observer,
    so a named character is served. An id with no name has nothing to type into the `@`
    picker and is refused before submit, as on the image path.
    """
    from gflow_cli.api.transports.migrated_composer import _unported_form

    assert (
        _unported_form(_r2v(reference_entities=("ent-kael",), reference_entity_names=("Kael",)))
        is None
    )
    assert (
        _unported_form(_r2v(reference_entities=("ent-kael",)))
        == "a character given by entity id without a name"
    )


async def test_the_chip_count_refusal_states_the_numbers_it_compared(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#745 item 9: the guard counts images AND characters, so its message must too —
    reporting only the image count printed "1 requested but 1 on the prompt"."""
    from unittest.mock import AsyncMock, MagicMock

    from gflow_cli.api.transports import migrated_composer as mc

    composer = MagicMock()
    composer.ensure_editor = AsyncMock(return_value="classic")
    composer.ensure_editor_for = composer.ensure_editor
    composer.apply_video_settings = AsyncMock()
    composer.attach_references = AsyncMock(return_value=("m1",))
    composer.attach_character_entities = AsyncMock(return_value=("ent-kael",))
    composer.send_prompt = AsyncMock()
    composer.read_chips = AsyncMock(return_value=[{"reference_type": "media"}])
    monkeypatch.setattr(mc, "MigratedComposer", lambda **_: composer)
    # No `_unported_form` stub: a named character on r2v reaches the guard (#723).

    request = _r2v(
        reference_images=(Path("a.png"),),
        reference_entities=("ent-kael",),
        reference_entity_names=("Kael",),
    )
    with pytest.raises(ReferenceNotFoundError) as exc_info:
        await mc.run_video(
            MagicMock(url="about:blank"),
            request,
            project_id="p1",
            save=MagicMock(),
            poll_timeout_s=1.0,
            download=False,
            on_started=None,
        )
    detail = str(exc_info.value.detail)
    assert "1 image reference(s) + 1 character(s) = 2 chip(s) requested" in detail
    assert "1 on the prompt" in detail


@pytest.mark.parametrize(
    ("images", "uploaded", "expected"),
    [((Path("a.png"),), ("m1",), ("m1", "ent-kael")), ((), (), ("ent-kael",))],
    ids=["with-image", "character-only"],
)
async def test_the_submit_body_must_carry_the_committed_characters(
    monkeypatch: pytest.MonkeyPatch,
    images: tuple[Path, ...],
    uploaded: tuple[str, ...],
    expected: tuple[str, ...],
) -> None:
    """#723: the body guard checked only uploaded image ids, so a character-only r2v had
    no body guard at all. The entity id rides the MZZa6b body (route-abort, 2026-10-27:
    ``[null,null,["<entity id>","Kael"]]`` beside the uploaded ref), so it is required too.
    """
    from unittest.mock import AsyncMock, MagicMock

    from gflow_cli.api.transports import migrated_composer as mc
    from gflow_cli.api.transports.batchexecute import GenerationRecord

    composer = MagicMock()
    composer.ensure_editor = AsyncMock(return_value="classic")
    composer.ensure_editor_for = composer.ensure_editor
    composer.apply_video_settings = AsyncMock()
    composer.attach_references = AsyncMock(return_value=uploaded)
    composer.attach_character_entities = AsyncMock(return_value=("ent-kael",))
    composer.send_prompt = AsyncMock()
    composer.read_chips = AsyncMock(
        return_value=[{"reference_type": "media"}] * len(images) + [{"reference_type": "entity"}]
    )
    composer.submit_and_observe = AsyncMock(
        return_value=GenerationRecord(
            workflow_id="wf", project_id="p1", media_id="v1", status=3, video_url="https://x"
        )
    )
    monkeypatch.setattr(mc, "MigratedComposer", lambda **_: composer)

    request = _r2v(
        reference_images=images,
        reference_entities=("ent-kael",),
        reference_entity_names=("Kael",),
    )
    await mc.run_video(
        MagicMock(url="about:blank"),
        request,
        project_id="p1",
        save=MagicMock(),
        poll_timeout_s=1.0,
        download=False,
        on_started=None,
    )
    kwargs = composer.submit_and_observe.await_args.kwargs
    assert kwargs["expect_reference_ids"] == expected
    # #1112: only this run's uploads identify the clip after a lost reply; the entity id
    # repeats in every clip that cast the character, so it must never be an adopt key.
    assert kwargs["adopt_ids"] == uploaded
    # #1141: an r2v run has its uploads, so the prompt never becomes a key.
    assert kwargs["adopt_prompt"] is None


@pytest.mark.parametrize(("count", "expected"), [(1, "a kite"), (2, None)])
async def test_only_a_single_clip_text_run_finds_its_clip_by_prompt_1141(
    monkeypatch: pytest.MonkeyPatch, count: int, expected: str | None
) -> None:
    """Two clips of one run share a prompt, so a prompt match could never name one of them."""
    from unittest.mock import AsyncMock, MagicMock

    from gflow_cli.api.transports import migrated_composer as mc
    from gflow_cli.api.transports.batchexecute import GenerationRecord
    from gflow_cli.api.video import GenerateVideoRequest, Mode

    composer = MagicMock()
    composer.ensure_editor = AsyncMock(return_value="classic")
    composer.ensure_editor_for = composer.ensure_editor
    composer.apply_video_settings = AsyncMock()
    composer.send_prompt = AsyncMock()
    composer.read_chips = AsyncMock(return_value=[])
    composer.submit_and_observe = AsyncMock(
        return_value=GenerationRecord(
            workflow_id="wf", project_id="p1", media_id="v1", status=3, video_url="https://x"
        )
    )
    monkeypatch.setattr(mc, "MigratedComposer", lambda **_: composer)
    await mc.run_video(
        MagicMock(url="about:blank"),
        GenerateVideoRequest(prompt="a kite", mode=Mode.T2V, count=count),
        project_id="p1",
        save=MagicMock(),
        poll_timeout_s=1.0,
        download=False,
        on_started=None,
    )
    assert composer.submit_and_observe.await_args.kwargs["adopt_prompt"] == expected
