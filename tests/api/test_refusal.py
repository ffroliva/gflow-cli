"""The ``PUBLIC_ERROR_UNUSUAL_ACTIVITY`` refusal contract (#1563).

Exit code, ``charged`` and ``next_action`` are what an agent reads to decide whether to
run again, so each upscale scale and RPC is pinned here.
"""

from __future__ import annotations

import pytest

from gflow_cli.api.refusal import unusual_activity_refusal, upscale_refusal
from gflow_cli.errors import WafRejectionError, exit_code_for, is_retryable


@pytest.mark.parametrize(
    ("scale", "rpcid", "charged", "next_action"),
    [
        ("1080p", "p0UkFb", "no", "wait"),
        ("2k", "SPrCad", "no", "wait"),
        ("720p", "p0UkFb", "no", "wait"),
        ("270p", "p0UkFb", "no", "wait"),
        ("360p", "p0UkFb", "maybe", "wait"),  # not a valid scale: exercises the unmeasured fallback
        ("4k", "p0UkFb", "maybe", "reconcile"),
        ("4k", "SPrCad", "maybe", "reconcile"),
        ("8k", "SPrCad", "maybe", "reconcile"),
        ("1080p", "jwpduf", "maybe", "reconcile"),
        ("720p", "jwpduf", "maybe", "reconcile"),
    ],
)
def test_upscale_refusal_contract(scale: str, rpcid: str, charged: str, next_action: str) -> None:
    err = upscale_refusal(rpcid=rpcid, code=7, scale=scale)

    assert isinstance(err, WafRejectionError)
    assert exit_code_for(err) == 10
    assert err.charged == charged
    assert err.next_action == next_action
    assert err.resolved_next_action() == next_action
    assert is_retryable(err) is False
    assert err.route == f"batchexecute:{rpcid}"
    assert "PUBLIC_ERROR_UNUSUAL_ACTIVITY" in err.detail
    pd = err.to_problem_details()
    assert pd["charged"] == charged
    assert pd["next_action"] == next_action
    assert "retry_after" not in pd


@pytest.mark.parametrize(
    ("scale", "rpcid"), [("4k", "p0UkFb"), ("360p", "p0UkFb"), ("1080p", "jwpduf")]
)
def test_a_refusal_that_may_have_billed_never_says_nothing_was_charged(
    scale: str, rpcid: str
) -> None:
    hint = upscale_refusal(rpcid=rpcid, code=7, scale=scale).remediation_hint.lower()

    assert "nothing was charged" not in hint
    assert "docs/account_safety.md" in hint


def test_a_reconcile_refusal_says_check_before_running_again() -> None:
    hint = upscale_refusal(rpcid="p0UkFb", code=7, scale="4k").remediation_hint

    assert "credit balance" in hint
    assert "before running it again" in hint


def test_a_free_refusal_says_nothing_was_charged_and_names_the_cooldown() -> None:
    from gflow_cli.api.refusal import COOLDOWN_GUIDANCE

    hint = upscale_refusal(rpcid="p0UkFb", code=7, scale="1080p").remediation_hint

    assert "nothing was charged" in hint
    assert COOLDOWN_GUIDANCE in hint
    assert "docs/ACCOUNT_SAFETY.md" in hint


def test_no_refusal_hint_suggests_switching_profiles() -> None:
    for charged, action in (("no", "wait"), ("maybe", "wait"), ("maybe", "reconcile")):
        err = unusual_activity_refusal(
            "x", route="batchexecute:x", charged=charged, next_action=action
        )
        assert "another profile" not in err.remediation_hint


def _refusal_reply(rpcid: str) -> str:
    import json

    status = [7, None, [["type.googleapis.com/google.rpc.ErrorInfo", [_UNUSUAL]]]]
    return ")]}'\n\n1234\n" + json.dumps([["wrb.fr", rpcid, None, None, None, status]])


_UNUSUAL = "PUBLIC_ERROR_UNUSUAL_ACTIVITY"


def test_a_refused_generation_submit_reads_not_charged_and_wait() -> None:
    """The hint already said nothing was charged; the fields now agree with it."""
    from gflow_cli.api.refusal import COOLDOWN_GUIDANCE
    from gflow_cli.api.transports._mc_refusal import _submit_refusal

    err = _submit_refusal(_refusal_reply("ogiZ0b"), ("ogiZ0b",))

    assert isinstance(err, WafRejectionError)
    assert (err.charged, err.next_action, is_retryable(err)) == ("no", "wait", False)
    assert err.route == "batchexecute:ogiZ0b"
    assert "nothing was charged" in err.remediation_hint
    assert COOLDOWN_GUIDANCE in err.remediation_hint


def test_waf_refusal_final_reads_wait() -> None:
    from gflow_cli.api.refusal import waf_refusal_final

    err = waf_refusal_final()

    assert (err.charged, err.next_action, is_retryable(err)) == ("no", "wait", False)
    assert err.resolved_next_action() == "wait"


