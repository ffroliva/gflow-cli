"""Schedule Flow image and video scenes across signed-in Chrome tabs."""

from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import click
from platformdirs import user_runtime_path

from gflow_cli._cli_helpers import spends_credits
from gflow_cli.chrome_batch_guard import CreditLimitError
from gflow_cli.chrome_batch_jobs import ImageJob, Job, load_jobs, record_submit, recorded_quote
from gflow_cli.chrome_devtools_mcp import (
    chrome_session,
    persistent_chrome_session,
    run_chrome,
    session_is_active,
)
from gflow_cli.cli_chrome_accounts import flow_project_pages, read_account_balance
from gflow_cli.cli_chrome_i2v import FlowPage, run_workflow
from gflow_cli.cli_chrome_image import run_image

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Generator


@dataclass(frozen=True)
class Tab:
    page_id: int
    url: str
    account: str
    credits: int


@dataclass
class Budget:
    remaining: int


@dataclass
class SceneGuard:
    job: Job
    tab: Tab
    budget: Budget
    download_lock: asyncio.Lock
    balances: dict[str, int]

    async def refresh(self, page: FlowPage) -> None:
        account, live_balance = await read_account_balance(page)
        if account.casefold() != self.tab.account:
            raise ValueError("The Flow account changed before this scene.")
        # A visible balance can lag a submitted job. Never restore credits
        # already reserved on this account during this batch run.
        self.balances[account.casefold()] = min(self.balances[self.tab.account], live_balance)

    def check(self, quote: int) -> None:
        if quote > self.job.max_credits:
            raise CreditLimitError(f"Quote {quote} exceeds the scene cap {self.job.max_credits}.")
        if quote > self.balances[self.tab.account]:
            raise CreditLimitError(f"Quote {quote} exceeds this account's visible balance.")
        if quote > self.budget.remaining:
            raise CreditLimitError(f"Quote {quote} exceeds the remaining batch budget.")

    def submit(self, quote: int) -> None:
        self.check(quote)
        record_submit(self.job.output, quote, self.tab.url)
        self.budget.remaining -= quote
        self.balances[self.tab.account] -= quote


async def discover_tabs() -> list[Tab]:
    tabs: list[Tab] = []
    async with chrome_session() as session:
        for page_id, url in await flow_project_pages(session):
            try:
                async with asyncio.timeout(8):
                    account, credits = await read_account_balance(FlowPage(session, page_id, url))
            except (ValueError, KeyError, TimeoutError):
                continue
            tabs.append(Tab(page_id, url, account.casefold(), credits))
    return tabs


def account_balances(tabs: list[Tab]) -> dict[str, int]:
    balances: dict[str, int] = {}
    for tab in tabs:
        balances[tab.account] = min(balances.get(tab.account, tab.credits), tab.credits)
    return balances


def next_wave(
    jobs: list[Job], tabs: list[Tab], tried: dict[Path, set[str]], balances: dict[str, int]
) -> list[tuple[Job, Tab]]:
    assigned: list[tuple[Job, Tab]] = []
    accounts: set[str] = set()
    projects: set[str] = set()
    ordered = sorted(tabs, key=lambda tab: (-balances[tab.account], tab.page_id))
    for job in jobs:
        eligible = (
            tab
            for tab in ordered
            if tab.account not in accounts
            and tab.url not in projects
            and tab.account not in tried.get(job.output, ())
        )
        tab = next(eligible, None)
        if tab is not None:
            assigned.append((job, tab))
            accounts.add(tab.account)
            projects.add(tab.url)
    return assigned


def preview(jobs: list[Job], tabs: list[Tab], total: int) -> bool:
    balances = account_balances(tabs)
    pending = jobs.copy()
    wave = 0
    while pending:
        wave += 1
        assigned = next_wave(
            pending,
            tabs,
            {
                job.output: {
                    tab.account
                    for tab in tabs
                    if min(total, balances[tab.account]) < job.max_credits
                }
                for job in pending
            },
            balances,
        )
        if not assigned:
            for job in pending:
                click.echo(f"Unassigned {job.output.name}: cannot reserve its cap on an open tab.")
            return False
        for job, tab in assigned:
            if total < job.max_credits:
                continue
            click.echo(
                f"Wave {wave}: {job.output.name} -> tab {tab.page_id} ({tab.url}), "
                f"up to {job.max_credits} credits"
            )
            pending.remove(job)
            total -= job.max_credits
            balances[tab.account] -= job.max_credits
    return True


async def render(job: Job, tab: Tab, guard: SceneGuard, downloads: Path, timeout: float) -> None:
    if isinstance(job, ImageJob):
        await run_image(
            tab.url,
            tab.page_id,
            tab.account,
            check=False,
            prompt=job.prompt,
            downloads=downloads,
            output=job.output,
            timeout=timeout,
            references=job.refs,
            guard=guard,
        )
    else:
        await run_workflow(
            tab.url,
            tab.page_id,
            tab.account,
            check=False,
            frame=job.frame,
            prompt=job.prompt,
            downloads=downloads,
            output=job.output,
            timeout=timeout,
            model_label=job.model,
            aspect_label=job.aspect,
            max_credits=job.max_credits,
            guard=guard,
        )


