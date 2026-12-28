"""Real-host log regression for signed media links (#2276).

Each child uses the existing download hook to make a real Google transfer fail. The
worker case patches only its generation boundary to download an already-owned clip.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.e2e._download_failure_hook import SecretReceiver, install_sitecustomize
from tests.e2e._redacted_env import RedactedEnv
from tests.e2e.test_image_download_real_host_failure_e2e import _prepare_clip

pytestmark = [pytest.mark.e2e, pytest.mark.e2e_data]
_TIMEOUT_S = 300


_CHILD = r"""
import asyncio, json, os, sqlite3, sys
from pathlib import Path
import structlog
from gflow_cli import observability
from gflow_cli.api.client import FlowApiClient
from gflow_cli.api.transports import migrated_recover
from gflow_cli.config import LogFormat, LogLevel
from gflow_cli.errors import MediaDownloadError
from gflow_cli.observability import configure_logging
from gflow_cli.services.media_recovery import _require_video_project, resolve_asset
from gflow_cli.worker.daemon import FlowWorker

kind, control = sys.argv[1:]
media_id = os.environ["GFLOW_E2E_MEDIA_ID"]
project_id = os.environ["GFLOW_CLI_E2E_PROJECT"]
profile_name = os.environ["GFLOW_CLI_PROFILE"]
profile_dir = Path(os.environ["GFLOW_E2E_PROFILE_DIR"])
db_path = Path(os.environ["GFLOW_E2E_DB"])
out_path = Path(os.environ["GFLOW_E2E_OUT"])

async def legacy_get(page, url, **kwargs):
    from gflow_cli.api._engine import retryable_engine_errors
    try:
        return await page.request.get(url, timeout=kwargs.get("timeout", 180000),
            max_redirects=kwargs["max_redirects"], max_retries=2)
    except retryable_engine_errors() as exc:
        raise MediaDownloadError(media_id=kwargs["media_id"],
            detail=f"the signed media URL for {kwargs['media_id']} dropped the connection",
            remediation_hint=kwargs["remediation"], route=kwargs["route"],
            retryable=kwargs.get("retryable")) from exc

async def main():
    configure_logging(LogFormat.JSON, LogLevel.INFO)  # as the CLI does: the log is stderr
    # Without the last-step scrub, which would hide a call site that leaks: both controls
    # measure the call site.
    structlog.configure(processors=[
        p for p in structlog.get_config()["processors"] if p is not observability._scrub_event])
    if control == "positive":
        migrated_recover.get_signed_media = legacy_get
    if kind == "worker":
        clip_project = _require_video_project(
            resolve_asset(media_id, profile=profile_name, route="e2e"), route="e2e", command="e2e")
        worker = FlowWorker(profile_name, str(db_path))
        try:
            worker.db.conn.execute(
                "INSERT INTO profiles(name, profile_dir, first_seen_at) VALUES (?, ?, ?)",
                (profile_name, str(profile_dir), "2026-01-01T00:00:00Z"))
            task_id = "signed-log-2276"
            worker.repo.enqueue_task(task_id, profile_name, "t2v",
                {"prompt":"unused", "project_id":project_id, "transport":"ui_automation"})
            async def patched_generate_video(self, **kwargs):
                return await migrated_recover.recover_clip(self.page, project_id=clip_project,
                    media_id=media_id, out_dir=out_path.parent)
            async def forbidden(*args, **kwargs):
                raise AssertionError("unexpected generation route reached")
            FlowApiClient.generate_video = patched_generate_video
            FlowApiClient.generate_image = forbidden
            FlowApiClient.generate_images_batch = forbidden
            with worker.repo.hold_task(task_id, "worker:e2e") as claimed:
                if claimed is None: raise AssertionError("queued task was not claimed")
                await worker.process_task(claimed)
            row = worker.repo.get_task(task_id)
        finally:
            worker.close()  # moves the write-ahead log into the file scanned below
        stored = db_path.read_bytes().decode("latin1")
        assert task_id in stored, "the scan does not see the task"
        print(json.dumps({"status": row.status if row else None, "db": stored}))
    else:
        async with FlowApiClient(profile_dir=profile_dir, out_dir=out_path.parent) as client:
            if control == "positive":
                import gflow_cli.api._flow_characters as chars
                import gflow_cli.api._flow_generation as generation
                generation.retryable_engine_errors = lambda: ()  # leave the engine error as it is
                real_warning = chars.logger.warning
                class LegacyLogger:
                    def __getattr__(self, name):
                        return getattr(real_logger, name)
                    def warning(self, event, **fields):
                        real_warning(event, **fields, exc_info=True)
                real_logger, chars.logger = chars.logger, LegacyLogger()
            await client._download_character_slot_image(project_id=project_id,
                entity_id="e2e-existing-character", slot=0, media_id=media_id)