def test_the_mcp_error_carries_the_same_outcome() -> None:
    """Scenario row 13: MCP and serve read the error object; no adapter remaps it."""
    from gflow_cli.mcp.tools import _gflow_error_dict

    for scale, expected in (("1080p", ("no", "wait")), ("4k", ("maybe", "reconcile"))):
        got = _gflow_error_dict(upscale_refusal(rpcid="p0UkFb", code=7, scale=scale))
        assert (got["charged"], got["next_action"], got["retryable"]) == (*expected, False)


def test_a_ui_refusal_with_a_generation_record_reads_maybe_and_reconcile() -> None:
    """The UI path applies the direct path's rule: a refusal frame beside a generation
    record may follow a billed submit, so it never says nothing was charged."""
    from gflow_cli.api.transports._mc_refusal import _submit_refusal
    from tests.api.test_submit_policy import _envelope_with_error_and_record

    err = _submit_refusal(_envelope_with_error_and_record("ogiZ0b", _UNUSUAL), ("ogiZ0b",))

    assert isinstance(err, WafRejectionError)
    assert (err.charged, err.next_action, is_retryable(err)) == ("maybe", "reconcile", False)
    assert "nothing was charged" not in err.remediation_hint


def test_upscale_refusal_reads_the_scale_case_insensitively() -> None:
    err = upscale_refusal(rpcid="p0UkFb", code=7, scale=" 4K ")

    assert (err.charged, err.next_action) == ("maybe", "reconcile")


def test_a_refusal_beside_a_safety_frame_returns_the_policy_error_and_does_not_raise() -> None:
    """``_submit_refusal`` returns an error; the classifier it consults raises on a safety
    frame, which would escape the response listener and end the run as a timeout."""
    import json

    from gflow_cli.api.transports._mc_refusal import _submit_refusal
    from gflow_cli.errors import CONTENT_SAFETY_REASONS, ContentPolicyError

    for safety in sorted(CONTENT_SAFETY_REASONS):
        frames = [
            ["wrb.fr", "ogiZ0b", None, None, None, [7, None, [["t", [_UNUSUAL]]]]],
            ["wrb.fr", "ogiZ0b", None, None, None, [3, None, [["t", [safety]]]]],
        ]

        err = _submit_refusal(")]}'\n\n1234\n" + json.dumps(frames), ("ogiZ0b",))

        assert isinstance(err, ContentPolicyError), safety


def test_submit_refusal_maps_ip_filter_to_content_policy_with_ip_hint() -> None:
    import json

    from gflow_cli.api.transports._mc_refusal import _submit_refusal
    from gflow_cli.errors import ContentPolicyError

    reason = "PUBLIC_ERROR_IMAGE_OUTPUT_IP_FILTER"
    frames = [["wrb.fr", "ogiZ0b", None, None, None, [7, None, [["t", [reason]]]]]]
    err = _submit_refusal(")]}'\n\n1234\n" + json.dumps(frames), ("ogiZ0b",))
    assert isinstance(err, ContentPolicyError)
    assert err.resolved_next_action() == "fix_input"
    assert err.charged == "maybe"  # billing of an IP-filtered submit is unmeasured
    assert reason in err.remediation_hint
    assert "intellectual property" in err.remediation_hint.lower()


# --- non-refusal upscale failures (#1571) --------------------------------------------


@pytest.mark.parametrize(
    ("scale", "expected"),
    [
        ("1080p", {"charged": "no", "next_action": "retry"}),
        ("2K", {"charged": "no", "next_action": "retry"}),
        ("4k", {"charged": "maybe", "next_action": "reconcile"}),
        ("8k", {"charged": "maybe", "next_action": "reconcile"}),
        ("720p", {"charged": "no", "next_action": "retry"}),
        ("270p", {"charged": "no", "next_action": "retry"}),
        ("360p", {}),  # not a valid scale: exercises the unmeasured fallback
    ],
)
def test_upscale_failure_outcome(scale: str, expected: dict[str, object]) -> None:
    from gflow_cli.api.refusal import upscale_failure_outcome

    assert upscale_failure_outcome(scale) == expected


def test_upscale_cost_note_claims_no_cost_only_for_measured_scales() -> None:
    from gflow_cli.api.refusal import upscale_cost_note

    assert upscale_cost_note("1080p") == "it spends no credits"
    assert upscale_cost_note("720p") == "it spends no credits"
    assert "not been measured" in upscale_cost_note("360p")
    assert "credit balance" in upscale_cost_note("4K")
    assert "8K upscale may spend credits" in upscale_cost_note("8k")


# --- #2284: refusal hints share one phrase and never promise a 30-60 min cooldown ----


