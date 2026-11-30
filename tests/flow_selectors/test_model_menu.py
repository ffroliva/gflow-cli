"""#622: the nightly drift check grades the video model picker by its entries' labels."""

from __future__ import annotations

from gflow_cli.api.transports._mc_common import VIDEO_MODEL_MENU_MATCHERS
from gflow_cli.api.video import VideoModel
from gflow_cli.flow_selectors import registry
from gflow_cli.flow_selectors.grading import Grade, grade_menu
from gflow_cli.flow_selectors.model import Selector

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
        offered, registry.VIDEO_MODEL_MENU, optional=registry.VIDEO_MODEL_MENU_OPTIONAL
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
    assert registry.VIDEO_MODEL_MENU_OPTIONAL <= registry.VIDEO_MODEL_MENU.keys()


def test_each_live_label_resolves_to_exactly_one_entry() -> None:
    """Both Omni tiers are graded on their full label; neither swallows the other."""
    grades = _grades(LIVE_MENU)
    assert grades == dict.fromkeys(registry.VIDEO_MODEL_MENU, Grade.HIT)


def test_an_entry_matching_two_menu_items_is_ambiguous() -> None:
    """The driver refuses a matcher with two hits, so the canary must fail on it too."""
    menu = [*LIVE_MENU, "Omni 1.1 Flash"]
    outcomes = grade_menu(
        menu, registry.VIDEO_MODEL_MENU, optional=registry.VIDEO_MODEL_MENU_OPTIONAL
    )
    omni = next(o for o in outcomes if o.selector_key == _key(VideoModel.OMNI_FLASH))
    assert omni.grade is Grade.AMBIGUOUS
    assert omni.is_failure


def test_a_tier_or_load_dependent_entry_missing_is_not_drift() -> None:
    """Lower Priority shows only while Flow throttles; Quality only on some tiers."""
    assert registry.VIDEO_MODEL_MENU_OPTIONAL == {
        _key(VideoModel.VEO_3_1_LITE_LOWER_PRIORITY),
        _key(VideoModel.VEO_3_1_QUALITY),
    }
    menu = [t for t in LIVE_MENU if "Quality" not in t and "Lower" not in t]
    outcomes = grade_menu(
        menu, registry.VIDEO_MODEL_MENU, optional=registry.VIDEO_MODEL_MENU_OPTIONAL
    )
    absent = {o.selector_key: o for o in outcomes if o.grade is Grade.EXPECTED_ABSENT}
    assert set(absent) == registry.VIDEO_MODEL_MENU_OPTIONAL
    assert not [o for o in outcomes if o.is_failure]


def test_a_required_entry_missing_is_drift() -> None:
    menu = [t for t in LIVE_MENU if "Fast" not in t]
    assert _grades(menu)[_key(VideoModel.VEO_3_1_FAST)] is Grade.MISS


def test_no_menu_on_this_arm_grades_every_entry_expected_absent() -> None:
    """The agent-only composer has no model picker: nothing there is drift."""
    assert _grades(None) == dict.fromkeys(registry.VIDEO_MODEL_MENU, Grade.EXPECTED_ABSENT)
