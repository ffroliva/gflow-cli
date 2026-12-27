"""How ElevenLabs states a refusal, for its speech and sound adapters."""

from __future__ import annotations

from typing import Any, cast

import httpx

PLAN_CODE = "paid_plan_required"
_CREDIT_CODES = frozenset({"insufficient_credits", "payment_required", "quota_exceeded"})


def refusal_codes(response: httpx.Response) -> tuple[str, ...]:
    """The reply's ``detail.code``, then ``detail.status``, which ElevenLabs calls legacy."""
    try:
        detail: Any = response.json().get("detail")
    except (ValueError, AttributeError):
        return ()
    if not isinstance(detail, dict):
        return ()
    fields = cast(dict[str, Any], detail)
    codes = (fields.get("code"), fields.get("status"))
    return tuple(code for code in codes if isinstance(code, str))


def out_of_credits(status: int, codes: tuple[str, ...]) -> bool:
    if PLAN_CODE in codes:  # also a 402, with credits left
        return False
    return status == 402 or not _CREDIT_CODES.isdisjoint(codes)
