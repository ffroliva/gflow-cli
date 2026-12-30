# SPDX-License-Identifier: MIT
"""Build the once-per-session MCP ``instructions`` brief (#1604).

Reads ``docs/OVERVIEW.md`` through :mod:`gflow_cli.docs_catalog` so both CLI
(``gflow docs overview``) and MCP share one source of truth, while honoring the
``--no-spend`` truth rule (#495/#496) so unregistered tools are never advertised.
"""

from __future__ import annotations

from gflow_cli import docs_catalog
from gflow_cli.errors import ConfigurationError

_MCP_PREFACE = (
    "Use registered MCP tools (not shell `gflow` commands). Always confirm with the user "
    "before starting a credit-spending generation or raising `max_credits`. Read `gflow://docs` "
    "for the topic index or `gflow://docs/<topic>` (from `error.docs`) when a call fails.\n\n"
)

_FALLBACK_OVERVIEW = (
    "# gflow-cli Agent Overview\n\n"
    "Call `gflow_auth_status` before generation. Inspect models with `gflow_list_models` "
    "and capabilities with `capabilities://self`. Cap video spend with `max_credits` (confirm with "
    "the user before raising it). Never blindly resend when `charged` is `yes` or `maybe` "
    "(`next_action: reconcile`). On any error, inspect `next_action`, `charged`, and read "
    "`error.docs` (`gflow://docs/<topic>`)."
)

_NO_SPEND_INSTRUCTIONS = """\
# gflow-cli MCP Agent Brief (NO-SPEND mode)

This server runs in **NO-SPEND mode**: all credit-spending tools (`gflow_generate_image`,
`gflow_decompose_image_layers`, `gflow_generate_svg_layers`,
`gflow_generate_video`, `gflow_upscale_video`, `gflow_extend_video`, `gflow_edit_video`,
`gflow_movie_run`, `gflow_generate_audio`) are NOT registered and any call to them fails
as an unknown tool. Do not attempt paid generation or work around the policy; ask the
operator to restart without `--no-spend` / `GFLOW_MCP_NO_SPEND` if generation is needed.

## Available Surfaces
- **Discovery & status (0 credits):** `gflow_auth_status`, `gflow_get_credits`,
  `gflow_list_projects`, `gflow_list_models`, `gflow_list_tools`, `gflow_usage_stats`,
  `gflow_image_usage`, `gflow_doctor_composer`, `gflow_feedback` (an issue draft from a
  local incident bundle),
  `capabilities://self`.
- **Characters, collections, media & recovery (0 credits):** `gflow_character_list`,
  `gflow_character_show`, `gflow_character_voices`, `gflow_character_create` (from local image),
  `gflow_list_collections`, `gflow_create_collection`, `gflow_move_to_collection`,
  `gflow_rename_collection`, `gflow_delete_collection`, `gflow_upload_image`,
  `gflow_media_trash`, `gflow_media_restore`, `gflow_download_media`, `gflow_check_media`,
  `gflow_show_media` (the recorded prompts and tool steps), `gflow_reconcile_task` (settle a
  `wait=false` job whose outcome is unknown).
- **Agent instructions (0 credits):** `gflow_instructions_add`, `gflow_instructions_apply`,
  `gflow_instructions_list`, `gflow_instructions_rm`, `gflow_instructions_set_enabled`,
  `gflow_instructions_toggle_mode`.
- **Local media, narration & image upscale:** `gflow_video_assemble`, `gflow_video_seam`,
  `gflow_video_transcribe`, `gflow_video_captions`,
  `gflow_voice_tts` (`gflow_narrate` is its deprecated name),
  `gflow_svg_to_pptx` (SVG files to an editable deck; needs `pip install 'gflow-cli[pptx]'`),
  `gflow_upscale_image`. `gflow_voice_tts` with `provider='elevenlabs'` spends ElevenLabs credits
  and is refused under `--no-spend`. The image upscale tool accepts
  `2k` within the image quota and refuses `4k` before opening a browser because its cost is unknown.
- **Documentation resources:** read `gflow://docs` for the topic index, `gflow://docs/{topic}`
  for a single topic, `gflow://docs/{topic}/{section}` for one `##` section of a topic, and
  `gflow://docs/known-issues` for known issues.

## Errors, `charged`, `next_action`, and `docs`
Every application failure returns an RFC 9457 error envelope (a call that fails the tool's
input schema returns only a plain validation message) with `charged` (`no|maybe|yes`),
`next_action` (`retry`, `retry_after`, `wait`, `reauth`, `fix_input`, `reconcile`, `consent`,
`none`), `retryable`, and `docs` (`gflow://docs/<topic>`). Read the topic named in `error.docs`
rather than retrying blindly. `consent` (exit 46)
means Flow wants the account owner to accept its upload terms: ask the owner, do not retry, and
never run `gflow auth accept-upload-terms` yourself.
"""


def build_mcp_instructions(*, no_spend: bool = False) -> str:
    """Return MCP initialization ``instructions`` matching the active spend policy."""
    if no_spend:
        return _NO_SPEND_INSTRUCTIONS
    try:
        body = docs_catalog.read(docs_catalog.resolve("overview")).strip()
    except ConfigurationError:
        body = _FALLBACK_OVERVIEW
    return _MCP_PREFACE + body