def _all_refusal_hints() -> list[tuple[str, str]]:
    from gflow_cli.api import _flow_media_edit, refusal
    from gflow_cli.api.submit_policy import VisibilitySetting

    reconcile_quota = unusual_activity_refusal(
        "x", route="batchexecute:ogiZ0b", charged="maybe", next_action="reconcile"
    )
    refusal.quota_restate_hint(reconcile_quota)

    restated = unusual_activity_refusal(
        "x", route="batchexecute:ogiZ0b", charged="no", next_action="wait"
    )
    restated.charged = "maybe"
    refusal.restate_hint(restated)

    hints: list[tuple[str, str]] = [
        (
            "unusual_activity:no:wait",
            unusual_activity_refusal(
                "x", route="batchexecute:x", charged="no", next_action="wait"
            ).remediation,
        ),
        (
            "unusual_activity:maybe:wait",
            unusual_activity_refusal(
                "x", route="batchexecute:x", charged="maybe", next_action="wait"
            ).remediation,
        ),
        (
            "unusual_activity:maybe:reconcile",
            unusual_activity_refusal(
                "x", route="batchexecute:x", charged="maybe", next_action="reconcile"
            ).remediation,
        ),
        ("quota_restate_hint", reconcile_quota.remediation),
        ("restate_hint", restated.remediation),
        (
            "upscale_refusal:1080p",
            upscale_refusal(rpcid="p0UkFb", code=7, scale="1080p").remediation,
        ),
        ("upscale_refusal:4k", upscale_refusal(rpcid="p0UkFb", code=7, scale="4k").remediation),
        ("waf_refusal_final", refusal.waf_refusal_final().remediation),
    ]
    for setting in VisibilitySetting:
        hints.append(
            (f"_image_refusal_hint:{setting.value}", _flow_media_edit._image_refusal_hint(setting))
        )
        hints.append(
            (
                f"_video_refusal_hint:{setting.value}",
                _flow_media_edit._video_refusal_hint(setting, "1080p"),
            )
        )
    return hints


def test_no_refusal_hint_promises_30_60_minute_cooldown() -> None:
    import re

    forbidden = re.compile(r"30\s*[-–]\s*60|30\s+to\s+60|\bminutes?\b", re.IGNORECASE)
    for site, hint in _all_refusal_hints():
        assert not forbidden.search(hint), f"{site} still promises fixed cooldown: {hint!r}"
        lower = hint.lower()
        assert "varies" in lower, f"{site} missing 'varies': {hint!r}"
        assert "hours" in lower, f"{site} missing 'hours': {hint!r}"
        assert "probe" in lower, f"{site} missing 'probe': {hint!r}"
        assert "docs/ACCOUNT_SAFETY.md" in hint, f"{site} missing doc pointer: {hint!r}"


def test_all_refusal_hint_sites_use_single_cooldown_guidance_phrase(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gflow_cli.api import _flow_media_edit, refusal

    phrase = getattr(refusal, "COOLDOWN_GUIDANCE", None)
    assert isinstance(phrase, str) and phrase, "refusal.COOLDOWN_GUIDANCE must be defined"
    assert getattr(_flow_media_edit, "COOLDOWN_GUIDANCE", None) is phrase
    for site, hint in _all_refusal_hints():
        assert phrase in hint, f"{site} does not include COOLDOWN_GUIDANCE: {hint!r}"

    sentinel = "SENTINEL_COOLDOWN_PHRASE"
    monkeypatch.setattr(refusal, "COOLDOWN_GUIDANCE", sentinel)
    monkeypatch.setattr(_flow_media_edit, "COOLDOWN_GUIDANCE", sentinel)
    for site, hint in _all_refusal_hints():
        assert sentinel in hint, f"{site} did not read COOLDOWN_GUIDANCE dynamically: {hint!r}"


def test_no_doc_or_skill_promises_30_60_minute_cooldown() -> None:
    import re
    from pathlib import Path

    repo = Path(__file__).resolve().parents[2]
    globs = ("README.md", "KNOWN_ISSUES.md", "skills/**/SKILL.md", "docs/*.md")
    paths = [
        p
        for g in globs
        for p in sorted(repo.glob(g))
        if not p.name.startswith("LIVE_VERIFICATION_")
    ]
    stale = re.compile(
        r"30\s*[-–]\s*60\s+minute\s+cooldown"
        r"|cool\s*down[^.\n]{0,40}30\s*[-–]\s*60"
        r"|Wait\s+30\s*[-–]\s*60\s+min"
        r"|Stop\s+for\s+30\s+to\s+60\s+minutes",
        re.IGNORECASE,
    )
    hits = [
        f"{p.relative_to(repo).as_posix()}: {m.group(0)!r}"
        for p in paths
        for m in stale.finditer(p.read_text(encoding="utf-8"))
    ]
    assert not hits, hits
