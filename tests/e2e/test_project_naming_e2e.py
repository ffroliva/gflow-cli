"""Live E2E test for FlowApiClient project creation and renaming (#381).

Opt-in: ``-m e2e_auth`` with ``GFLOW_CLI_E2E_PROFILE`` set. Costs 0 Flow credits.

Covers:
1. Prompt slugging via ``slugify_project_name`` (also unit-tested in ``tests/cli/test_helpers.py``).
2. Live ``FlowApiClient.create_project`` and ``FlowApiClient.rename_project`` returning
   ``ProjectInfo`` with the created and renamed titles against Google Flow.

Offline ``gflow project`` CLI and local catalog dual-side tests live in
``tests/test_cli_project.py``.
"""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest

from gflow_cli._cli_helpers import slugify_project_name
from gflow_cli.api.client import FlowApiClient

pytestmark = [pytest.mark.e2e, pytest.mark.e2e_auth]


def test_slugify_project_name_e2e() -> None:
    """Verify prompt slugging produces clean, safe titles for Google Flow."""
    slug = slugify_project_name("A verdant plant shop story scene 015", prefix="gflow-t2i")
    assert slug == "a-verdant-plant-shop-story-scene-015"
    assert len(slug) <= 40

    fallback = slugify_project_name("", prefix="gflow-t2i")
    assert fallback == "gflow-t2i-project"


async def test_project_creation_and_rename_live_browser_e2e(
    e2e_profile_dir: Path,
) -> None:
    """Live E2E test driving FlowApiClient create_project and rename_project against Flow.

    Uses ``e2e_profile_dir``, which calls ``pytest.skip`` with a reason when
    ``GFLOW_CLI_E2E_PROFILE`` is unset or absent, and asserts the ``ProjectInfo``
    returned by ``FlowApiClient`` (the client API does not write to the local catalog).
    """
    initial_title = f"Live Browser Project {uuid.uuid4().hex[:6]}"
    renamed_title = f"Renamed Live Browser {uuid.uuid4().hex[:6]}"

    async with FlowApiClient(profile_dir=e2e_profile_dir) as client:
        # 1. Create project via live Flow transport
        proj_info = await client.create_project(title=initial_title)
        assert proj_info.project_id
        assert proj_info.title == initial_title

        # 2. Rename project via live Flow transport and assert the returned ProjectInfo
        renamed_info = await client.rename_project(proj_info.project_id, renamed_title)
        assert renamed_info.project_id == proj_info.project_id
        assert renamed_info.title == renamed_title
