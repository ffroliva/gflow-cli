"""``--browser-visibility``: one shared option that overrides the env setting per invocation.

SCENARIO.md row 22 (the user sets the visibility explicitly).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import click
import pytest
from click.testing import CliRunner

from gflow_cli import config
from gflow_cli._cli_helpers import browser_visibility_option, client_visibility
from gflow_cli.api.generation_route import Route
from gflow_cli.api.image import GenerateImageRequest, ImageRef, Model
from gflow_cli.api.submit_policy import BrowserVisibility
from gflow_cli.cli import main


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    # setenv first so monkeypatch records the variable and restores it at teardown: the
    # option under test writes os.environ, and a bare delenv on an unset name records nothing.
    for name in ("GFLOW_CLI_HEADLESS", "GFLOW_CLI_BROWSER_VISIBILITY"):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    config.reset_settings()
    yield
    config.reset_settings()


def _probe() -> click.Command:
    """A leaf that reports the visibility a direct-only run would launch with."""

    @click.command("probe")
    @browser_visibility_option()
    def probe() -> None:
        click.echo(client_visibility(config.get_settings(), (Route.DIRECT,)).value)

    return probe


def test_option_overrides_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GFLOW_CLI_BROWSER_VISIBILITY", "headless")
    config.reset_settings()
    result = CliRunner().invoke(_probe(), ["--browser-visibility", "headed"])
    assert result.exit_code == 0, result.output
    assert result.output.strip() == BrowserVisibility.HEADED.value


def test_headed_option_disables_headless_mint() -> None:
    result = CliRunner().invoke(_probe(), ["--browser-visibility", "headed"])
    assert result.output.strip() == BrowserVisibility.HEADED.value


def test_absent_option_keeps_the_env_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GFLOW_CLI_BROWSER_VISIBILITY", "headed")
    config.reset_settings()
    result = CliRunner().invoke(_probe(), [])
    assert result.output.strip() == BrowserVisibility.HEADED.value


def test_invalid_value_is_a_usage_error() -> None:
    result = CliRunner().invoke(_probe(), ["--browser-visibility", "sideways"])
    assert result.exit_code == 2


@pytest.mark.parametrize(
    "path",
    [
        ("image", "t2i"),
        ("image", "i2i"),
        ("image", "generate"),
        ("video", "t2v"),
        ("video", "i2v"),
        ("video", "generate"),
        ("video", "upscale"),
        ("movie", "run"),
        ("run",),
    ],
)
def test_help_text_names_env_and_values(path: tuple[str, ...]) -> None:
    result = CliRunner().invoke(main, [*path, "--help"], terminal_width=200)
    assert result.exit_code == 0, result.output
    flat = " ".join(result.output.split())
    assert "--browser-visibility [auto|headless|headed]" in flat
    assert "GFLOW_CLI_BROWSER_VISIBILITY" in flat


_LAUNCH_ROWS = [
    # #1554: a measured headless UI surface launches headless under ``auto``; an explicit
    # setting and the UI kill switch win.
    ("", "", BrowserVisibility.HEADLESS),
    ("headed", "", BrowserVisibility.HEADED),
    ("headless", "", BrowserVisibility.HEADLESS),
    ("", "ui_automation", BrowserVisibility.HEADED),
    ("headless", "ui_automation", BrowserVisibility.HEADLESS),
]


def _settings_for(monkeypatch: pytest.MonkeyPatch, setting: str, transport: str) -> config.Settings:
    if setting:
        monkeypatch.setenv("GFLOW_CLI_BROWSER_VISIBILITY", setting)
    if transport:
        monkeypatch.setenv("GFLOW_CLI_TRANSPORT", transport)
    else:
        monkeypatch.delenv("GFLOW_CLI_TRANSPORT", raising=False)
    config.reset_settings()
    return config.get_settings()


@pytest.mark.parametrize("surface", ["video extend", "media trash", "image i2i --ref"])
@pytest.mark.parametrize(("setting", "transport", "launch"), _LAUNCH_ROWS)
def test_measured_ui_surface_visibility(
    monkeypatch: pytest.MonkeyPatch,
    surface: str,
    setting: str,
    transport: str,
    launch: BrowserVisibility,
) -> None:
    from gflow_cli._cli_helpers import ui_surface_visibility

    settings = _settings_for(monkeypatch, setting, transport)
    assert ui_surface_visibility(settings, surface) is launch


@pytest.mark.parametrize(
    ("setting", "launch"),
    [
        ("", BrowserVisibility.HEADED),
        ("headless", BrowserVisibility.HEADLESS),
        ("headed", BrowserVisibility.HEADED),
    ],
)
def test_unmeasured_ui_surface_stays_headed_under_auto(
    monkeypatch: pytest.MonkeyPatch, setting: str, launch: BrowserVisibility
) -> None:
    from gflow_cli._cli_helpers import ui_surface_visibility

    settings = _settings_for(monkeypatch, setting, "")
    assert ui_surface_visibility(settings, "character create") is launch


def test_explicit_transport_argument_wins_over_the_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    """The queued worker passes the job's transport explicitly (``worker/daemon.py``)."""
    from gflow_cli._cli_helpers import ui_surface_visibility

    settings = _settings_for(monkeypatch, "", "")
    launch = ui_surface_visibility(settings, "video extend", transport="ui_automation")
    assert launch is BrowserVisibility.HEADED


