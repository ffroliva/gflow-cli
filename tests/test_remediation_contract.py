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


def test_a_task_stored_before_the_rename_reaches_mcp_with_both_members(tmp_path):
    """A failed row written with only ``remediation_hint`` is read through the MCP task reply."""
    import json

    from gflow_cli.data.store import DataStore
    from gflow_cli.mcp.tools import task_payload
    from gflow_cli.worker.queue import QueueRepository

    db = tmp_path / "q.db"
    with DataStore.open(db) as store:
        store.conn.execute(
            "INSERT OR IGNORE INTO profiles (name, first_seen_at) VALUES ('p', CURRENT_TIMESTAMP)"
        )
        QueueRepository(store).enqueue_task(
            task_id="t1", profile_name="p", task_type="t2i", payload={}
        )
        stored = {"type": "about:blank", "title": "Failed", "remediation_hint": "Re-run later"}
        store.conn.execute(
            "UPDATE generation_queue SET status = 'failed', error_json = ? WHERE task_id = 't1'",
            (json.dumps(stored),),
        )
        store.conn.commit()
    error = task_payload("p", "t1", db)["error"]
    assert error["remediation"] == error["remediation_hint"] == "Re-run later"


def test_quota_default_hint_follows_either_member():
    """ModelQuotaReachedError keeps its state-derived default until either name is set."""
    import warnings

    from gflow_cli.errors import ModelQuotaReachedError

    error = ModelQuotaReachedError("quota")
    default = error.remediation
    assert default
    problem = error.to_problem_details()
    assert problem["remediation"] == problem["remediation_hint"] == default
    error.remediation = "Use another model"
    assert error.to_problem_details()["remediation_hint"] == "Use another model"
    legacy = ModelQuotaReachedError("quota")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        legacy.remediation_hint = "Wait for the reset"
    assert legacy.remediation == "Wait for the reset"


def test_rename_interruption_reads_remediation_without_warning():
    """A selector drift during the post-create rename keeps its own hint and warns nothing."""
    import warnings

    from gflow_cli.api.transports.migrated_composer import (
        _post_create_rename_reconcile,  # pyright: ignore[reportPrivateUsage]
    )
    from gflow_cli.errors import UiSelectorDriftError

    drift = UiSelectorDriftError("title input missing", remediation="Open the rail first.")
    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        wrapped = _post_create_rename_reconcile("p1", drift)
    expected = "Reuse the existing project with --project p1. Open the rail first."
    assert wrapped.remediation == expected


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        ({"remediation": "Wait before retrying"}, "Wait before retrying"),
        ({"remediation_hint": "Use the fallback"}, "Use the fallback"),
        ({"remediation_hint": "old", "remediation": "new"}, "new"),
    ],
)
def test_legacy_flow_api_constructor_forwards_remediation(kwargs, expected):
    """``FlowApiError(status, body, ...)`` pops its keywords one by one, ``remediation`` too."""
    from gflow_cli.errors import FlowApiError

    error = FlowApiError(429, "refused", **kwargs)
    problem = error.to_problem_details()
    assert (error.remediation, problem["remediation"], problem["remediation_hint"]) == (
        expected,
        expected,
        expected,
    )


def test_a_failed_credits_row_carries_both_members():
    from types import SimpleNamespace

    from gflow_cli.services.credits import _failure

    meta = SimpleNamespace(name="p", is_default=True, google_account=None)
    row = _failure(meta, GFlowError(remediation="Sign in again"))
    assert row["remediation"] == row["remediation_hint"] == "Sign in again"
