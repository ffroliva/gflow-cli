"""Match a number as Flow writes it on Arabic, Persian and other right-to-left pages (#2333).

Written as escapes because the patterns also run in the page, where ``\\d`` is ASCII only.
"""

from __future__ import annotations

# ASCII, Arabic-Indic and Persian digits, for use inside a character class.
ANY_DIGIT = r"0-9\u0660-\u0669\u06f0-\u06f9"
# Space, or an invisible direction mark: the Persian page writes ``x1`` as ``\u202bx\u06f1``.
LEADING = r"[\s\u200e\u200f\u202a-\u202e\u2066-\u2069]*"


def number_pattern(number: str) -> str:
    """The digits of *number* in any of the three scripts, with no further digit after them."""
    return "".join(rf"[{d}\u066{d}\u06f{d}]" for d in number) + f"(?![{ANY_DIGIT}])"
