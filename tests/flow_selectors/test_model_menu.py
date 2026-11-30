"""#622: the nightly drift check grades the video model picker by its entries' labels."""

from __future__ import annotations

from datetime import date

import pytest
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from gflow_cli.api.model_catalog import RETIRES_ON
from gflow_cli.api.transports._mc_common import VIDEO_MODEL_MENU_MATCHERS
from gflow_cli.api.transports.migrated_composer import MigratedComposer
from gflow_cli.api.video import VideoModel
from gflow_cli.flow_selectors import registry
from gflow_cli.flow_selectors.grading import Grade, grade_menu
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


# --- read_video_model_menu cleanup, offline (#622 review) -------------------------------


class _Loc:
    """One locator stand-in for every query the probe makes."""

    def __init__(self, page: _Page) -> None:
        self.page = page
        self.first = self

    def filter(self, **_: object) -> _Loc:
        return self

    async def count(self) -> int:
        return 1 if self.page.image_mode else 0

    async def text_content(self) -> str:
        return "Veo 3.1 - Fast 16:9 x1"

    async def click(self, **_: object) -> None:
        self.page.menu_open = True

    async def wait_for(self, **_: object) -> None:
        if self.page.menu_fails:
            raise PlaywrightTimeoutError("menu did not open")

    async def is_visible(self) -> bool:
        return self.page.menu_open

    async def all_text_contents(self) -> list[str]:
        return list(LIVE_MENU)


class _Keyboard:
    def __init__(self, page: _Page) -> None:
        self.page = page

    async def press(self, key: str) -> None:
        self.page.calls.append(f"press:{key}")
        self.page.menu_open = False


class _Page:
    def __init__(self, *, image_mode: bool, menu_fails: bool = False, menu_renders: bool = True):
        self.image_mode = image_mode
        self.menu_fails = menu_fails
        self.menu_renders = menu_renders
        self.menu_open = False
        self.calls: list[str] = []
        self.keyboard = _Keyboard(self)

    def locator(self, _selector: str) -> _Loc:
        return _Loc(self)


@pytest.fixture
def fake_composer(monkeypatch: pytest.MonkeyPatch) -> None:
    async def open_pane(self: MigratedComposer, page: _Page) -> _Page:
        page.calls.append("open")
        return page

    async def select(self: MigratedComposer, page: _Page, pane: _Page, **kw: str) -> None:
        page.calls.append(f"select:{kw['lig']}")

    async def close_pane(self: MigratedComposer, page: _Page, *, strict: bool = True) -> None:
        page.calls.append(f"close:strict={strict}")

    async def picker(page: _Page, pane: _Page, *, what: str) -> _Loc:
        loc = _Loc(page)
        if not page.menu_renders:  # the click lands, but no menu appears
            loc.click = _noop  # type: ignore[method-assign]
        return loc

    async def _noop(**_: object) -> None:
        return None

    monkeypatch.setattr(MigratedComposer, "_open_pane", open_pane)
    monkeypatch.setattr(MigratedComposer, "_select", select)
    monkeypatch.setattr(MigratedComposer, "_close_pane", close_pane)
    monkeypatch.setattr(run_probe, "_visible_model_picker", picker)
    monkeypatch.setattr(run_probe, "_ligature", lambda page, name: None)


@pytest.mark.usefixtures("fake_composer")
async def test_success_closes_the_menu_restores_image_mode_then_closes_strictly() -> None:
    page = _Page(image_mode=True)
    offered, before, after = await run_probe.read_video_model_menu(page)  # type: ignore[arg-type]
    assert offered == LIVE_MENU
    assert before == after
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
    async def select(self: MigratedComposer, page: _Page, pane: _Page, **kw: str) -> None:
        page.calls.append(f"select:{kw['lig']}")
        if kw["lig"] == "image":
            raise RuntimeError("restore failed")

    monkeypatch.setattr(MigratedComposer, "_select", select)
    page = _Page(image_mode=True, menu_fails=True)
    with pytest.raises(PlaywrightTimeoutError):
        await run_probe.read_video_model_menu(page)  # type: ignore[arg-type]
    assert page.calls[-1] == "close:strict=False"


@pytest.mark.usefixtures("fake_composer")
async def test_a_pane_already_in_video_mode_is_not_switched() -> None:
    page = _Page(image_mode=False)
    await run_probe.read_video_model_menu(page)  # type: ignore[arg-type]
    assert page.calls == ["open", "press:Escape", "close:strict=True"]