asyncio.run(main())
"""


def _child_env(
    e2e_env: RedactedEnv,
    tmp_path: Path,
    *,
    mode: str,
    side: Path,
    receiver: SecretReceiver,
    media_id: str,
    profile_dir: Path,
) -> RedactedEnv:
    hook_dir = tmp_path / f"hook_{mode}"
    install_sitecustomize(hook_dir)
    pythonpath = e2e_env.get("PYTHONPATH", "")
    return e2e_env | {
        "PYTHONPATH": os.pathsep.join([str(hook_dir), *([pythonpath] if pythonpath else [])]),
        "GFLOW_E2E_DOWNLOAD_HOOK_MODE": "lost_connection",
        "GFLOW_E2E_DOWNLOAD_HOOK_SIDE": str(side),
        "GFLOW_E2E_DOWNLOAD_HOOK_PORT": str(receiver.port),
        "GFLOW_E2E_MEDIA_ID": media_id,
        "GFLOW_E2E_PROFILE_DIR": str(profile_dir),
        "GFLOW_E2E_DB": str(tmp_path / f"worker_{mode}.sqlite3"),
        "GFLOW_E2E_OUT": str(tmp_path / f"existing_{mode}.mp4"),
        "GFLOW_CLI_LOG_FORMAT": "json",
        "GFLOW_CLI_LOG_LEVEL": "INFO",
        "GFLOW_CLI_INCIDENT_CAPTURE": "0",
        "GFLOW_CLI_TELEMETRY": "0",
        "GFLOW_CLI_UPDATE_CHECK": "0",
    }


def _run_child(
    kind: str,
    control: str,
    media_id: str,
    e2e_env: RedactedEnv,
    profile_dir: Path,
    tmp_path: Path,
) -> None:
    side = tmp_path / f"hook_{kind}_{control}.json"
    script = tmp_path / f"child_{kind}_{control}.py"
    script.write_text(_CHILD, encoding="utf-8")
    stdout = stderr = ""
    with SecretReceiver() as receiver:
        env = _child_env(
            e2e_env,
            tmp_path,
            mode=f"{kind}_{control}",
            side=side,
            receiver=receiver,
            media_id=media_id,
            profile_dir=profile_dir,
        )
        proc = subprocess.run(
            [sys.executable, str(script), kind, control],
            capture_output=True,
            text=True,
            check=False,
            env=env,
            timeout=_TIMEOUT_S,
        )
        stdout, stderr = proc.stdout or "", proc.stderr or ""
        side_data = json.loads(side.read_text(encoding="utf-8")) if side.is_file() else {}
        fired = side_data.get("fired") is True
        quoted = side_data.get("engine_quoted_signature") is True
        finished = proc.returncode == 0  # a bool: a failed assert must not print the output
        assert finished, "child process did not complete"
        assert fired and receiver.has_secret, "real download hook did not capture a signature"
        assert quoted, "engine error did not quote the signed URL"
        logged = receiver.in_text(stdout + stderr)
        if control == "positive":
            assert logged, "pre-fix positive control did not expose the signed link"
        else:
            assert not logged, "signed link appeared in child output"
            event = {
                "worker": "Task execution failed",
                "character": "character.result_read_back_download_failed",
            }[kind]
            event_logged, typed = event in stderr, "MediaDownloadError" in stderr
            assert event_logged, "expected production failure event was not logged"
            assert typed or kind == "character", "typed worker error was not logged"


def test_worker_log_does_not_expose_signed_clip_link(
    e2e_env: RedactedEnv, e2e_profile_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if not e2e_env.get("GFLOW_CLI_E2E_PROJECT", "").strip():
        pytest.skip("set GFLOW_CLI_E2E_PROJECT to an existing Flow project")
    media_id = _prepare_clip(e2e_env, e2e_profile_dir, monkeypatch)
    _run_child("worker", "fixed", media_id, e2e_env, e2e_profile_dir, tmp_path)
    _run_child("worker", "positive", media_id, e2e_env, e2e_profile_dir, tmp_path)


def test_character_download_log_does_not_expose_signed_link(
    e2e_env: RedactedEnv, e2e_profile_dir: Path, tmp_path: Path
) -> None:
    media_id = e2e_env.get("GFLOW_CLI_E2E_CHARACTER_MEDIA_ID", "").strip()
    if not media_id:
        pytest.skip("set GFLOW_CLI_E2E_CHARACTER_MEDIA_ID to an existing character image id")
    if not e2e_env.get("GFLOW_CLI_E2E_PROJECT", "").strip():
        pytest.skip("set GFLOW_CLI_E2E_PROJECT to the character's existing project")
    _run_child("character", "fixed", media_id, e2e_env, e2e_profile_dir, tmp_path)
    _run_child("character", "positive", media_id, e2e_env, e2e_profile_dir, tmp_path)