async def render_wave(
    wave: list[tuple[Job, Tab]],
    budget: Budget,
    balances: dict[str, int],
    download_lock: asyncio.Lock,
    downloads: Path,
    timeout: float,
) -> list[None | BaseException]:
    return await asyncio.gather(
        *(
            render(
                job, tab, SceneGuard(job, tab, budget, download_lock, balances), downloads, timeout
            )
            for job, tab in wave
        ),
        return_exceptions=True,
    )


async def dispatch(
    jobs: list[Job], tabs: list[Tab], budget: Budget, downloads: Path, timeout: float
) -> bool:
    balances = account_balances(tabs)
    download_lock = asyncio.Lock()
    pending = jobs.copy()
    tried: dict[Path, set[str]] = {}
    refused: dict[Path, str] = {}
    success = True
    while wave := next_wave(pending, tabs, tried, balances):
        results = await render_wave(wave, budget, balances, download_lock, downloads, timeout)
        for (job, tab), result in zip(wave, results, strict=True):
            if isinstance(result, CreditLimitError):
                tried.setdefault(job.output, set()).add(tab.account)
                refused[job.output] = str(result)
                continue
            pending.remove(job)
            if result is None:
                click.echo(f"Saved {job.output.name} from tab {tab.page_id}.")
            else:
                success = False
                state = (
                    "Check Flow before retrying." if recorded_quote(job.output) is not None else ""
                )
                click.echo(f"Failed {job.output.name}: {result} {state}".rstrip(), err=True)
    for job in pending:
        reason = refused.get(job.output, "No usable tab with a readable account and balance.")
        click.echo(f"Unassigned {job.output.name}: {reason}", err=True)
    return success and not pending


@asynccontextmanager
async def batch_session() -> AsyncGenerator[None]:
    if session_is_active():
        yield
    else:
        async with persistent_chrome_session():
            yield


@contextmanager
def batch_lock() -> Generator[None]:
    """Serialize local batch invocations while Chrome tabs and downloads are in use."""
    try:
        import fcntl
    except ImportError as exc:
        raise ValueError("Chrome batch locking is currently supported on macOS and Linux.") from exc

    directory = user_runtime_path("gflow-cli", ensure_exists=True)
    with (directory / "chrome-batch.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("Another Chrome batch is already running on this machine.") from exc
        yield


async def run_batch(
    jobs: list[Job], budget: Budget, downloads: Path, timeout: float, *, dry_run: bool
) -> bool:
    async with batch_session():
        tabs = await asyncio.wait_for(discover_tabs(), timeout=45)
        if dry_run:
            click.echo(f"Dry run using scene caps, up to {budget.remaining} credits remaining.")
            return preview(jobs, tabs, budget.remaining)
        return await dispatch(jobs, tabs, budget, downloads, timeout)


@spends_credits(True)
@click.command("chrome-batch")
@click.argument("manifest", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--max-credits", required=True, type=click.IntRange(min=0), help="Total batch cap.")
@click.option("--downloads-dir", type=click.Path(file_okay=False, path_type=Path))
@click.option("--timeout", type=click.FloatRange(min=1), default=600.0, show_default=True)
@click.option(
    "--dry-run", is_flag=True, help="Plan assignments using scene caps without generating."
)
@click.option("--yes", is_flag=True, help="Confirm use of the stated credit cap.")
def chrome_batch(
    manifest: Path,
    max_credits: int,
    downloads_dir: Path | None,
    timeout: float,
    dry_run: bool,
    yes: bool,
) -> None:
    """Generate scenes from a JSON manifest across signed-in Flow project tabs."""
    if not dry_run and not yes:
        raise click.UsageError("Running the batch requires --yes.")
    downloads = (downloads_dir or Path.home() / "Downloads").resolve()
    if not dry_run and not downloads.is_dir():
        raise click.UsageError("Chrome's download directory must already exist.")
    try:
        with batch_lock():
            jobs = load_jobs(manifest)
            quotes = {job.output: recorded_quote(job.output) for job in jobs}
            spent = sum(quote for quote in quotes.values() if quote is not None)
            remaining = Budget(max_credits - spent)
            if remaining.remaining < 0:
                raise ValueError(
                    f"Existing submission records account for {spent} credits, above the batch cap."
                )
            pending: list[Job] = []
            uncertain = False
            for job in jobs:
                if os.path.lexists(job.output):
                    click.echo(f"Skip {job.output.name}: output exists.")
                elif quotes[job.output] is not None:
                    uncertain = True
                    click.echo(
                        f"Skip {job.output.name}: previously submitted. Check Flow for its result."
                    )
                else:
                    pending.append(job)
            if pending and not run_chrome(
                run_batch(pending, remaining, downloads, timeout, dry_run=dry_run)
            ):
                raise ValueError("Some scenes were not completed.")
            if uncertain and not dry_run:
                raise ValueError("Some previously submitted scenes still need their output files.")
    except (ValueError, OSError, TimeoutError) as exc:
        raise click.ClickException(str(exc) or "The Chrome batch timed out.") from exc
