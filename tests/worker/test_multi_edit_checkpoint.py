"""The worker's verdict for a multi-clip edit that delivered nothing."""

from __future__ import annotations

import pytest

from gflow_cli.api.video import VideoResult, VideoStatus
from gflow_cli.errors import ConfigurationError
from gflow_cli.worker.daemon import _finalize_multi_edit_checkpoint


def test_the_delivery_error_names_the_clip_that_is_still_rendering() -> None:
    done = VideoResult(
        status=VideoStatus(media_id="clip-done", status="MEDIA_GENERATION_STATUS_SUCCESSFUL"),
        local_path=None,
        download_error="RuntimeError: download failed",
    )
    running = VideoResult(
        status=VideoStatus(media_id="clip-running", status="MEDIA_GENERATION_STATUS_ACTIVE"),
        local_path=None,
    )
    result = VideoResult(status=done.status, local_path=None, variants=(done, running))

    with pytest.raises(ConfigurationError) as raised:
        _finalize_multi_edit_checkpoint(result, None, set(), claimant="c", project_id="p")

    assert "still rendering and possibly billed: clip-running" in raised.value.detail
    assert raised.value.completed_media_ids == ["clip-done"]
