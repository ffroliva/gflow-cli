"""#622: the nightly drift check grades the video model picker by its entries' labels."""

from __future__ import annotations

from datetime import date

import pytest
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from gflow_cli.api.model_catalog import RETIRES_ON
from gflow_cli.api.transports._mc_common import VIDEO_MODEL_MENU_MATCHERS, VISIBLE_OVERLAY
from gflow_cli.api.transports.migrated_composer import MigratedComposer
from gflow_cli.api.video import VideoModel
from gflow_cli.flow_selectors import registry
from gflow_cli.flow_selectors.grading import Grade, Outcome, grade_menu
from gflow_cli.flow_selectors.model import Selector
from scripts.probe import run_probe

# Before any model in RETIRES_ON leaves: only the tier/load-dependent entries are optional.
BEFORE_RETIREMENTS = date(2026, 11, 30)

# The menu as Flow rendered it (icon ligature first, as all_text_contents returns it).
LIVE_MENU = [
    "volume_upOmni 1.1 Flash",
    "volume_upOmni 1.2 Flash",
    "volume_upVeo 3.1 - Lite",
    "volume_upVeo 3.1 - Fast",
    "volume_upVeo 3.1 - Quality",
    "volume_upVeo 3.1 - Lite [Lower Priority]",
]


def _key(model: VideoModel) -> str:
    return f"migrated.model_menu.{model.value}"


def _grades(offered: list[str] | None) -> dict[str, Grade]:
    outcomes = grade_menu(
        offered,
        registry.VIDEO_MODEL_MENU,
        optional=registry.video_model_menu_optional(BEFORE_RETIREMENTS),
        repeatable=registry.VIDEO_MODEL_MENU_REPEATABLE,
    )
    return {o.selector_key: o.grade for o in outcomes}


def test_every_entry_reuses_the_driver_s_own_matcher() -> None:
    """No second copy of the matching logic: a matcher edit moves the canary with it."""
    assert registry.VIDEO_MODEL_MENU == {
        _key(model): matcher for model, matcher in VIDEO_MODEL_MENU_MATCHERS.items()
    }


def test_menu_keys_are_valid_registry_keys() -> None:
    for key in registry.VIDEO_MODEL_MENU:
        Selector(key=key, surface="migrated_editor", candidates=("unused",))  # validates
    assert (
        registry.video_model_menu_optional(BEFORE_RETIREMENTS) <= registry.VIDEO_MODEL_MENU.keys()
    )


def test_each_live_label_resolves_to_exactly_one_entry() -> None:
    """Both Omni tiers are graded on their full label; neither swallows the other."""
    grades = _grades(LIVE_MENU)
    assert grades == dict.fromkeys(registry.VIDEO_MODEL_MENU, Grade.HIT)


def test_an_entry_matching_two_menu_items_is_ambiguous() -> None:
    """The driver refuses a matcher with two hits, so the canary must fail on it too."""
    menu = [*LIVE_MENU, "Omni 1.1 Flash"]
    outcomes = grade_menu(
        menu,
        registry.VIDEO_MODEL_MENU,
        optional=registry.video_model_menu_optional(BEFORE_RETIREMENTS),
    )
    omni = next(o for o in outcomes if o.selector_key == _key(VideoModel.OMNI_FLASH))
    assert omni.grade is Grade.AMBIGUOUS
    assert omni.is_failure


def test_a_tier_or_load_dependent_entry_missing_is_not_drift() -> None:
    """Lower Priority shows only while Flow throttles; Quality only on some tiers."""
    assert registry.video_model_menu_optional(BEFORE_RETIREMENTS) == {
        _key(VideoModel.VEO_3_1_LITE_LOWER_PRIORITY),
        _key(VideoModel.VEO_3_1_QUALITY),
    }
    menu = [t for t in LIVE_MENU if "Quality" not in t and "Lower" not in t]
    outcomes = grade_menu(
        menu,
        registry.VIDEO_MODEL_MENU,
        optional=registry.video_model_menu_optional(BEFORE_RETIREMENTS),
    )
    absent = {o.selector_key: o for o in outcomes if o.grade is Grade.EXPECTED_ABSENT}
    assert set(absent) == registry.video_model_menu_optional(BEFORE_RETIREMENTS)
    assert not [o for o in outcomes if o.is_failure]


def test_a_required_entry_missing_is_drift() -> None:
    menu = [t for t in LIVE_MENU if "Fast" not in t]
    assert _grades(menu)[_key(VideoModel.VEO_3_1_FAST)] is Grade.MISS


def test_no_menu_on_this_arm_grades_every_entry_expected_absent() -> None:
    """The agent-only composer has no model picker: nothing there is drift."""
    assert _grades(None) == dict.fromkeys(registry.VIDEO_MODEL_MENU, Grade.EXPECTED_ABSENT)


