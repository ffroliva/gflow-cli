"""`gflow capabilities` — what this gflow can and cannot do, machine-readably (#1197).

gflow drives Flow through a browser and Flow's private API, so some operations an
API-based generation service offers have no equivalent here (server-side cancel,
idempotent submit), and some depend on the Flow frontend gflow drives. This module is
the one source of truth for that declaration: ``gflow capabilities --json`` and the MCP
resource ``capabilities://self`` both serialize :func:`build_capabilities` through
:func:`gflow_cli.json_output.dumps`. The one difference is the MCP server's no-spend
mode, which registers no generate tool, so the resource reports generation as ``no``.

No call to Flow. Inputs are ``Settings.flow_host`` (``GFLOW_CLI_FLOW_HOST``) and, when a
previous command observed Flow serving the profile, the recorded observation on disk
(``host_observed``, #1212). ``host`` always reports the setting; ``host_observed`` is a
dated observation, never a guarantee or a basis for inferring capabilities (AGENTS.md,
Host-Membership Discipline). Key meanings: docs/CAPABILITIES.md.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

import click
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from gflow_cli import json_output, profile_store
from gflow_cli._cli_helpers import (
    OutputFormat,
    _make_provider_dir,
    output_format_option,
    spends_credits,
)
from gflow_cli.config import get_settings

console = Console()

Value = Literal["yes", "no", "partial", "unknown"]
Entry = tuple[Value, str]

SCHEMA_VERSION = 1

GENERATE_IMAGE = "generate.image"
GENERATE_VIDEO = "generate.video"
SUBMIT_NO_WAIT = "submit.no_wait"
UPLOAD = "upload"

# What gflow cannot drive on flow.google.com yet: migrated_composer._unported_image_form,
# _unported_form, and ui_automation's image-batch refusal, each exit 36.
_MIGRATED_IMAGE = (
    "flow.google.com supports text-to-image and image-to-image from local files, with "
    "@Character mentions, and images catalogued in this --project (#913/#995). "
    "At count 1, nano3 can send text alone or one or two distinct captioned images from "
    "this project directly at any classic aspect. Foreign or uncatalogued UUIDs require "
    "direct HTTP (#933). With nano3 use one image at 9:16 or 2 to 5 distinct captioned "
    "images at 3:4, count 1 (#1922/#2142). With nano2-lite use one at 9:16, count 1. "
    "With nano2 use one at a classic aspect or 2 to 4 distinct captioned images at "
    "9:16, count 1. An uncaptioned image goes alone over direct HTTP (#1906/#2111). "
    "Omit `--resolution` and `--thinking-level` on direct requests. "
    "`character create --face-prompt` uses the character editor with Flow's default "
    "model (#1587). Not driven there yet (exit 36): Agent instructions, "
    "`image batch`, any other request with a Flow media UUID the catalog does not record in "
    "this --project, existing-image references mixed with local files, and a character given by id "
    "without a name. `--resolution` (Nano Banana 3 only, #1985) always drives the composer, so "
    "with it a Flow media UUID from outside this --project, which only direct HTTP can send, "
    "exits 36. The agent-only composer (#799) takes text-to-image only."
)
_MIGRATED_VIDEO = (
    "flow.google.com: gflow drives text-to-video, image-to-video from local "
    "start/end frames or image UUIDs the catalog records in this --project (#1542), "
    "reference-to-video from local --ref files and/or a named character, single-clip "
    "video-to-video edit (`video edit` from a local video file with 0-5 local --ref "
    "files, or an existing clip UUID without --ref), and single-segment "
    "extend from a Flow media UUID or local video file (with optional --duration "
    "3-10 and up to 3 local --ref images). MCP resolves catalogued r2v image UUIDs "
    "to verified local files before dispatch. Not driven there yet (exit 36): a video "
    "frame UUID the catalog does not record in this --project, "
    "an r2v reference by Flow media UUID passed to the composer, character "
    "references on t2v/i2v, a character given by id without a name, and extend "
    "chains, --scene and --seed. The agent-only composer (#799) takes text-to-video "
    "only."
)
_GEMINI_IMAGE = (
    " Also on Google's Gemini API, billed to GFLOW_CLI_GEMINI_MEDIA_API_KEY with no Flow "
    "profile or browser: `image t2i` / `i2i --provider gemini` (MCP `gflow_generate_image` "
    "`provider`) with nano2, nano3, nano-pro or nano2-lite."
)
_CREDIT_CAP_NOTE = (
    "The billed video commands accept a per-command `--max-credits` cap (also "
    "`GFLOW_CLI_MAX_CREDITS`); gflow checks Flow's own pre-submit quote and refuses "
    "when it is unreadable or exceeds the cap (exit 45)."
)
_AUTO_PREFIX = (
    "Host is chosen per request from what Flow serves (not checked here). "
    "Requests gflow cannot drive on flow.google.com yet fall back to the labs driver "
    "only when Flow serves labs. "
)
_LABS_NOTE = (
    "GFLOW_CLI_FLOW_HOST=labs.google: gflow uses its labs driver only, and generation "
    "fails with exit 36 if Flow serves this account flow.google.com. Which host Flow "
    "serves is not checked offline, hence unknown."
)
_UPLOAD_BASE = (
    "`gflow image upload` uploads one image into a --project and prints its media id "
    "(--json: media_id, mime, bytes), on flow.google.com too (#1200); it is CLI only, "
    "and the MCP generate tools upload local reference paths themselves."
)
_UPLOAD_MIGRATED = (
    " flow.google.com: the migrated r2v composer refuses media UUIDs (exit 36). MCP can "
    "use a catalogued r2v image UUID when it can verify a local file for upload. "
    "An uploaded id works as an image reference or video i2v frame when the catalog "
    "records it in the same --project (#995/#1542)."
)
_NO_SPEND = (
    "This MCP server runs no-spend (GFLOW_MCP_NO_SPEND / --no-spend): the generate "
    "tools are not registered."
)

# Keys whose value does not depend on the host gflow drives.
_FIXED: dict[str, Entry] = {
    SUBMIT_NO_WAIT: (
        "partial",
        "MCP only: wait=false on the generate tools returns a task id, polled with "
        "tasks/get, which needs a client with the SEP-2663 Tasks extension. The CLI has "
        "no --no-wait yet (#1194).",
    ),
    "status": (
        "partial",
        "MCP only: tasks/get reports a wait=false task (a client with the SEP-2663 Tasks "
        "extension). No CLI `status <id>` yet (#1194).",
    ),
    "wait": (
        "partial",
        "CLI generation commands block until done; MCP tasks/get carries the result once "
        "a wait=false task finishes. No CLI `wait <id>` yet (#1194).",
    ),
    "download": (
        "partial",
        "Generation commands download on completion. `gflow data download` (MCP "
        "gflow_download_media) recovers a failed video download only; an image media "
        "id is refused (exit 11, #877).",
    ),
    "abort.local": (
        "partial",
        "Ctrl-C stops a CLI run; `gflow cancel <id>` and MCP tasks/cancel (a client with "
        "the SEP-2663 Tasks extension) abort a queued wait=false job (#1198). None of "
        "them stops a generation Flow already accepted, which may still be charged.",
    ),
    "cancel.server": (
        "no",
        "gflow cannot cancel a generation Flow has accepted; it runs and may still be charged.",
    ),
    "idempotent_submit": (
        "partial",
        "The MCP image, video, extend and edit tools take an idempotency_key, and the CLI "
        "single-request generation commands take --idempotency-key: a repeated call with the "
        "same key and arguments returns the recorded outcome and submits nothing, among callers "
        "that share one GFLOW_CLI_HOME (#2238). A crash leaves the key blocked rather than "
        "resubmitting. Without a key, and for movies, layers, batch and upscale, a retried "
        "submit is a new generation and may be charged again.",
    ),
    "reconcile": (
        "partial",
        "`gflow data sync --names` refreshes catalog names and presence from Flow on "
        "labs.google (#543), and project titles, names and presence on flow.google.com "
        "(#1799, #1815); CLI only. "
        "`gflow reconcile <id>` and MCP gflow_reconcile_task settle a single image or video "
        "wait=false job whose outcome gflow lost, when Flow's project listing proves it (#1199).",
    ),
    "credits.balance": (
        "partial",
        "The Veo video-credit balance only, read from flow.google.com's balance reply in "
        "the profile's browser (#795): `gflow credits`, MCP gflow_get_credits. Image "
        "models use separate per-model daily quotas gflow does not read; tier fields "
        "are null.",
    ),
}


def _host_entries(flow_host: str) -> dict[str, Entry]:
    if flow_host == "labs.google":
        return {
            GENERATE_IMAGE: ("unknown", _LABS_NOTE),
            GENERATE_VIDEO: ("unknown", f"{_LABS_NOTE} {_CREDIT_CAP_NOTE}"),
            UPLOAD: ("partial", _UPLOAD_BASE),
        }
    prefix = "" if flow_host == "flow.google.com" else _AUTO_PREFIX
    return {
        GENERATE_IMAGE: ("partial", prefix + _MIGRATED_IMAGE),
        GENERATE_VIDEO: ("partial", f"{prefix}{_MIGRATED_VIDEO} {_CREDIT_CAP_NOTE}"),
        UPLOAD: ("partial", _UPLOAD_BASE + _UPLOAD_MIGRATED),
    }


def _utc_now() -> datetime:
    """Current UTC time (a seam tests can freeze to verify CLI/MCP byte identity)."""
    return datetime.now(UTC)


def _format_observed_host(
    observed: profile_store.ObservedHost | None,
    *,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    if observed is None:
        return None
    ref = (now or _utc_now()).astimezone(UTC)
    age_seconds = max(0, int((ref - observed.observed_at).total_seconds()))
    return {
        "host": observed.host,
        "observed_at": observed.observed_at.astimezone(UTC)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z"),
        "age_seconds": age_seconds,
    }


def _resolve_profile_for_observation(profile: str | None) -> str | None:
    if profile is not None:
        return profile
    try:
        return profile_store.resolve_profile(None)
    except (profile_store.NoProfilesError, profile_store.NoDefaultProfileError):
        return None


def build_capabilities(
    flow_host: str,
    *,
    no_spend: bool = False,
    host_observed: profile_store.ObservedHost | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """The capability document for one ``flow_host`` setting (pure, no I/O).

    ``no_spend`` is the MCP server's mode: its generate tools are not registered, so
    nothing can be generated or submitted through it (#495: name only what exists).
    ``host_observed`` adds a recorded observation (``{host, observed_at, age_seconds}``)
    without altering ``host``, ``capabilities``, or ``notes`` (AGENTS.md, Host-Membership
    Discipline).
    """
    host = _host_entries(flow_host)
    entries: dict[str, Entry] = {
        GENERATE_IMAGE: host[GENERATE_IMAGE],
        GENERATE_VIDEO: host[GENERATE_VIDEO],
        **_FIXED,
    }
    entries[UPLOAD] = host[UPLOAD]
    value, note = entries[GENERATE_IMAGE]
    entries[GENERATE_IMAGE] = (value, note + _GEMINI_IMAGE)
    if no_spend:
        for key in (GENERATE_IMAGE, GENERATE_VIDEO, SUBMIT_NO_WAIT):
            entries[key] = ("no", _NO_SPEND)
    order = (GENERATE_IMAGE, GENERATE_VIDEO, SUBMIT_NO_WAIT, "status", "wait", "download")
    keys = [*order, UPLOAD, *(k for k in _FIXED if k not in order)]
    return {
        "schema": SCHEMA_VERSION,
        "adapter": "flow-browser",
        "host": flow_host,
        "host_observed": _format_observed_host(host_observed, now=now),
        "capabilities": {key: entries[key][0] for key in keys},
        "notes": {key: entries[key][1] for key in keys},
    }


def current_capabilities(
    *,
    no_spend: bool = False,
    profile: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """The document for this process's settings and the profile's last observed host."""
    resolved = _resolve_profile_for_observation(profile)
    observed = profile_store.observed_host_for(resolved) if resolved is not None else None
    return build_capabilities(
        get_settings().flow_host,
        no_spend=no_spend,
        host_observed=observed,
        now=now,
    )


@spends_credits(False)
@click.command("capabilities")
@click.option(
    "--profile",
    default=None,
    help="Profile whose last observed Flow host to include (overrides default).",
)
@output_format_option(allow_id=False, help="Output format (json|table).")
def capabilities(
    as_json: bool,
    output_format: str = "table",
    profile: str | None = None,
) -> None:
    """Show what gflow can drive: yes / no / partial / unknown per capability.

    Makes no call to Flow: reads GFLOW_CLI_FLOW_HOST and any recorded host observation
    on disk for the profile (never inferred or probed here). Key meanings:
    docs/CAPABILITIES.md. The MCP resources capabilities://self and
    capabilities://self/{profile} return the same document (except on a no-spend
    server, where generation is "no").
    """
    if profile is not None and not profile_store.is_valid_profile_name(profile):
        msg = (
            f"Invalid profile name {profile!r}. "
            "Use only letters, digits, hyphens, and underscores (max 128 chars)."
        )
        raise click.BadParameter(msg, param_hint="'--profile'")
    if profile is not None:
        _make_provider_dir(profile)  # exit 2 when the profile has no directory
    doc = current_capabilities(profile=profile)
    if as_json or output_format == OutputFormat.JSON.value:
        json_output.emit(doc)
        return
    observed = doc["host_observed"]
    if observed is not None:
        obs_str = (
            f"last observed: {observed['host']} "
            f"({observed['observed_at']}, {observed['age_seconds']}s ago)"
        )
    else:
        obs_str = "last observed: none"
    table = Table(title=f"gflow capabilities (host setting: {doc['host']}; {obs_str})")
    table.add_column("capability", style="bold")
    table.add_column("value")
    table.add_column("notes", overflow="fold")
    for key, value in doc["capabilities"].items():
        table.add_row(key, value, escape(doc["notes"].get(key, "")))
    console.print(table)
