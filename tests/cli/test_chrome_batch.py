"""Assignment, credit accounting, and duplicate protection for Chrome batches."""

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from click.testing import CliRunner

from gflow_cli.chrome_batch_guard import CreditLimitError, read_credit_quote
from gflow_cli.chrome_batch_jobs import ImageJob, marker, record_submit, recorded_quote
from gflow_cli.cli_chrome_batch import Budget, SceneGuard, Tab, chrome_batch, dispatch, next_wave


def scene(directory: Path, name: str, cap: int = 10) -> ImageJob:
    return ImageJob(
        type="image", output=directory / f"{name}.png", prompt="Draw a cat", max_credits=cap
    )


def tab(page: int, account: str, balance: int = 20, url: str = "") -> Tab:
    return Tab(page, url or f"project-{page}", account, balance)


def test_one_active_scene_per_account_and_project(tmp_path: Path) -> None:
    jobs = [scene(tmp_path, name) for name in ("a", "b", "c")]
    tabs = [tab(1, "one"), tab(2, "one"), tab(3, "two", url="project-1"), tab(4, "two")]
    assert next_wave(jobs, tabs, {}, {"one": 20, "two": 20}) == [
        (jobs[0], tabs[0]),
        (jobs[1], tabs[3]),
    ]


def test_credit_quote_prefers_link_over_duplicate_accessibility_text() -> None:
    assert (
        read_credit_quote(
            [{"role": "link", "name": "0 credits"}, {"role": "StaticText", "name": "0 credits"}]
        )
        == 0
    )
    with pytest.raises(ValueError, match="ambiguous"):
        read_credit_quote([{"role": "link", "name": "10 credits"}] * 2)


@pytest.mark.asyncio
async def test_credit_refusals_move_scene_to_different_account(tmp_path: Path) -> None:
    job = scene(tmp_path, "move")
    attempts = []

    async def render(candidate, slot, guard, downloads, timeout):
        attempts.append(slot.page_id)
        if slot.account == "one":
            raise CreditLimitError("Account insufficient for current model.")
        guard.submit(5)

    tabs = [tab(1, "one"), tab(2, "one"), tab(3, "two", balance=10)]
    budget = Budget(10)
    with patch("gflow_cli.cli_chrome_batch.render", render):
        assert await dispatch([job], tabs, budget, tmp_path, 5)
    assert attempts == [1, 3]
    assert budget.remaining == 5
    assert recorded_quote(job.output) == 5


@pytest.mark.asyncio
async def test_different_accounts_concurrent_and_batch_never_exceeds_cap(tmp_path: Path) -> None:
    jobs = [scene(tmp_path, name) for name in ("a", "b")]
    both_started = asyncio.Event()
    entered = []

    async def render(job, slot, guard, downloads, timeout):
        entered.append(slot.account)
        if len(entered) == 2:
            both_started.set()
        await asyncio.wait_for(both_started.wait(), 1)
        guard.submit(7)

    budget = Budget(10)
    with patch("gflow_cli.cli_chrome_batch.render", render):
        result = await dispatch(jobs, [tab(1, "one"), tab(2, "two")], budget, tmp_path, 5)
    assert not result
    assert set(entered[:2]) == {"one", "two"}
    assert budget.remaining == 3
    assert sum(recorded_quote(job.output) or 0 for job in jobs) == 7


@pytest.mark.asyncio
async def test_account_balance_not_refunded_when_remote_balance_lags(tmp_path: Path) -> None:
    job = scene(tmp_path, "balance")
    slot = tab(2, "owner@example.com", balance=5)
    balances = {slot.account: 5}
    guard = SceneGuard(job, slot, Budget(100), asyncio.Lock(), balances)
    guard.submit(5)
    with patch(
        "gflow_cli.cli_chrome_batch.read_account_balance",
        new=AsyncMock(return_value=("OWNER@example.com", 5)),
    ):
        await guard.refresh(object())
    assert balances[slot.account] == 0
    with pytest.raises(CreditLimitError, match="visible balance"):
        guard.check(1)
    with pytest.raises(CreditLimitError, match="scene cap"):
        guard.check(100)


@pytest.mark.asyncio
async def test_ambiguous_submission_does_not_retry_other_tab(tmp_path: Path) -> None:
    job = scene(tmp_path, "uncertain")

    async def render(job, slot, guard, downloads, timeout):
        assert slot.page_id == 1
        guard.submit(5)
        raise TimeoutError("Flow did not answer the click")

    with patch("gflow_cli.cli_chrome_batch.render", render):
        assert not await dispatch([job], [tab(1, "one"), tab(2, "two")], Budget(10), tmp_path, 5)
    assert recorded_quote(job.output) == 5
    with pytest.raises(FileExistsError):
        record_submit(job.output, 5, "another-project")


def write_manifest(path: Path, *jobs: ImageJob) -> None:
    path.write_text(json.dumps({"jobs": [job.model_dump(mode="json") for job in jobs]}))


def test_dry_run_never_dispatches_and_deducts_existing_record(tmp_path: Path) -> None:
    old, pending = (scene(tmp_path, name) for name in ("uncertain", "pending"))
    manifest = tmp_path / "scenes.json"
    write_manifest(manifest, old, pending)
    record_submit(old.output, 8, "existing")
    with (
        patch("gflow_cli.cli_chrome_batch.discover_tabs", AsyncMock(return_value=[tab(1, "one")])),
        patch("gflow_cli.cli_chrome_batch.dispatch", AsyncMock()) as run,
        patch("gflow_cli.cli_chrome_batch.session_is_active", return_value=True),
    ):
        result = CliRunner().invoke(
            chrome_batch, [str(manifest), "--dry-run", "--max-credits", "18"]
        )
    assert result.exit_code == 0, result.output
    assert "previously submitted" in result.output
    assert "Wave 1: pending.png -> tab 1" in result.output
    run.assert_not_called()
    assert not marker(pending.output).exists()


def test_existing_output_skipped_before_opening_chrome(tmp_path: Path) -> None:
    job = scene(tmp_path, "done")
    job.output.touch()
    manifest = tmp_path / "scenes.json"
    write_manifest(manifest, job)
    with patch("gflow_cli.cli_chrome_batch.run_batch", new_callable=AsyncMock) as batch:
        result = CliRunner().invoke(
            chrome_batch, [str(manifest), "--dry-run", "--max-credits", "0"]
        )
    assert result.exit_code == 0, result.output
    assert "output exists" in result.output
    batch.assert_not_called()


@pytest.mark.asyncio
async def test_copy_failure_never_publishes_partial_scene(tmp_path: Path) -> None:
    from io import BytesIO

    from gflow_cli.cli_chrome_i2v import publish_download

    output = tmp_path / "output.mp4"

    def broken_copy(source, destination):
        destination.write(b"incomplete")
        raise OSError("disk full")

    with (
        patch("gflow_cli.cli_chrome_i2v.shutil.copyfileobj", broken_copy),
        pytest.raises(OSError, match="disk full"),
    ):
        publish_download(BytesIO(b"complete"), output)
    assert not list(tmp_path.iterdir())
