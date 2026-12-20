"""#2140: the problem envelope carries `remediation` and the deprecated `remediation_hint`."""

from __future__ import annotations

import json

from gflow_cli._errors.base import stored_remediation
from gflow_cli.errors import AuthExpiredError, ConfigurationError, ModelQuotaReachedError
from gflow_cli.json_output import error_payload


def test_problem_details_carry_both_members_with_equal_values() -> None:
    problem = ConfigurationError("bad", remediation_hint="Fix the config.").to_problem_details()
    assert problem["remediation"] == problem["remediation_hint"] == "Fix the config."


def test_default_remediation_is_emitted_under_both_names() -> None:
    problem = AuthExpiredError("expired").to_problem_details()
    assert problem["remediation"]
    assert problem["remediation"] == problem["remediation_hint"]


def test_remediation_attribute_reads_and_writes_the_hint() -> None:
    exc = ConfigurationError("bad")
    exc.remediation = "Do this."
    assert exc.remediation_hint == "Do this."
    exc.remediation_hint = "Then that."
    assert exc.remediation == "Then that."


def test_quota_error_keeps_its_computed_hint_under_both_names() -> None:
    exc = ModelQuotaReachedError("limit")
    problem = exc.to_problem_details()
    assert problem["remediation"] == problem["remediation_hint"] == exc.remediation_hint


def test_json_error_payload_has_both_members() -> None:
    payload = error_payload(ConfigurationError("bad", remediation_hint="Fix it."))
    assert payload["error"]["remediation"] == payload["error"]["remediation_hint"] == "Fix it."


def test_stored_error_written_before_the_change_still_returns_its_hint() -> None:
    old_row = json.loads('{"type": "t", "title": "x", "remediation_hint": "old hint"}')
    assert stored_remediation(old_row) == "old hint"
    assert stored_remediation({"remediation": "new", "remediation_hint": "old"}) == "new"
    assert stored_remediation(None) == ""
    assert stored_remediation({}) == ""
