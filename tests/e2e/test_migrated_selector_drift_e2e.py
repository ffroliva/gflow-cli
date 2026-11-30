"""Nightly selector-drift check on flow.google.com, run by the canary (#1083).

The GitHub ``selector-probe`` workflow loaded the labs.google editor with one NextAuth
cookie; labs answers 308 to flow.google.com for every account we hold, so it exited 2
("no recognizable editor") every night from 2026-08-21 and watched nothing. This test
grades the registry's ``migrated_editor`` surface against a real profile instead, with
the probe's own ``resolve`` and report, so a moved selector fails a ``$0`` canary tier
with the selector's key in the report.

It also opens the video model picker once and grades its entries by label (#622),
then closes it with Escape, clicking no model. To read the picker it briefly switches
a pane in Image mode to Video and restores it; the settings label (model, aspect,
count) is compared before and after on every path, so a failed restore fails the test
as ``migrated.model_menu.restore``, apart from an unreadable picker
(``migrated.model_menu.picker``, which leaves entries not evaluated) or a final close
failure after a good read (``migrated.model_menu.close``). All outcomes are graded after
the selector report is printed.

Never submits and clicks no model; the only change is that brief mode switch, restored
before the pane closes: ``e2e_auth`` (zero credits). Needs
``GFLOW_CLI_E2E_PROFILE`` and a project id in ``GFLOW_CLI_E2E_PROJECT`` (or
``GFLOW_CLI_PROJECT``).
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path

import pytest

from gflow_cli.api.client import FlowApiClient
from gflow_cli.api.submit_policy import BrowserVisibility
from gflow_cli.api.transports.migrated_composer import MigratedComposer
from gflow_cli.config import UiMode
from gflow_cli.flow_selectors import registry
from gflow_cli.flow_selectors.grading import grade_menu
from scripts.probe.run_probe import check_video_model_menu, render_report, resolve

pytestmark = [pytest.mark.e2e, pytest.mark.e2e_auth]


async def test_every_migrated_editor_selector_resolves(e2e_profile_dir: Path) -> None:
    project = (
        os.environ.get("GFLOW_CLI_E2E_PROJECT", "") or os.environ.get("GFLOW_CLI_PROJECT", "")
    ).strip()
    if not project:
        pytest.skip("set GFLOW_CLI_E2E_PROJECT to a project this profile owns")
    async with FlowApiClient(
        profile_dir=e2e_profile_dir, visibility=BrowserVisibility.HEADED
    ) as client:
        page = client._page  # noqa: SLF001 - the probe reads the live page, like run_probe
        assert page is not None
        kind = await MigratedComposer().ensure_editor(page, project)
        mode = UiMode.AGENTIC if kind == "agent_only" else UiMode.CLASSIC
        outcomes = await resolve(page, registry.for_surface("migrated_editor"), mode)
        # Printed before the picker is touched, so the per-key grades survive any failure.
        print(render_report(outcomes))  # the canary's JUnit keeps it; no selectors
        offered: list[str] | None = None  # None: this arm renders no picker
        # #622: the agent-only composer has no model picker, so it is not opened there.
        if kind != "agent_only":
            offered, failures = await check_video_model_menu(page)
            outcomes += failures

    outcomes += grade_menu(
        offered,
        registry.VIDEO_MODEL_MENU,
        optional=registry.video_model_menu_optional(datetime.now(UTC).date()),
        repeatable=registry.VIDEO_MODEL_MENU_REPEATABLE,
    )
    report = render_report(outcomes)
    print(report)
    print(f"model menu offered: {offered}")  # product names, for a DRIFT row's diagnosis
    assert not [o for o in outcomes if o.is_failure], report