def test_a_model_past_its_retirement_date_is_optional() -> None:
    """From Flow's announced date a retired entry's absence is planned, not drift."""
    retired = {_key(model) for model in RETIRES_ON}
    assert retired, "RETIRES_ON is empty: this test no longer exercises anything"
    day = max(RETIRES_ON.values())
    assert retired <= registry.video_model_menu_optional(day)
    assert not retired & registry.video_model_menu_optional(BEFORE_RETIREMENTS) - {
        _key(VideoModel.VEO_3_1_QUALITY)  # optional by tier anyway
    }
    menu = [t for t in LIVE_MENU if "Omni 1.1" not in t and "Fast" not in t]
    outcomes = grade_menu(
        menu, registry.VIDEO_MODEL_MENU, optional=registry.video_model_menu_optional(day)
    )
    assert not [o for o in outcomes if o.is_failure]


def test_two_throttled_models_do_not_fail_the_optional_lower_priority_entry() -> None:
    menu = [*LIVE_MENU, "volume_upVeo 3.1 - Fast [Lower Priority]"]
    grades = _grades(menu)
    assert grades[_key(VideoModel.VEO_3_1_LITE_LOWER_PRIORITY)] is Grade.HIT


def test_a_full_label_entry_matching_two_items_is_ambiguous_even_when_optional() -> None:
    """Only the tag-only Lower Priority entry may repeat; Quality twice is refused by the driver."""
    menu = [*LIVE_MENU, "volume_upVeo 3.1 - Quality (Preview)"]
    assert _grades(menu)[_key(VideoModel.VEO_3_1_QUALITY)] is Grade.AMBIGUOUS


def test_a_retiring_model_is_optional_one_day_early() -> None:
    """Flow's date has no zone: the same one-day grace model_catalog gives a retirement."""
    day = min(RETIRES_ON.values())
    eve = date.fromordinal(day.toordinal() - 1)
    early = registry.video_model_menu_optional(eve)
    assert {_key(m) for m, d in RETIRES_ON.items() if d == day} <= early


def test_only_models_in_the_picker_are_made_optional(monkeypatch: pytest.MonkeyPatch) -> None:
    menu_models = dict(VIDEO_MODEL_MENU_MATCHERS)
    del menu_models[VideoModel.VEO_3_1_FAST]
    monkeypatch.setattr(registry, "VIDEO_MODEL_MENU_MATCHERS", menu_models)
    optional = registry.video_model_menu_optional(max(RETIRES_ON.values()))
    assert _key(VideoModel.VEO_3_1_FAST) not in optional


# --- read_video_model_menu cleanup, offline (#622 review) -------------------------------


class _Loc:
    """One locator stand-in for every query the probe makes."""

    def __init__(self, page: _Page, selector: str = "") -> None:
        self.page = page
        self.selector = selector
        self.first = self

    def filter(self, **_: object) -> _Loc:
        return self

    async def count(self) -> int:
        if self.selector == run_probe._MENU_SURFACE:  # noqa: SLF001
            return 1 if (self.page.menu_open and not self.page.menu_role_drifted) else 0
        if self.selector == VISIBLE_OVERLAY:  # the pane, menu, plus any toast overlay
            return 1 + int(self.page.menu_open) + int(self.page.toast_open)
        return 1 if self.page.mode == "image" else 0

    async def get_attribute(self, name: str, **_: object) -> str | None:
        if name == "aria-expanded" and not self.page.aria_expanded_absent:
            return "true" if self.page.menu_open else "false"
        return None

    async def text_content(self) -> str:
        return f"{self.page.mode} model 16:9 x1"

    async def click(self, **_: object) -> None:
        if self.page.toast_hides_on_click:
            self.page.toast_open = False
        if self.page.toast_appears_on_click:
            self.page.toast_open = True
        self.page.menu_open = True

    async def wait_for(self, **_: object) -> None:
        if self.page.menu_fails or self.page.items_drifted:
            raise PlaywrightTimeoutError("menu did not open")

    async def is_visible(self) -> bool:
        return self.page.menu_open and not self.page.items_drifted

    async def all_text_contents(self) -> list[str]:
        return list(LIVE_MENU)


class _Keyboard:
    def __init__(self, page: _Page) -> None:
        self.page = page

    async def press(self, key: str) -> None:
        self.page.calls.append(f"press:{key}")
        self.page.menu_open = False


