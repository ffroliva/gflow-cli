"""The browser visibility the e2e matrix asks for, read from the outer environment.

The direct e2e files pass it on to the CLI subprocess or the MCP tool, so a run with
``GFLOW_CLI_BROWSER_VISIBILITY=headed`` exercises the headed launch instead of repeating the
headless one. Unset, it is ``auto``.
"""

from __future__ import annotations

import os

#: Read at import, before any fixture clears the variable for the code under test.
OUTER_VISIBILITY = os.environ.get("GFLOW_CLI_BROWSER_VISIBILITY") or "auto"
OUTER_KILL_SWITCH = os.environ.get("GFLOW_CLI_TRANSPORT", "").strip() == "ui_automation"


def expected_visibility() -> str:
    """The visibility a measured shape or surface reports under the outer environment.

    An explicit setting wins; under ``auto`` the kill switch (``ui_automation``) is headed.
    """
    if OUTER_VISIBILITY in ("headed", "headless"):
        return OUTER_VISIBILITY
    return "headed" if OUTER_KILL_SWITCH else "headless"
