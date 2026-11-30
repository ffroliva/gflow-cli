"""Pure grading. No browser, no IO."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING

from gflow_cli.config import UiMode
from gflow_cli.flow_selectors.model import Selector

if TYPE_CHECKING:
    from gflow_cli.api.transports._mc_common import ModelMenuMatcher


class Grade(Enum):
    HIT = "hit"
    FALLBACK = "fallback"  # a later candidate held — warn, do not fail
    AMBIGUOUS = "ambiguous"  # >1 match; drivers use .first, so this misclicks
    MISS = "miss"
    EXPECTED_ABSENT = "expected_absent"


@dataclass(frozen=True)
class Outcome:
    selector_key: str
    grade: Grade
    resolved_index: int | None

    @property
    def is_failure(self) -> bool:
        return self.grade in (Grade.MISS, Grade.AMBIGUOUS)


def grade(
    selector: Selector,
    resolved_index: int | None,
    match_count: int,
    observed_mode: UiMode,
) -> Outcome:
    """``observed_mode`` is REQUIRED, deliberately.

    Defaulting it to None let a mode-scoped selector be graded with no context,
    which produced a guaranteed false DRIFT on every agentic capture. Requiring
    it moves that guarantee to the type level — the caller cannot forget.
    """
    if resolved_index is not None:
        if selector.expect_unique and match_count > 1:
            return Outcome(selector.key, Grade.AMBIGUOUS, resolved_index)
        g = Grade.HIT if resolved_index == 0 else Grade.FALLBACK
        return Outcome(selector.key, g, resolved_index)

    if selector.mode is not None and selector.mode != observed_mode:
        return Outcome(selector.key, Grade.EXPECTED_ABSENT, None)
    return Outcome(selector.key, Grade.MISS, None)


def grade_menu(
    offered: Sequence[str] | None,
    entries: Mapping[str, ModelMenuMatcher],
    *,
    optional: Collection[str],
    repeatable: Collection[str] = (),
) -> list[Outcome]:
    """Grade a menu's entries by label, with the driver's own matchers (#622).

    ``offered`` is the menu's item texts, or ``None`` when this arm renders no menu or a
    menu read failed (entries are marked not evaluated rather than missing). An entry
    must match exactly one item: the driver refuses two hits, so two is drift.
    An ``optional`` entry (shown only for some tiers or loads) may be absent. Only a
    ``repeatable`` entry may match several items: the bare ``[Lower Priority]`` tag matches
    every throttled model, which is Flow's load, not a moved selector. The printed menu
    names them.
    """
    results: list[Outcome] = []
    for key, matcher in entries.items():
        hits = matcher.hits(offered or ())
        if len(hits) == 1 or (hits and key in repeatable):
            results.append(Outcome(key, Grade.HIT, 0))
        elif hits:
            results.append(Outcome(key, Grade.AMBIGUOUS, 0))
        elif offered is None or key in optional:
            results.append(Outcome(key, Grade.EXPECTED_ABSENT, None))
        else:
            results.append(Outcome(key, Grade.MISS, None))
    return results