class _Page:
    def __init__(
        self,
        *,
        image_mode: bool,
        menu_fails: bool = False,
        menu_renders: bool = True,
        items_drifted: bool = False,
        menu_role_drifted: bool = False,
        aria_expanded_absent: bool = False,
        toast_hides_on_click: bool = False,
        toast_appears_on_click: bool = False,
    ):
        self.mode = "image" if image_mode else "video"
        self.menu_fails = menu_fails
        self.menu_renders = menu_renders
        self.items_drifted = items_drifted  # the menu opens; its item role no longer matches
        self.menu_role_drifted = menu_role_drifted
        self.aria_expanded_absent = aria_expanded_absent
        self.toast_hides_on_click = toast_hides_on_click
        self.toast_appears_on_click = toast_appears_on_click
        self.toast_open = toast_hides_on_click
        self.menu_open = False
        self.calls: list[str] = []
        self.keyboard = _Keyboard(self)

    def locator(self, selector: str) -> _Loc:
        return _Loc(self, selector)


async def _select(self: MigratedComposer, page: _Page, pane: _Page, **kw: str) -> None:
    page.calls.append(f"select:{kw['lig']}")
    page.mode = "video" if kw["lig"] == "videocam" else "image"


async def _failing_restore(self: MigratedComposer, page: _Page, pane: _Page, **kw: str) -> None:
    await _select(self, page, pane, **kw)
    if kw["lig"] == "image":
        page.mode = "video"
        raise RuntimeError("restore failed")


@pytest.fixture
def fake_composer(monkeypatch: pytest.MonkeyPatch) -> None:
    async def open_pane(self: MigratedComposer, page: _Page) -> _Page:
        page.calls.append("open")
        return page

    async def close_pane(self: MigratedComposer, page: _Page, *, strict: bool = True) -> None:
        page.calls.append(f"close:strict={strict}")

    async def picker(page: _Page, pane: _Page, *, what: str) -> _Loc:
        loc = _Loc(page)
        if not page.menu_renders:  # the click lands, but no menu appears

            async def _click_no_menu(**_: object) -> None:
                if page.toast_appears_on_click:
                    page.toast_open = True

            loc.click = _click_no_menu  # type: ignore[method-assign]
        return loc

    monkeypatch.setattr(MigratedComposer, "_open_pane", open_pane)
    monkeypatch.setattr(MigratedComposer, "_select", _select)
    monkeypatch.setattr(MigratedComposer, "_close_pane", close_pane)
    monkeypatch.setattr(run_probe, "_visible_model_picker", picker)
    monkeypatch.setattr(run_probe, "_ligature", lambda page, name: None)


@pytest.mark.usefixtures("fake_composer")
async def test_success_closes_the_menu_restores_image_mode_then_closes_strictly() -> None:
    page = _Page(image_mode=True)
    assert await run_probe.read_video_model_menu(page) == LIVE_MENU  # type: ignore[arg-type]
    assert page.calls == [
        "open",
        "select:videocam",
        "press:Escape",
        "select:image",
        "close:strict=True",
    ]


@pytest.mark.usefixtures("fake_composer")
async def test_a_menu_read_failure_keeps_its_error_and_still_cleans_up() -> None:
    """The original TimeoutError surfaces; the menu closes before the mode is restored."""
    page = _Page(image_mode=True, menu_fails=True)
    with pytest.raises(PlaywrightTimeoutError, match="menu did not open"):
        await run_probe.read_video_model_menu(page)  # type: ignore[arg-type]
    assert page.calls == [
        "open",
        "select:videocam",
        "press:Escape",
        "select:image",
        "close:strict=False",
    ]


@pytest.mark.usefixtures("fake_composer")
async def test_a_drifted_item_role_still_closes_the_open_menu() -> None:
    """Escape is decided by the overlay stack, not by the item selector that just drifted."""
    page = _Page(image_mode=True, items_drifted=True)
    with pytest.raises(PlaywrightTimeoutError):
        await run_probe.read_video_model_menu(page)  # type: ignore[arg-type]
    assert page.calls[2:] == ["press:Escape", "select:image", "close:strict=False"]
    assert page.mode == "image"


@pytest.mark.usefixtures("fake_composer")
async def test_no_escape_when_the_menu_never_opened() -> None:
    """An Escape with no menu up would close the pane before the mode is restored."""
    page = _Page(image_mode=True, menu_fails=True, menu_renders=False)
    with pytest.raises(PlaywrightTimeoutError):
        await run_probe.read_video_model_menu(page)  # type: ignore[arg-type]
    assert "press:Escape" not in page.calls
    assert page.calls[-2:] == ["select:image", "close:strict=False"]


@pytest.mark.usefixtures("fake_composer")
async def test_a_failed_restore_does_not_replace_the_original_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(MigratedComposer, "_select", _failing_restore)
    page = _Page(image_mode=True, menu_fails=True)
    with pytest.raises(PlaywrightTimeoutError):
        await run_probe.read_video_model_menu(page)  # type: ignore[arg-type]
    assert page.calls[-1] == "close:strict=False"


