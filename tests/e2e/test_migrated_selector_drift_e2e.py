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
count) is checked before and after, so the selection is unchanged. A picker that
cannot be read is graded as drift, after the selector report has been printed.

Never submits and selects nothing: ``e2e_auth`` (zero credits). Needs
``GFLOW_CLI_E2E_PROFILE`` and a project id in ``GFLOW_CLI_E2E_PROJECT`` (or
``GFLOW_CLI_PROJECT``).
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path

import pytest
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from gflow_cli.api.client import FlowApiClient
from gflow_cli.api.submit_policy import BrowserVisibility
from gflow_cli.api.transports.migrated_composer import MigratedComposer
from gflow_cli.config import UiMode
from gflow_cli.errors import UiSelectorDriftError
from gflow_cli.flow_selectors import registry
from gflow_cli.flow_selectors.grading import Grade, Outcome, grade_menu
from scripts.probe.run_probe import read_video_model_menu, render_report, resolve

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
        menu: tuple[list[str], str, str] | None = None
        offered: list[str] | None = None  # None: this arm renders no picker
        # #622: the agent-only composer has no model picker, so it is not opened there.
        if kind != "agent_only":
            try:
                menu = await read_video_model_menu(page)
                offered = menu[0]
            except (PlaywrightTimeoutError, UiSelectorDriftError) as exc:
                # A picker that cannot be read is drift: graded, not a bare traceback.
                print(f"model picker read failed: {type(exc).__name__}: {exc}")
                outcomes.append(Outcome("migrated.model_menu.picker", Grade.MISS, None))
                offered = []

    outcomes += grade_menu(
        offered,
        registry.VIDEO_MODEL_MENU,
        optional=registry.video_model_menu_optional(datetime.now(UTC).date()),
    )
    report = render_report(outcomes)
    print(report)
    # Product names and the settings label, for a DRIFT row's diagnosis.
    print(f"model menu offered: {offered}; settings label: {menu[1] if menu else None!r}")
    if menu is not None:
        _, before, after = menu
        assert before == after, f"the saved settings changed from {before!r} to {after!r}"
    assert not [o for o in outcomes if o.is_failure], report
