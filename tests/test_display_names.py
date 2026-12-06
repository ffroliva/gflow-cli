"""The rule for a project title or character name gflow creates or renames (#1808)."""

from __future__ import annotations

import pytest

from gflow_cli.display_names import (
    MAX_NAME_LENGTH,
    NameRuleError,
    check_lookup_name,
    check_name,
)

_MARKER = "SEEDED-MARKER-1808"


def test_surrounding_whitespace_is_stripped() -> None:
    assert check_name("  My film \t\n", field="title") == "My film"


@pytest.mark.parametrize("value", ["", "   ", "\t\n"])
def test_an_empty_value_is_refused(value: str) -> None:
    with pytest.raises(NameRuleError) as info:
        check_name(value, field="title")
    assert info.value.member() == {"field": "title", "rule": "required", "limit": 1}


_REFUSED = [
    *(chr(c) for c in range(0x00, 0x20)),
    *(chr(c) for c in range(0x7F, 0xA0)),
    *(chr(c) for c in range(0x202A, 0x202F)),
    *(chr(c) for c in range(0x2066, 0x206A)),
    "﻿",
    *(chr(c) for c in range(0x2060, 0x2065)),
    "\u2028",  # line separator (Zl): breaks a list row or a log line like a newline
    "\u2029",  # paragraph separator (Zp)
    "\udc80",  # a lone surrogate (Cs): it cannot be encoded, so Flow cannot store it
]


@pytest.mark.parametrize("char", _REFUSED, ids=lambda c: f"U+{ord(c):04X}")
def test_control_and_invisible_formatting_characters_are_refused(char: str) -> None:
    with pytest.raises(NameRuleError) as info:
        check_name(f"{_MARKER}{char}{_MARKER}", field="name")
    assert info.value.member() == {"field": "name", "rule": "forbidden_character", "limit": None}
    assert _MARKER not in str(info.value)
    assert f"U+{ord(char):04X}" in str(info.value)


@pytest.mark.parametrize(
    "value",
    [
        "\U0001f469‍\U0001f4bb launch",  # ZWJ emoji sequence
        "می‌خواهم",  # Persian with U+200C (ZWNJ)
        "\U0001f3f4\U000e0067\U000e0062\U000e0065\U000e006e\U000e0067\U000e007f",  # tag flag
    ],
)
def test_joiners_and_tag_characters_are_kept(value: str) -> None:
    assert check_name(value, field="title") == value


def test_the_cap_is_255_code_points_with_an_astral_emoji_at_the_boundary() -> None:
    assert MAX_NAME_LENGTH == 255
    at_cap = "a" * 254 + "\U0001f3ac"  # 255 code points, 256 UTF-16 units
    assert check_name(at_cap, field="title") == at_cap
    with pytest.raises(NameRuleError) as info:
        check_name(at_cap + "\U0001f3ac", field="title")
    assert info.value.member() == {"field": "title", "rule": "max_length", "limit": 255}


def test_the_cap_is_counted_after_strip() -> None:
    assert check_name("  " + "a" * 255 + "  ", field="title") == "a" * 255


def test_the_refusal_never_quotes_the_input() -> None:
    with pytest.raises(NameRuleError) as info:
        check_name(_MARKER * 20, field="title")
    assert _MARKER not in str(info.value)
    assert str(info.value).startswith("title ")


def test_a_lookup_accepts_a_name_the_rule_refuses() -> None:
    odd = f" {_MARKER}‮" + "a" * 300
    assert check_lookup_name(odd, field="name") == odd


def test_a_lookup_refuses_an_empty_name() -> None:
    with pytest.raises(NameRuleError) as info:
        check_lookup_name("  ", field="name")
    assert info.value.member()["rule"] == "required"
