"""Live BENCHMARK of incident-bundle diagnostic QUALITY against real Flow.

The live spike proves bundles capture; the offline suite proves mechanics.
This gate proves the thing that actually matters for a diagnostics feature:
that a triager who wasn't there can answer the design's five questions from
the bundle alone (spec §2), on data captured from a REAL Flow session — not a
synthetic fixture. It grades two real bundle classes (a UI-state failure and a
metadata-only profile-lock contention) and asserts hard quality FLOORS, so a
regression that quietly hollows out the evidence (empty journals, hosts all
collapsed to ``other``, a null command, a leaked identifier) fails CI here even
though the artifacts still exist.

Zero credits — drives the editor + a contention probe, never a generation.
Opt in: ``-m e2e`` (or ``-m e2e_auth``) with ``GFLOW_CLI_E2E_PROFILE`` set.

The scorer is ``scripts/dev/incident_bundle_quality.py``, also runnable
standalone on any field bundle a user emails.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from gflow_cli.api.client import FlowApiClient
from gflow_cli.config import get_settings
from gflow_cli.errors import FlowAppError
from tests.e2e._redacted_env import RedactedEnv

pytestmark = [pytest.mark.e2e, pytest.mark.e2e_auth]

_MOD_PATH = Path(__file__).resolve().parents[2] / "scripts" / "dev" / "incident_bundle_quality.py"
_spec = importlib.util.spec_from_file_location("incident_bundle_quality", _MOD_PATH)
assert _spec is not None and _spec.loader is not None
_scorer = importlib.util.module_from_spec(_spec)
sys.modules["incident_bundle_quality"] = _scorer
_spec.loader.exec_module(_scorer)
score_bundle = _scorer.score_bundle
print_scorecard = _scorer.print_scorecard
QualityReport = _scorer.QualityReport


def _bundles(root: Path) -> set[Path]:
    if not root.is_dir():
        return set()
    return {b for day in root.iterdir() if day.is_dir() for b in day.iterdir() if b.is_dir()}


@pytest.mark.asyncio
async def test_incident_bundle_diagnostic_quality(e2e_profile_dir: Path) -> None:
    settings = get_settings()
    incidents_root = settings.home / "incidents"
    profile_name = os.environ["GFLOW_CLI_E2E_PROFILE"].strip()
    account = ""
    account_file = e2e_profile_dir / ".gflow_account"
    if account_file.exists():
        account = account_file.read_text(encoding="utf-8").strip()
    # Known-sensitive strings that must appear in NO bundle JSON.
    secrets = [s for s in (account, profile_name, "ya29", "SAPISID", "session-token") if s]

    before = _bundles(incidents_root)

    # --- Class 1: a real UI-state failure bundle (no generation submitted) ---
    async with FlowApiClient(e2e_profile_dir, settings=settings) as client:
        page = client._page  # noqa: SLF001
        assert page is not None
        await page.wait_for_timeout(4000)  # let real traffic fill journals
        await client._capture_incident(  # noqa: SLF001
            FlowAppError("live quality benchmark: deliberate capture, no generation"),
            phase="video_generation",
        )

        # --- Class 2: real two-process profile-lock contention (metadata-only) ---
        # The client above holds the lease; a real CLI subprocess contends.
        contender = subprocess.run(  # noqa: S603
            [
                sys.executable,
                "-m",
                "gflow_cli.cli",
                "image",
                "t2i",
                "probe",
                "--profile",
                profile_name,
            ],
            capture_output=True,
            text=True,
            timeout=120,
            env=RedactedEnv(
                {**os.environ, "PYTHONUTF8": "1", "GFLOW_CLI_HOME": str(settings.home)}
            ),
        )
        assert contender.returncode == 11, f"expected exit 11, got {contender.returncode}"

    # Bundles finalize on context exit.
    new = sorted(_bundles(incidents_root) - before)
    assert new, "no incident bundles were produced"

    reports = [score_bundle(b, secrets=secrets) for b in new]
    for report in reports:
        print_scorecard(report)

    by_class: dict[str, QualityReport] = {r.error_class: r for r in reports}

    # --- UI-state bundle: the full evidence set, grade A/B, real fidelity ---
    ui = by_class.get("FlowAppError")
    assert ui is not None, "no FlowAppError (UI-state) bundle produced"
    assert ui.privacy_clean, f"UI bundle leaked: {ui.leaks}"
    assert ui.grade in ("A", "B"), f"UI bundle grade {ui.grade} below floor (score {ui.score})"
    assert ui.q1_what_failed, "UI bundle cannot answer Q1 (what/version/phase failed)"
    assert ui.q2_ui_state, "UI bundle cannot answer Q2 (structural UI state)"
    assert ui.q3_recent_failures, "UI bundle cannot answer Q3 (recent browser/network)"
    assert ui.q4_har_honest, "UI bundle cannot answer Q4 (HAR state honest)"
    assert ui.fidelity == 1.0, f"UI bundle fidelity {ui.fidelity} — captured noise, not real state"
    assert ui.completeness == 1.0, f"UI bundle incomplete: {ui.completeness}"

    # --- Contention bundle: correctly classified, metadata-only, command set ---
    lock = by_class.get("ProfileLockedError")
    assert lock is not None, "no ProfileLockedError (contention) bundle produced"
    assert lock.privacy_clean, f"contention bundle leaked: {lock.leaks}"
    assert lock.q5_contention_owner, "contention bundle did not classify contention"
    assert lock.q2_ui_state is None, "contention bundle should have no page evidence"
    assert lock.q1_what_failed, "contention bundle cannot answer Q1"
    assert not (Path(lock.bundle) / "ui.json").exists(), "metadata-only bundle wrote ui.json"
    # The contender ran through the REAL CLI boundary, so command must be set
    # (proves the cli_command contextvar binding fix live, not just in unit tests).
    lock_manifest = json.loads((Path(lock.bundle) / "manifest.json").read_text(encoding="utf-8"))
    assert lock_manifest.get("command"), "contention bundle manifest.command is null"

    # --- Benchmark floor: the WORST real bundle still clears a usable grade ---
    worst = min(reports, key=lambda r: r.score)
    assert worst.score >= 0.7, f"a real bundle scored below the benchmark floor: {worst.to_dict()}"

    # Persist the scorecard for the evidence ledger (gitignored tmp/).
    out = Path("tmp/live-verify")
    out.mkdir(parents=True, exist_ok=True)
    (out / "incident-quality-benchmark.json").write_text(
        json.dumps([r.to_dict() for r in reports], indent=2), encoding="utf-8"
    )
    time.sleep(0.2)  # let Windows release the sensitive/ screenshot handle


@pytest.mark.asyncio
async def test_a_failed_generation_bundle_is_not_hollow(e2e_profile_dir: Path) -> None:
    """#792: the bundle from a REAL failed generation must show the page that failed.

    The migrated composer parked its pooled page on about:blank in a bare
    ``finally``, so on the failure path it navigated away before
    ``_capture_incident`` read the page. Field bundles came back with
    ``tag_counts.div = 0``, ``title.length = 0``, ``host_category = "other"`` and a
    ~4 KB white screenshot, beside a network journal proving the app was alive —
    unreadable as evidence, and it reads exactly like a lost browser tab.

    The benchmark above captures deliberately on a HEALTHY page, which is why it
    never saw this. This drives the real failure path instead: the CLI opens a real
    project of this account with the settings-trigger anchor renamed to one Flow never
    renders, so the composer raises selector drift (exit 23) from its own wait, through
    its own ``finally``. No generation is submitted, so it costs zero credits.

    It used a nonexistent project id until #974 taught gflow to recognise Flow's
    project-not-found page: that is now a configuration error (exit 11), which by design
    captures no bundle (canary #559, 2026-10-25).
    """
    settings = get_settings()
    incidents_root = settings.home / "incidents"
    profile_name = os.environ["GFLOW_CLI_E2E_PROFILE"].strip()
    before = _bundles(incidents_root)

    env = RedactedEnv({**os.environ, "PYTHONUTF8": "1", "GFLOW_CLI_HOME": str(settings.home)})
    # The real catalog (the autouse isolation points GFLOW_CLI_DB_PATH at a temp db).
    catalog_env = RedactedEnv({k: v for k, v in env.items() if k != "GFLOW_CLI_DB_PATH"})
    listed = subprocess.run(  # noqa: S603
        [sys.executable, "-m", "gflow_cli.cli", "project", "list"]
        + ["--profile", profile_name, "--limit", "1", "--json"],
        capture_output=True,
        text=True,
        timeout=120,
        env=catalog_env,
    )
    assert listed.returncode == 0, listed.stderr[-800:]
    projects = json.loads(listed.stdout)["projects"]
    assert projects, "the catalog holds no project for this profile; run any image e2e first"

    # The real CLI entry point, with one selector renamed so the composer's wait misses.
    # Renamed in every transports module holding it: #1249 split its readers across the
    # composer's parts, and renaming it on `migrated_composer` alone let generation succeed.
    driver = (
        "import sys; import gflow_cli.api.transports.migrated_composer; "
        "[setattr(mod, 'READY_ANCHOR', '.gflow-e2e-no-such-trigger') "
        "for name, mod in list(sys.modules.items()) "
        "if name.startswith('gflow_cli.api.transports') and hasattr(mod, 'READY_ANCHOR')]; "
        "from gflow_cli.cli import main; sys.argv[0] = 'gflow'; main()"
    )
    # The kill switch keeps the run on the composer: since v0.108.0 (#1371) a t2i into an
    # existing project goes over direct HTTP and never waits for the renamed anchor. This
    # covers the browser route's bundle only; a direct-route failure is not graded here.
    ui_env = RedactedEnv({**env, "GFLOW_CLI_TRANSPORT": "ui_automation"})
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-c", driver, "image", "t2i", "a blue ceramic cup on oak"]
        + ["--profile", profile_name, "--project", projects[0]["project_id"]],
        capture_output=True,
        text=True,
        timeout=300,
        env=ui_env,
    )
    assert result.returncode == 23, f"exit {result.returncode}: {result.stderr[-800:]}"

    new = sorted(_bundles(incidents_root) - before)
    assert new, f"a failed generation produced no incident bundle (exit {result.returncode})"

    ui_path = new[-1] / "ui.json"
    assert ui_path.exists(), "the failure bundle carries no ui.json"
    ui = json.loads(ui_path.read_text(encoding="utf-8"))

    # The four fields that were ALL zero/"other" on a parked page. Any one of them
    # regressing means the capture is photographing about:blank again.
    assert ui["tag_counts"]["div"] > 0, f"hollow DOM capture — the page was parked: {ui}"
    assert ui["title"]["length"] > 0, f"no document title — the page was parked: {ui}"
    assert ui["url"]["host_category"] == "flow_app", (
        f"captured off a Flow host — the page was parked: {ui['url']}"
    )

    shot = new[-1] / "sensitive" / "screenshot.png"
    if shot.exists():
        # A blank 1280x720 PNG compresses to ~4 KB; a real Flow page is ~10x that.
        assert shot.stat().st_size > 10_000, f"screenshot is blank ({shot.stat().st_size} B)"
