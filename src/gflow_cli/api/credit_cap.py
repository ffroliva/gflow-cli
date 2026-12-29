"""Pure credit quote parsing and per-command budget enforcement."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence

from gflow_cli.errors import (
    RETRY_ACTIONS,
    CreditCapExceededError,
    GFlowError,
    clear_uncharged,
)

_INTEGER = re.compile(r"(?<!\d)\d+(?!\d)")


def normalize_digits(text: str) -> str:
    """Translate any Unicode decimal digit (e.g. Arabic-Indic ``٦``) to ASCII ``0``–``9``."""
    return "".join(str(unicodedata.digit(ch)) if ch.isdecimal() else ch for ch in text)


def _compact_char_ranges(codepoints: list[int]) -> str:
    sorted_cps = sorted(codepoints)
    parts: list[str] = []
    start = prev = sorted_cps[0]
    for cp in sorted_cps[1:]:
        if cp == prev + 1:
            prev = cp
        else:
            parts.append(f"{chr(start)}-{chr(prev)}" if prev > start else chr(start))
            start = prev = cp
    parts.append(f"{chr(start)}-{chr(prev)}" if prev > start else chr(start))
    return "".join(parts)


_BMP_DECIMAL_CPS = [cp for cp in range(0x10000) if unicodedata.category(chr(cp)) == "Nd"]
DECIMAL_RANGE_BODY = _compact_char_ranges(_BMP_DECIMAL_CPS)
ANY_DECIMAL_DIGIT = f"[{DECIMAL_RANGE_BODY}]"
_DIGIT_CLASSES: dict[str, str] = {
    str(d): f"[{''.join(chr(cp) for cp in _BMP_DECIMAL_CPS if unicodedata.digit(chr(cp)) == d)}]"
    for d in range(10)
}


def digit_pattern(text: str) -> str:
    """Regex matching *text* across ASCII and BMP Unicode decimal digits (Python & JS safe)."""
    return "".join(_DIGIT_CLASSES[ch] if ch in _DIGIT_CLASSES else re.escape(ch) for ch in text)


def mark_prior_work_billed(
    exc: Exception,
    prior_work_billed: bool,
    *,
    hint: str = "This command already billed Flow for earlier work; check Flow before re-running.",
) -> Exception:
    """Preserve actionable failure advice while reporting confirmed earlier spend.

    Retry advice becomes ``reconcile`` with ``hint``: a re-run would pay again."""
    if not prior_work_billed:
        return exc
    if not isinstance(exc, GFlowError):
        clear_uncharged(exc)
        return exc
    next_action = exc.resolved_next_action()
    if exc.charged != "yes":
        exc.charged = "yes"
    if isinstance(exc, CreditCapExceededError):
        return exc
    if next_action in RETRY_ACTIONS:
        exc.next_action = "reconcile"
        exc.retryable = False
        exc.remediation = hint
    return exc


def parse_credit_quote(label: str) -> int | None:
    """Return the sole integer token in Flow's credit label, or None if ambiguous."""
    matches = _INTEGER.findall(normalize_digits(label))
    return int(matches[0]) if len(matches) == 1 else None


def enforce_credit_cap(
    *, quoted: int | None, max_credits: int | None, route: str = ""
) -> int | None:
    """Fail closed for an unreadable quote when a cap is active."""
    if max_credits is None:
        return quoted
    if quoted is None or quoted > max_credits:
        raise CreditCapExceededError(quoted=quoted, max_credits=max_credits, route=route)
    return quoted


def resolve_max_credits(cli_value: int | None, configured: int | None) -> int | None:
    """Use an explicit CLI cap when supplied; otherwise use the environment setting."""
    return cli_value if cli_value is not None else configured


def merged_media_ids(prior: Sequence[str], exc: BaseException) -> list[str]:
    """List previous outputs followed by any additional ids attached to the failure."""
    return list(dict.fromkeys([*prior, *getattr(exc, "completed_media_ids", [])]))


def preserve_credit_cap_partials(
    exc: BaseException, completed_media_ids: Sequence[str]
) -> list[str]:
    """Attach prior and current billed media ids to a credit-cap failure."""
    prior = list(completed_media_ids)
    current = [
        media_id for media_id in getattr(exc, "completed_media_ids", []) if media_id not in prior
    ]
    all_ids = prior + current
    if isinstance(exc, CreditCapExceededError) and all_ids:
        if exc.charged != "maybe":
            exc.charged = "maybe" if current else "yes"
        exc.next_action = "reconcile"
        exc.retryable = False
        exc.completed_media_ids = all_ids
    return current


def account_failed_spend(
    budget: CreditBudget,
    exc: BaseException,
    completed_media_ids: Sequence[str] = (),
) -> list[str]:
    """Account for possible or confirmed spend from a failed generation step."""
    current_ids = preserve_credit_cap_partials(exc, completed_media_ids)
    quote = getattr(exc, "quoted_credits", None)
    if budget.remaining is not None and (quote is not None or current_ids):
        budget.remaining = max(0, budget.remaining - quote) if quote is not None else 0
    return current_ids


class CreditBudget:
    """Mutable remaining credits for a multi-submit command."""

    def __init__(self, max_credits: int | None) -> None:
        self.remaining = max_credits

    @property
    def max_credits(self) -> int | None:
        """Cap to pass to the next submission."""
        return self.remaining

    def record_spend(self, quoted: int | None) -> None:
        """Deduct a completed submission's quote; unknown cost fails closed."""
        if self.remaining is None:
            return
        if quoted is None or quoted > self.remaining:
            limit = self.remaining
            self.remaining = 0 if quoted is None else max(0, self.remaining - quoted)
            error = CreditCapExceededError(quoted=quoted, max_credits=limit)
            error.charged, error.next_action = "maybe", "reconcile"
            error.retryable = False
            raise error
        self.remaining -= quoted
