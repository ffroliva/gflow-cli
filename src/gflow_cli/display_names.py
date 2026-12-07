"""The rule for a project title or character name gflow creates or renames (#1808).

Flow stores titles and names verbatim up to at least 10,000 code points
(docs/superpowers/spikes/2026-12-05-title-and-name-limits.md), so the cap is gflow's own.
A refusal never quotes the value: a title can carry private text or control characters.
Lookups of existing objects use :func:`check_lookup_name`, because a name made in Flow's UI
may break this rule and must stay addressable.
"""

from __future__ import annotations

import unicodedata
from typing import Literal

#: Code points, counted with ``len`` after stripping surrounding whitespace.
MAX_NAME_LENGTH = 255

#: Bidi embeddings, overrides and isolates, the BOM, the invisible operators, and the line and
#: paragraph separators (which break a row like a newline). Joiners (U+200C, U+200D) and tag
#: characters stay valid: emoji and Persian/Indic text use them.
_INVISIBLE = frozenset(
    [
        *range(0x202A, 0x202F),
        *range(0x2066, 0x206A),
        0xFEFF,
        *range(0x2060, 0x2065),
        0x2028,
        0x2029,
    ]
)

Rule = Literal["required", "forbidden_character", "max_length"]


class NameRuleError(ValueError):
    """A title or name the rule refuses; :meth:`member` is its RFC 9457 ``errors`` entry."""

    def __init__(self, field: str, rule: Rule, limit: int | None, reason: str) -> None:
        super().__init__(f"{field} {reason}")
        self.field = field
        self.rule = rule
        self.limit = limit

    def member(self) -> dict[str, str | int | None]:
        return {"field": self.field, "rule": self.rule, "limit": self.limit}


def check_lookup_name(value: str, *, field: str) -> str:
    """*value* unchanged unless it is blank: a name that finds an existing object."""
    if not value.strip():
        raise NameRuleError(field, "required", 1, "must not be empty.")
    return value


def check_name(value: str, *, field: str) -> str:
    """*value* stripped, or :class:`NameRuleError` for a value gflow must not create."""
    name = check_lookup_name(value, field=field).strip()
    for char in name:
        # Cs: a lone surrogate (POSIX argv with invalid bytes) cannot be encoded for Flow.
        if ord(char) in _INVISIBLE or unicodedata.category(char) in ("Cc", "Cs"):
            raise NameRuleError(
                field,
                "forbidden_character",
                None,
                f"contains a control or invisible formatting character (U+{ord(char):04X}).",
            )
    if len(name) > MAX_NAME_LENGTH:
        raise NameRuleError(
            field, "max_length", MAX_NAME_LENGTH, f"is longer than {MAX_NAME_LENGTH} characters."
        )
    return name