# --- #1554: image i2i with local --ref files (measured headless) -----------------------------

_REF = Path("ref.jpg")


def _image_settings(monkeypatch: pytest.MonkeyPatch, **env: str) -> config.Settings:
    for key in (
        "GFLOW_CLI_TRANSPORT",
        "GFLOW_CLI_FLOW_HOST",
        "GFLOW_CLI_BROWSER_VISIBILITY",
        "GFLOW_CLI_UI_MODE",
    ):
        monkeypatch.delenv(key, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    config.reset_settings()
    return config.get_settings()


@pytest.mark.parametrize(
    ("request_kwargs", "project_id", "env", "launch"),
    [
        # Only local reference files make it UI, in an existing project: measured headless.
        ({"ref_paths": (_REF,)}, "proj", {}, BrowserVisibility.HEADLESS),
        # A local file the catalog already holds in the project resolves to a ref with its path.
        (
            {
                "refs": (
                    ImageRef(
                        name="m-1", local_path="ref.jpg", local_sha256="0" * 64, in_project=True
                    ),
                )
            },
            "proj",
            {},
            BrowserVisibility.HEADLESS,
        ),
        # A new project is not the measured case.
        ({"ref_paths": (_REF,)}, None, {}, BrowserVisibility.HEADED),
        # A UUID reference or a character alongside: not measured.
        (
            {"ref_paths": (_REF,), "refs": (ImageRef(name="m-1"),)},
            "proj",
            {},
            BrowserVisibility.HEADED,
        ),
        (
            {"ref_paths": (_REF,), "reference_entities": ("c-1",)},
            "proj",
            {},
            BrowserVisibility.HEADED,
        ),
        # A model the direct path has not measured: the UI for another reason.
        ({"ref_paths": (_REF,), "model": Model.IMAGEN_3_5}, "proj", {}, BrowserVisibility.HEADED),
        # The kill switch, labs.google, and an explicit setting.
        (
            {"ref_paths": (_REF,)},
            "proj",
            {"GFLOW_CLI_TRANSPORT": "ui_automation"},
            BrowserVisibility.HEADED,
        ),
        (
            {"ref_paths": (_REF,)},
            "proj",
            {"GFLOW_CLI_FLOW_HOST": "labs.google"},
            BrowserVisibility.HEADED,
        ),
        (
            {"ref_paths": (_REF,)},
            "proj",
            {"GFLOW_CLI_BROWSER_VISIBILITY": "headed"},
            BrowserVisibility.HEADED,
        ),
        # No local file: the direct shape, unchanged.
        ({}, "proj", {}, BrowserVisibility.HEADLESS),
    ],
)
def test_image_visibility(
    monkeypatch: pytest.MonkeyPatch,
    request_kwargs: dict[str, Any],
    project_id: str | None,
    env: dict[str, str],
    launch: BrowserVisibility,
) -> None:
    from gflow_cli._cli_helpers import image_visibility

    settings = _image_settings(monkeypatch, **env)
    monkeypatch.setattr("gflow_cli.api.flow_wire.proxy_configured", lambda: False)
    request = GenerateImageRequest(prompt="a cube", **request_kwargs)
    assert image_visibility(settings, request, project_id=project_id) is launch


# --- #1592: image upscale over direct HTTP (SPrCad); the menu stays headed -------------------


@pytest.mark.parametrize(
    ("scale", "env", "launch"),
    [
        # Direct: only the reCAPTCHA token is minted, in a headless browser (#1592).
        ("2k", {}, BrowserVisibility.HEADLESS),
        ("4k", {}, BrowserVisibility.HEADLESS),  # direct by decision, unmeasured
        ("2k", {"GFLOW_CLI_BROWSER_VISIBILITY": "headless"}, BrowserVisibility.HEADLESS),
        # The download menu: refused headless on one account while headed passed (#1554).
        ("2k", {"GFLOW_CLI_TRANSPORT": "ui_automation"}, BrowserVisibility.HEADED),
        ("2k", {"GFLOW_CLI_BROWSER_VISIBILITY": "headed"}, BrowserVisibility.HEADED),
        ("2k", {"GFLOW_CLI_FLOW_HOST": "labs.google"}, BrowserVisibility.HEADED),  # unmeasured
    ],
)
def test_image_upscale_visibility(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    scale: str,
    env: dict[str, str],
    launch: BrowserVisibility,
) -> None:
    from gflow_cli._cli_helpers import upscale_visibility

    settings = _image_settings(monkeypatch, **env)
    monkeypatch.setattr("gflow_cli.api.flow_wire.proxy_configured", lambda: False)
    assert upscale_visibility(settings, tmp_path, "m-1", scale, kind="image") is launch


def test_image_upscale_transport_argument_keeps_it_headed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """``--transport ui_automation`` on the command is the per-run kill switch."""
    from gflow_cli._cli_helpers import upscale_visibility

    settings = _image_settings(monkeypatch)
    launch = upscale_visibility(
        settings, tmp_path, "m-1", "2k", kind="image", transport="ui_automation"
    )
    assert launch is BrowserVisibility.HEADED


# --- #1554: video upscale download-menu scales; 4K by decision ------------------------------


@pytest.mark.parametrize(
    ("kind", "scale", "env", "launch"),
    [
        ("video", "720p", {}, BrowserVisibility.HEADLESS),
        ("video", "270p", {}, BrowserVisibility.HEADLESS),
        # 4K video: Ultra only; follows the measured menu path by decision (unmeasured).
        ("video", "4k", {}, BrowserVisibility.HEADLESS),
        # The image download menu stays headed, 4K included.
        ("image", "4k", {"GFLOW_CLI_TRANSPORT": "ui_automation"}, BrowserVisibility.HEADED),
        # 1080p through the menu (no catalogued direct source) is unmeasured.
        ("video", "1080p", {}, BrowserVisibility.HEADED),
        ("video", "720p", {"GFLOW_CLI_TRANSPORT": "ui_automation"}, BrowserVisibility.HEADED),
        ("video", "720p", {"GFLOW_CLI_FLOW_HOST": "labs.google"}, BrowserVisibility.HEADED),
        ("video", "720p", {"GFLOW_CLI_BROWSER_VISIBILITY": "headed"}, BrowserVisibility.HEADED),
    ],
)
def test_upscale_menu_visibility(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    kind: str,
    scale: str,
    env: dict[str, str],
    launch: BrowserVisibility,
) -> None:
    from gflow_cli._cli_helpers import upscale_visibility

    settings = _image_settings(monkeypatch, **env)
    assert upscale_visibility(settings, tmp_path, "m-1", scale, kind=kind) is launch


def test_upscale_visibility_uses_a_planned_route_without_reading_the_catalog(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The MCP tool passes the route it already planned; no second catalog read."""
    from gflow_cli import _cli_helpers

    settings = _image_settings(monkeypatch)

    def _no_read(*_: object) -> None:
        raise AssertionError("catalog read")

    monkeypatch.setattr("gflow_cli.api._flow_media_edit.upscale_catalog_row", _no_read)
    launch = _cli_helpers.upscale_visibility(
        settings, tmp_path, "m-1", "1080p", kind="video", route=Route.DIRECT
    )
    assert launch is BrowserVisibility.HEADLESS


# --- #1554: credit-capped text-to-video (the cap is the only reason for the UI) -------------


def _video(**kw: object) -> object:
    from gflow_cli.api.video import Aspect, GenerateVideoRequest, Mode, VideoModel

    fields: dict[str, object] = {
        "prompt": "a harbour",
        "mode": Mode.T2V,
        "model": VideoModel.OMNI_1_2_FLASH,
        "duration": 4,
        "resolution": "360p",
        "aspect": Aspect.PORTRAIT,
    }
    fields.update(kw)
    if isinstance(fields.get("mode"), str):
        fields["mode"] = Mode(fields["mode"])
    return GenerateVideoRequest(**fields)  # type: ignore[arg-type]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kw", "env", "launch"),
    [
        # A measured direct t2v made UI only by its cap: measured headless (#1554).
        ({"max_credits": 10}, {}, BrowserVisibility.HEADLESS),
        # Capped, but the shape is not a measured direct key: the UI for another reason.
        ({"max_credits": 10, "resolution": "720p"}, {}, BrowserVisibility.HEADED),
        # A bare t2v: its key is the account's selection, never read before the quote.
        ({"max_credits": 10, "model": None}, {}, BrowserVisibility.HEADED),
        # Only a text-to-video was measured; agentic mode is the UI for another reason.
        (
            {"max_credits": 10, "mode": "i2v", "start_image": Path("f.png")},
            {},
            BrowserVisibility.HEADED,
        ),
        ({"max_credits": 10}, {"GFLOW_CLI_UI_MODE": "agentic"}, BrowserVisibility.HEADED),
        ({"max_credits": 10}, {"GFLOW_CLI_TRANSPORT": "ui_automation"}, BrowserVisibility.HEADED),
        ({"max_credits": 10}, {"GFLOW_CLI_BROWSER_VISIBILITY": "headed"}, BrowserVisibility.HEADED),
    ],
)
async def test_capped_t2v_visibility(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    kw: dict[str, object],
    env: dict[str, str],
    launch: BrowserVisibility,
) -> None:
    from gflow_cli._cli_helpers import video_client_visibility, video_route

    settings = _image_settings(monkeypatch, **env)
    monkeypatch.setattr("gflow_cli.api.flow_wire.proxy_configured", lambda: False)
    request = _video(**kw)
    routes = (video_route(request),)  # type: ignore[arg-type]
    got = await video_client_visibility(settings, tmp_path, routes, request=request)  # type: ignore[arg-type]
    assert got is launch


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kw", "env", "launch"),
    [
        # Reference-to-video from one local image: measured headless (#1554).
        ({}, {}, BrowserVisibility.HEADLESS),
        ({"max_credits": 10}, {}, BrowserVisibility.HEADLESS),
        # Anything beyond one local image was not measured.
        ({"reference_images": (Path("a.png"), Path("b.png"))}, {}, BrowserVisibility.HEADED),
        ({"reference_entity_names": ("Mira",)}, {}, BrowserVisibility.HEADED),
        ({"ref_names": ("saved",)}, {}, BrowserVisibility.HEADED),
        ({"reference_entities": ("entity-1",)}, {}, BrowserVisibility.HEADED),
        ({"reference_audio": "alnilam"}, {}, BrowserVisibility.HEADED),
        ({"count": 2}, {}, BrowserVisibility.HEADED),
        ({"prompt": "@Mira on a harbour"}, {}, BrowserVisibility.HEADED),
        ({}, {"GFLOW_CLI_FLOW_HOST": "labs.google"}, BrowserVisibility.HEADED),
        ({}, {"GFLOW_CLI_UI_MODE": "agentic"}, BrowserVisibility.HEADED),
        ({}, {"GFLOW_CLI_TRANSPORT": "ui_automation"}, BrowserVisibility.HEADED),
        ({}, {"GFLOW_CLI_BROWSER_VISIBILITY": "headed"}, BrowserVisibility.HEADED),
    ],
)
async def test_local_reference_r2v_visibility(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    kw: dict[str, object],
    env: dict[str, str],
    launch: BrowserVisibility,
) -> None:
    from gflow_cli._cli_helpers import video_client_visibility

    settings = _image_settings(monkeypatch, **env)
    monkeypatch.setattr("gflow_cli.api.flow_wire.proxy_configured", lambda: False)
    fields: dict[str, object] = {
        "mode": "r2v",
        "reference_images": (Path("a.png"),),
        "model": None,
        "duration": None,
        "resolution": None,
    }
    request = _video(**(fields | kw))
    got = await video_client_visibility(settings, tmp_path, request=request)  # type: ignore[arg-type]
    assert got is launch
