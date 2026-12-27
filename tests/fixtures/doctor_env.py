"""Shared fixtures/constants for the `gflow doctor` test suites (#542).

Home for what tests/services/test_doctor.py and tests/cli/test_cli_doctor.py
previously duplicated verbatim:

- ``CHECK_IDS`` — the frozen v1 check inventory; any rename/addition/removal
  must update this tuple AND the plan
  (docs/superpowers/plans/2026-08-16-doctor-and-catalog-sync).
- ``healthy_doctor_env`` — makes the env-shaped checks pass so only seeded DB
  defects can flag. Named to avoid semantic collision with the different
  ``clean_env`` fixture in tests/test_config.py. Registered for the whole
  suite via a re-export in tests/conftest.py (importing it directly into a
  test module would trip F811 wherever the fixture is a test parameter).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from gflow_cli.profile_store import ProfileMeta

CHECK_IDS = (
    "catalog.display_name_missing",
    "catalog.local_file_missing",
    "catalog.sha256_null",
    "db.migration_drift",
    "db.wal_state",
    "operations.stuck_started",
    "queue.stuck_processing",
    "env.deprecated_vars",
    "env.browsers_missing",
    "env.browser_binary",
    "env.browser_proxy",
    "env.gemini_api",
    "env.unknown_keys",
    "env.saved_logs",
    "auth.files_present",
    "auth.wire_read",
    "models.catalog_drift",
)


@pytest.fixture
def healthy_doctor_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Make the env-shaped checks pass: browsers installed, auth present."""
    for var in (
        "GFLOW_CLI_PREFER_CLASSIC",
        "GFLOW_CLI_FORCE_AGENT_UI",
        "GEMINI_API_KEY",
        "CHROME_BINARY",
    ):
        monkeypatch.delenv(var, raising=False)
    # env.gemini_api: never the developer's own key.
    monkeypatch.setenv("GFLOW_CLI_GEMINI_MEDIA_API_KEY", "")
    # env.saved_logs reads Claude Desktop's logs: never the developer's own.
    monkeypatch.setattr("gflow_cli.services.log_secrets.client_logs", list)
    # env.unknown_keys (#1726) reads ./.env: never the developer's own.
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        "gflow_cli.browser_manager.installed_chromium_version",
        lambda *_args: "139.0.7258.5",
    )
    monkeypatch.setattr(
        "gflow_cli.profile_store.list_profiles",
        lambda: [
            ProfileMeta(
                name="default",
                profile_dir=Path("profile_default"),
                cookies_present=True,
                last_used_at=None,
                is_default=True,
            )
        ],
    )
    # auth.wire_read (#1229): the direct read works for the default profile; nothing is sent.
    monkeypatch.setattr("gflow_cli.profile_store.resolve_profile", lambda _flag: "default")

    async def accepted(_profile_dir: Path, _settings: object = None) -> dict[str, str | None]:
        return {"status": "accepted", "build": "boq_labs-flow-frontend_20261110.00_p0"}

    monkeypatch.setattr("gflow_cli.api.flow_wire.health", accepted)

    # models.catalog_drift (#1550): the live catalog matches gflow's mapping; nothing is sent.
    from gflow_cli.services import doctor

    def matching(_settings: object, _profile: str | None = None) -> list[doctor.Finding]:
        return [doctor.Finding("models.catalog_drift", "pass", "15 families, all mapped", "")]

    monkeypatch.setattr(doctor, "check_model_catalog", matching)