@pytest.mark.usefixtures("fake_composer")
async def test_a_pane_already_in_video_mode_is_not_switched() -> None:
    page = _Page(image_mode=False)
    await run_probe.read_video_model_menu(page)  # type: ignore[arg-type]
    assert page.calls == ["open", "press:Escape", "close:strict=True"]


# --- check_video_model_menu: the label is compared on every path (#622 review) -----------


def _failed(outcomes: list[Outcome]) -> set[str]:
    return {o.selector_key for o in outcomes if o.is_failure}


@pytest.mark.usefixtures("fake_composer")
async def test_check_passes_when_the_picker_reads_and_the_label_is_unchanged() -> None:
    page = _Page(image_mode=True)
    offered, outcomes = await run_probe.check_video_model_menu(page)  # type: ignore[arg-type]
    assert offered == LIVE_MENU
    assert outcomes == []


@pytest.mark.usefixtures("fake_composer")
async def test_check_reports_a_read_failure_as_picker_drift_and_still_compares_labels() -> None:
    page = _Page(image_mode=True, menu_fails=True)
    offered, outcomes = await run_probe.check_video_model_menu(page)  # type: ignore[arg-type]
    assert offered is None
    assert _failed(outcomes) == {"migrated.model_menu.picker"}
    assert set(_grades(offered).values()) == {Grade.EXPECTED_ABSENT}


@pytest.mark.usefixtures("fake_composer")
async def test_hiding_toast_does_not_skip_escape_when_menu_opens() -> None:
    """#1643(1): a snackbar/toast hiding as the menu opens must not suppress Escape."""
    page = _Page(image_mode=True, toast_hides_on_click=True)
    assert await run_probe.read_video_model_menu(page) == LIVE_MENU  # type: ignore[arg-type]
    assert "press:Escape" in page.calls
    assert page.mode == "image"


@pytest.mark.usefixtures("fake_composer")
async def test_unrelated_toast_appearing_does_not_press_escape_when_menu_never_opened() -> None:
    """#1643(1): an unrelated toast overlay appearing on click must not press Escape."""
    page = _Page(image_mode=True, menu_fails=True, menu_renders=False, toast_appears_on_click=True)
    with pytest.raises(PlaywrightTimeoutError):
        await run_probe.read_video_model_menu(page)  # type: ignore[arg-type]
    assert "press:Escape" not in page.calls
    assert page.mode == "image"


@pytest.mark.usefixtures("fake_composer")
async def test_drifted_menu_role_closes_via_aria_expanded_and_missing_attr_uses_menu_surface() -> (
    None
):
    """#1643(1): both aria-expanded and the mounted menu surface independently trigger Escape."""
    page_role = _Page(image_mode=True, menu_fails=True, menu_role_drifted=True)
    with pytest.raises(PlaywrightTimeoutError):
        await run_probe.read_video_model_menu(page_role)  # type: ignore[arg-type]
    assert "press:Escape" in page_role.calls

    page_surface = _Page(image_mode=True, items_drifted=True, aria_expanded_absent=True)
    with pytest.raises(PlaywrightTimeoutError):
        await run_probe.read_video_model_menu(page_surface)  # type: ignore[arg-type]
    assert "press:Escape" in page_surface.calls


@pytest.mark.usefixtures("fake_composer")
async def test_check_keeps_good_read_when_only_final_pane_close_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#1643(2): a strict pane-close failure reports `.close` without discarding `offered`."""
    from gflow_cli.errors import UiSelectorDriftError

    async def failing_close(self: MigratedComposer, page: _Page, *, strict: bool = True) -> None:
        page.calls.append(f"close:strict={strict}")
        if strict:
            raise UiSelectorDriftError("pane stuck open")

    monkeypatch.setattr(MigratedComposer, "_close_pane", failing_close)
    page = _Page(image_mode=True)
    offered, outcomes = await run_probe.check_video_model_menu(page)  # type: ignore[arg-type]
    assert offered == LIVE_MENU
    assert _failed(outcomes) == {"migrated.model_menu.close"}
    assert _grades(offered) == dict.fromkeys(registry.VIDEO_MODEL_MENU, Grade.HIT)


@pytest.mark.usefixtures("fake_composer")
async def test_check_reports_a_failed_restore_distinctly(monkeypatch: pytest.MonkeyPatch) -> None:
    """The read error AND the restore that left the pane in Video mode both surface."""
    monkeypatch.setattr(MigratedComposer, "_select", _failing_restore)
    page = _Page(image_mode=True, menu_fails=True)
    offered, outcomes = await run_probe.check_video_model_menu(page)  # type: ignore[arg-type]
    assert offered is None
    assert _failed(outcomes) == {"migrated.model_menu.picker", "migrated.model_menu.restore"}
