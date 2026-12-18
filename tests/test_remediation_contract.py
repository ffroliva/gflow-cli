"""Compatibility of problem remediation members."""

import pytest

from gflow_cli.errors import GFlowError


def test_problem_members_and_deprecated_property():
    error = GFlowError(remediation="Try again")
    assert error.remediation == "Try again"
    with pytest.warns(DeprecationWarning):
        assert error.remediation_hint == "Try again"
    problem = error.to_problem_details()
    assert problem["remediation"] == problem["remediation_hint"] == "Try again"


def test_legacy_constructor():
    assert GFlowError(remediation_hint="Legacy").remediation == "Legacy"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ('{"remediation_hint": "old"}', "old"),
        ('{"remediation": "new", "remediation_hint": "old"}', "new"),
        ('{"remediation": "", "remediation_hint": "old"}', "old"),
    ],
)
def test_stored_error_aliases(raw, expected):
    from gflow_cli.worker.queue import _read_error

    error = _read_error(raw)
    assert error is not None
    assert error["remediation"] == error["remediation_hint"] == expected


def test_cli_and_mcp_error_payloads():
    from gflow_cli.json_output import error_payload
    from gflow_cli.mcp.tools import _gflow_error_dict

    error = GFlowError(remediation="Try again")
    for problem in (error_payload(error)["error"], _gflow_error_dict(error)):
        assert problem["remediation"] == problem["remediation_hint"] == "Try again"


def test_rendering_an_error_does_not_trip_the_deprecation():
    """gflow's own readers use ``remediation``: only a caller of the alias is warned."""
    import warnings

    from gflow_cli._cli_helpers import _handle_gflow_error
    from gflow_cli.errors import ModelQuotaReachedError
    from gflow_cli.mcp.tools import _format_mcp_error

    for error in (GFlowError(remediation="Try again"), ModelQuotaReachedError("quota")):
        with warnings.catch_warnings():
            warnings.simplefilter("error", DeprecationWarning)
            assert "Remediation:" in _format_mcp_error(error)
            _handle_gflow_error(error, cli_command="test", stderr=True)
