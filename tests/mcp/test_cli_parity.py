# SPDX-License-Identifier: MIT
"""MCP↔CLI parity contract (AGENTS.md "MCP & CLI Schema Symmetry").

Every CLI leaf command must carry an explicit MCP decision: either it maps to
a registered MCP tool (``CLI_TO_MCP``) or it is deliberately exempt with a
stated reason (``_MCP_EXEMPT``). A new CLI command with neither entry fails
``test_every_cli_leaf_has_an_mcp_decision`` — forcing the parity decision at
review time instead of letting the surfaces drift apart silently
(2026-07-09 skills-audit council, Task 6).

Note on ``gflow_generate_video`` and instructions: unlike the image path, the
video pipeline (``GenerateVideoRequest`` / the worker's ``_build_video_request``)
has no instructions support — agentic-video is a deliberate typed divergence
(``drivers/agentic.py`` raises ``FlowAgentUiError``). An ``instructions`` param
on the video tool would be silently dropped, so it is intentionally absent.

Note on ``--output``/``-o`` (#411): ``out_file`` is the name and ``output`` is
deprecated (removed in a future release). Both generate tools accept either
parameter (``tools.py``) and put ``output_file`` in the task payload, which the
daemon decodes and relocates the artifact to (``worker/daemon.py``). A v0.48.0
pre-release audit removed an earlier dead param that the queue never read; the
docstring here claimed that state long after the real wiring shipped (#495).

Note on ``image t2i --jitter`` (#241): intentionally NOT mirrored on
``gflow_generate_image``. The jitter paces submissions *between prompts* in a
multi-prompt run; the MCP tool is single-prompt, so the parameter would be a
silent no-op there. An MCP agent composing several calls owns its own cadence
(or sets ``GFLOW_CLI_JITTER_RANGE`` server-side, which the batch paths honour).

Note on ``--help --json`` (#1203): deliberately no MCP twin. It is a discovery
surface for the CLI itself (the Click command tree); an MCP client discovers the
server's tools and their schemas through the protocol's own ``tools/list``. It adds
no Click option or leaf (the root group intercepts it before parsing), so it needs
no entry in the tables below. Its ``spends_credits`` decisions must agree with the
MCP spend gate: see ``test_paid_commands_agree_between_cli_and_mcp``.
"""

from __future__ import annotations

import ast
import inspect
import re
import textwrap
from collections.abc import Iterable
from pathlib import Path
from typing import Any, get_args

import click

from gflow_cli._cli_helpers import spends_credits_decision
from gflow_cli.cli import main
from gflow_cli.mcp import server as mcp_server
from tests.mcp._cli_tree import cli_leaves

# CLI leaf → MCP tool that covers it. One tool may cover several leaves when a
# parameter selects the behaviour (e.g. gflow_generate_video's ``mode``).
CLI_TO_MCP: dict[str, str] = {
    "audio narrate": "gflow_narrate",
    "voice tts": "gflow_voice_tts",
    "audio generate": "gflow_generate_audio",
    "movie run": "gflow_movie_run",
    "character list": "gflow_character_list",
    "character voices": "gflow_character_voices",
    "character show": "gflow_character_show",
    "character create": "gflow_character_create",
    "collection list": "gflow_list_collections",
    "collection create": "gflow_create_collection",
    "collection move": "gflow_move_to_collection",
    "collection rename": "gflow_rename_collection",
    "collection delete": "gflow_delete_collection",
    "credits user": "gflow_get_credits",
    "credits list": "gflow_get_credits",
    "image t2i": "gflow_generate_image",
    "image i2i": "gflow_generate_image",  # reference_images param
    "image generate": "gflow_generate_image",  # bridge verb (#1193): t2i/i2i by inputs
    "video t2v": "gflow_generate_video",  # mode="t2v"
    "video i2v": "gflow_generate_video",  # mode="i2v"
    "video r2v": "gflow_generate_video",  # mode="r2v"
    "video edit": "gflow_edit_video",
    "video generate": "gflow_generate_video",  # bridge verb (#1193): mode inferred, tool takes it
    "video extend": "gflow_extend_video",  # single-segment flow.google.com extend
    "video assemble": "gflow_video_assemble",  # local, credit-free media processing
    "video transcribe": "gflow_video_transcribe",
    "video captions": "gflow_video_captions",
    "video seam": "gflow_video_seam",
    "models": "gflow_list_models",  # bare `gflow models` is `models list` (#1196)
    "models list": "gflow_list_models",
    "models show": "gflow_list_models",  # the catalog carries every model's show detail
    "tools list": "gflow_list_tools",
    "tools show": "gflow_list_tools",  # list output carries the show detail
    "auth status": "gflow_auth_status",
    "data list projects": "gflow_list_projects",
    # Not "local catalog maintenance" like its `data` siblings: it drives a browser to
    # recover an asset the user already paid for. An agent whose generation died at the
    # download is stranded exactly as a CLI user is, so this one is NOT exempt (#865).
    "data download": "gflow_download_media",
    "data media": "gflow_show_media",
    "data stats": "gflow_usage_stats",
    "data usage": "gflow_image_usage",
    "image upscale": "gflow_upscale_image",
    "image layers": "gflow_decompose_image_layers",
    "image svg": "gflow_generate_svg_layers",
    "image pptx": "gflow_svg_to_pptx",  # local, credit-free SVG to deck
    "video upscale": "gflow_upscale_video",
    "project list": "gflow_list_projects",
    "instructions list": "gflow_instructions_list",
    "instructions add": "gflow_instructions_add",
    "instructions enable": "gflow_instructions_set_enabled",  # enabled=True
    "instructions disable": "gflow_instructions_set_enabled",  # enabled=False
    "instructions rm": "gflow_instructions_rm",
    "instructions apply": "gflow_instructions_apply",
    "instructions toggle-mode": "gflow_instructions_toggle_mode",
    "reconcile": "gflow_reconcile_task",
    "media trash": "gflow_media_trash",
    "media restore": "gflow_media_restore",
    "image upload": "gflow_upload_image",
    "feedback": "gflow_feedback",  # draft only; neither surface can file the issue (#1803)
}

# CLI leaf → reason it deliberately has NO MCP surface. "not yet ported"
# entries are backlog, not policy — moving one to CLI_TO_MCP is the upgrade
# path. Everything else is a considered exclusion.
_MCP_EXEMPT: dict[str, str] = {
    # Not a gap: the twin is a protocol method, not a tool. SEP-2663 `tasks/cancel` and
    # `gflow cancel` store the same row state through worker.queue.abort_task, and the
    # MCP side also stops a job running in its own server. What differs is the report:
    # tasks/get says cancelled plus a statusMessage, while the CLI's --json carries the
    # charged/next_action members. Both runs are tested: tests/test_cli_cancel_subprocess.py
    # and tests/mcp/test_tasks_extension.py::test_tasks_cancel_then_get_on_the_wire_per_state.
    "cancel": "twin is the MCP protocol method tasks/cancel (same abort_task, #1198)",
    # Not a gap: the twin is a resource, not a tool (a document an agent reads before
    # planning, like gflow://docs/*). tests/mcp/test_capabilities.py holds the two
    # surfaces to the same JSON document (#1197).
    "capabilities": (
        "twin is the MCP resources capabilities://self and capabilities://self/{profile} "
        "(same document, #1197, #1212)"
    ),
    "config list": "twin is the MCP resource gflow://config",
    "config get": "twin is the MCP resource gflow://config",
    "config path": "twin is the MCP resource gflow://config",
    "config set": (
        "an agent must not change the operator's spending caps, credentials or browser "
        "visibility; the operator runs `gflow config set` (#1726)"
    ),
    "config unset": (
        "an agent must not change the operator's spending caps, credentials or browser "
        "visibility; the operator runs `gflow config unset` (#1726)"
    ),
    "auth": "interactive session management — needs a human browser login flow",
    "auth list": "interactive session management",
    "auth login": "interactive session management",
    "auth open": (
        "interactive session management — opens a visible browser for manual profile actions"
    ),
    "auth logout": "interactive session management",
    # #1496: the rights affirmation is the account owner's and needs a terminal; an MCP
    # client (or an elicitation it answers) cannot prove the owner gave it.
    "auth accept-upload-terms": (
        "the rights affirmation is the account owner's and needs a terminal (#1496)"
    ),
    # Not interactive, but an agent reaches the renewal where it pays off: an expired
    # session surfaces as a credits failure, and gflow_get_credits(refresh=true) renews
    # it with the same `auth/renew.py`. Revisit if an agent needs to renew without a
    # credits read (e.g. a scheduled keep-alive over MCP).
    "auth renew": "reached over MCP as gflow_get_credits(refresh=true)",
    "auth use": "interactive session management",
    "mcp run": "the MCP server bootstrap itself",
    "mcp setup": "client-config generator for the MCP server itself",
    "serve": "HTTP/SSE service bootstrap",
    "setup": (
        "interactive onboarding of the operator's own machine: sign-in consent and assistant "
        "config writes need a person at a terminal; unattended it only runs `gflow doctor`"
    ),
    "update": (
        "self-update of the running install — the manager would replace the venv "
        "under a live `gflow mcp run` and write its output onto the JSON-RPC stdout "
        "channel; the operator runs `gflow update`. A read-only twin of `--check` "
        "would be harmless and is the upgrade path if agents ever need it"
    ),
    "run": "image-batch config runner (rows, batch:N and local-file refs) — not yet ported",
    "character rm": (
        "project character removal is CLI-only. The labs route is irreversible, "
        "and the interactive CLI confirmation has no MCP equivalent"
    ),
    "request-key": (
        "names a CLI command line: an MCP client calls a tool with typed arguments, so it "
        "has no argv spelling to put in canonical form"
    ),
    # Not a gap: MCP models documentation as resources rather than a tool (#861, #1604, #1685).
    # `gflow://docs` lists the topic index, `gflow://docs/{topic}` serves each page, and
    # `gflow://docs/{topic}/{section}` serves one `##` section (split in `gflow_cli.mcp.resources`);
    # `gflow docs --search` stays CLI-only.
    "docs": (
        "twin is the MCP resources gflow://docs, gflow://docs/{topic}, and "
        "gflow://docs/{topic}/{section} (--search stays CLI-only, #1604, #1685)"
    ),
    "data errors export": "local catalog maintenance — deliberately CLI-only (#345)",
    "data errors prune": "destructive local retention — deliberately CLI-only (#345)",
    "data list errors": "local catalog maintenance — not yet ported",
    "data list images": "local catalog maintenance — not yet ported",
    "data list profiles": "local catalog maintenance — not yet ported",
    "data list videos": "local catalog maintenance — not yet ported",
    "data prune": "destructive local cleanup — deliberately CLI-only",
    "data sync": (
        "local catalog reconciliation, not yet ported like the other data commands: on "
        "flow.google.com direct paged UpteDb title reads (#1799) and one Zzl0ze read per "
        "nameless project (#1815), on labs a browser-driving listing read (#543)"
    ),
    "telemetry status": "same state and report returned by gflow_usage_stats",
    "telemetry show": "same state and report returned by gflow_usage_stats",
    "telemetry on": "a person's choice about their own machine; an agent should not change it",
    "telemetry off": "a person's choice about their own machine; an agent should not change it",
    "doctor": (
        "interactive diagnostic; MCP tool deferred (#542). Its --composer probe has its own "
        "twin, gflow_doctor_composer (#1386), pinned by test_the_composer_probe_has_its_twin"
    ),
    "logs clean": (
        "rewrites local files in place, including the log of the MCP client that would call it; "
        "a person runs it with that client closed"
    ),
    "image batch": "batch pipelines — not yet ported",
    "video chain": "chain pipeline — not yet ported",
    "movie template": (
        "writes a starter movie.toml locally; an MCP caller reads the manifest format at "
        "gflow://docs/movie and passes the manifest to gflow_movie_run"
    ),
    "project create": "project management — not yet ported",
    "project rename": "project management — not yet ported",
    "project show": "project management — not yet ported",
    "scene create": "scene tooling — not yet ported",
    "scene show": "scene tooling — not yet ported",
    "tools run": "standalone tool run — exercised via the `tools` param on the generate tools",
}


def _cli_leaves() -> set[str]:
    """Every invokable CLI path, from the walker `--help --json` uses (one surface)."""
    return cli_leaves(main)


def _command(path: str) -> click.Command:
    cmd: Any = main
    for part in path.split():
        cmd = cmd.commands[part]
    return cmd


#: Leaves whose MCP twin carries only the leaf's credit-free path, so the leaf spends
#: and the tool does not. The --no-spend gate must keep the tool.
_FREE_TWIN_OF_A_SPENDING_LEAF: dict[str, str] = {
    "character create": (
        "--image generates nothing; face_prompt spends image quota, never credits, and the "
        "tool refuses it itself under --no-spend, so the gate keeps the free file path (#1587)"
    ),
    "image upscale": (
        "--scale 2k is 0 credits, while --scale 4k and --scale 8k may spend credits; "
        "gflow_upscale_image stays registered and refuses non-2k scales per call under "
        "--no-spend (#1688, #2129, #2131)"
    ),
    "voice tts": (
        "edge is free while elevenlabs spends ElevenLabs credits; gflow_voice_tts stays "
        "registered and refuses provider='elevenlabs' per call under --no-spend (#2103)"
    ),
    "audio narrate": (
        "deprecated alias of voice tts; gflow_narrate stays registered and refuses "
        "provider='elevenlabs' per call under --no-spend (#2103)"
    ),
}


def test_paid_commands_agree_between_cli_and_mcp() -> None:
    # A CLI command marked as spending must map to a tool the MCP --no-spend gate removes.
    disagree = {
        leaf: (spends_credits_decision(_command(leaf)), tool)
        for leaf, tool in CLI_TO_MCP.items()
        if leaf not in _FREE_TWIN_OF_A_SPENDING_LEAF
        and spends_credits_decision(_command(leaf)) != (tool in mcp_server._SPEND_TOOLS)
    }
    assert not disagree, f"spends_credits disagrees with mcp.server._SPEND_TOOLS: {disagree}"


def test_every_cli_leaf_has_an_mcp_decision() -> None:
    leaves = _cli_leaves()
    undecided = leaves - set(CLI_TO_MCP) - set(_MCP_EXEMPT)
    assert not undecided, (
        f"CLI commands with no MCP decision: {sorted(undecided)}. "
        "Add each to CLI_TO_MCP (and register the tool) or to _MCP_EXEMPT "
        "with a reason — see AGENTS.md 'MCP & CLI Schema Symmetry'."
    )


def test_a_free_twin_of_a_spending_leaf_is_a_spending_leaf_and_a_free_tool() -> None:
    for leaf in _FREE_TWIN_OF_A_SPENDING_LEAF:
        assert spends_credits_decision(_command(leaf)) is True, leaf
        assert CLI_TO_MCP[leaf] not in mcp_server._SPEND_TOOLS, leaf


def test_the_composer_probe_has_its_twin(mcp_server: Any) -> None:
    from gflow_cli.api.transports._mc_agent_mode import ComposerVerdict

    # `doctor` stays exempt as a whole; its opt-in browser probe is not (#1386).
    assert {"composer_project", "profile"} <= _leaf_params("doctor")
    tool = mcp_server._tool_manager._tools["gflow_doctor_composer"]
    assert {"project", "profile"} <= _tool_params(tool.fn)
    option = next(p for p in _command("doctor").params if p.name == "composer_project")
    assert isinstance(option, click.Option)
    for help_text in (option.help, tool.description):
        assert set(get_args(ComposerVerdict)) <= set(re.findall(r"\w+", help_text or ""))


def test_no_leaf_is_both_mapped_and_exempt() -> None:
    both = set(CLI_TO_MCP) & set(_MCP_EXEMPT)
    assert not both, f"Ambiguous parity decision (mapped AND exempt): {sorted(both)}"


def test_no_stale_parity_entries() -> None:
    # A renamed/removed CLI command must not leave a dangling decision behind.
    leaves = _cli_leaves()
    stale = (set(CLI_TO_MCP) | set(_MCP_EXEMPT)) - leaves
    assert not stale, f"Parity entries for CLI commands that no longer exist: {sorted(stale)}"


def test_mapped_tools_are_registered(mcp_server: Any) -> None:
    registered = set(mcp_server._tool_manager._tools)
    missing = set(CLI_TO_MCP.values()) - registered
    assert not missing, f"CLI_TO_MCP references unregistered MCP tools: {sorted(missing)}"


def test_conftest_imports_every_module_the_server_registers() -> None:
    """tests/mcp/conftest.py imports the registering modules by hand; keep it equal to startup.

    A module that ``_register_surfaces()`` imports but conftest does not is imported later
    by whichever test touches it, possibly under a patched server, and the parity test
    above then fails depending on test order. Compared from source, so the result does not
    depend on what an earlier test already imported.
    """
    from gflow_cli.mcp import server as server_module

    register = server_module._register_surfaces  # pyright: ignore[reportPrivateUsage]
    source = textwrap.dedent(inspect.getsource(register))
    registered = _mcp_modules(ast.walk(ast.parse(source)))
    assert registered, "no gflow_cli.mcp import found in _register_surfaces(); update this test"
    # Module level only: an import inside the fixture runs too late to beat a patched server.
    conftest = Path(__file__).with_name("conftest.py").read_text(encoding="utf-8")
    missing = sorted(registered - _mcp_modules(ast.parse(conftest).body))
    assert not missing, f"import these at module level in tests/mcp/conftest.py: {missing}"


def _mcp_modules(nodes: Iterable[ast.AST]) -> set[str]:
    """The ``gflow_cli.mcp.X`` modules named by either import form among ``nodes``."""
    found: set[str] = set()
    for node in nodes:
        if isinstance(node, ast.Import):
            found |= {a.name for a in node.names if a.name.startswith("gflow_cli.mcp.")}
        elif isinstance(node, ast.ImportFrom) and node.module == "gflow_cli.mcp":
            found |= {f"gflow_cli.mcp.{a.name}" for a in node.names}
    return found


# --- Option-level parity ------------------------------------------------------
#
# The leaf-level checks above are satisfied by a *mapping*. They stay green while a
# CLI option never reaches the tool -- which is how `--reference-entity` came to exist
# on four leaves with no MCP equivalent anywhere (#689), leaving the identity axis
# silently CLI-only. AGENTS.md § "MCP parity is a law" is the rule; this is its teeth.

#: CLI concerns an MCP tool structurally cannot have -- presentation and local-file
#: plumbing. A tool returns structured data to a caller; it does not format or redirect.
_CLI_ONLY_PARAMS: frozenset[str] = frozenset(
    {
        "as_json",  # MCP always returns structured data
        "json_alias",  # CLI --json alias for -o json (#1158)
        "output_format",  # MCP always returns structured data (#1158)
        "out",
        "out_dir",
        "read_stdin",
        "prompts_file",  # shell-input plumbing
        "transport",  # operator concern
        "jitter_spec",  # pacing knob for shell loops (#241)
    }
)

#: CLI name -> MCP name where one concept is deliberately spelled differently. Checked
#: as "either spelling satisfies parity", because a rename is per-tool: `refs` means
#: `reference_images` on the generate tools but stays `refs` on instructions_add.
#: Keep this small -- a rename with no reason is drift, not translation.
_PARAM_ALIASES: dict[str, str] = {
    "project_id": "project",
    "refs": "reference_images",
    "tool_specs": "tools",
    "image": "initial_frame",
    "enable_mode": "enabled",  # CLI --enable-mode / tool `enabled`: same switch
    "disabled": "enabled",
    "output_file": "out_file",  # --out-file PATH (#1158)
    "yes": "confirm",  # CLI --yes confirmation flag -> MCP confirm boolean (#1363)
}

#: "<leaf>:<cli param>" -> why the tool does not carry it. A GAP entry is a tracked
#: admission, NOT an exemption: it exists so a known hole cannot widen unnoticed.
#: Per-leaf renames, scoped so they cannot hide a gap on any other command.
_LEAF_PARAM_ALIASES: dict[str, str] = {
    # The CLI takes N prompts for a chained run; the tool drives one segment, one prompt.
    "video extend:prompts": "prompt",
    # --continue-on-error/--fail-fast is one switch; the tool names its fail-fast side.
    "movie run:continue_on_error": "fail_fast",
    "movie run:out_dir_override": "out_dir",
}

_OPTION_EXEMPT: dict[str, str] = {
    "data media:check": "the --check form is its own tool, gflow_check_media",
    "audio narrate:text_file": "reads a local file; the tool takes the text directly",
    "voice tts:text_file": "reads a local file; the tool takes the text directly",
    "image t2i:prompts": "multi-prompt fan-out is a batch concern; `image batch` is exempt too",
    "image t2i:continue_on_error": "batch-only semantics — see `image t2i:prompts`",
    "image generate:prompts": "resolves to `image t2i`; same reason as `image t2i:prompts`",
    "image generate:continue_on_error": "resolves to `image t2i`; batch-only semantics",
    "instructions apply:file": "reads a local file; the tool takes the text directly",
    "tools show:name": "coarse mapping — one MCP tool lists and shows; the name is its filter",
    "models show:model_id": (
        "coarse mapping — gflow_list_models returns every model; the id is its filter (#1196)"
    ),
    "video i2v:end_image_deprecated": "deprecated alias retained for CLI compatibility only",
    "video t2v:no_max_credits": "CLI clears env default; MCP omission cannot (docs/MCP.md)",
    "video i2v:no_max_credits": "CLI clears env default; MCP omission cannot (docs/MCP.md)",
    "video r2v:no_max_credits": "CLI clears env default; MCP omission cannot (docs/MCP.md)",
    "video edit:no_max_credits": "CLI clears env default; MCP omission cannot (docs/MCP.md)",
    "video generate:no_max_credits": "CLI clears env default; MCP omission cannot (docs/MCP.md)",
    "video extend:no_max_credits": "CLI clears env default; MCP omission cannot (docs/MCP.md)",
    "video extend:segments": "multi-segment chains are not ported to flow.google.com yet; "
    "the MCP tool drives one segment",
    "video extend:jitter": "pacing between chained segments; the MCP tool drives one segment",
    "video extend:scene_id": "an existing scene is not ported to flow.google.com yet",
    "video extend:resume_from": "a scene resume handle is not ported to flow.google.com yet",
    "video extend:seed": "a fixed seed is not ported to flow.google.com yet",
    "video extend:yes": "CLI interactive cost-confirmation bypass; MCP tools are non-interactive",
    "video extend:dry_run": "CLI plan-preview flag; MCP tools execute or return validation errors",
    "character create:model": "nano2 is the only model the CLI offers there; it refuses the "
    "retired nanopro (#1908, #2068)",
    "movie run:dry_run": "prints a plan to the terminal; an MCP caller reads the manifest itself",
    "movie run:stitch": "a local ffmpeg preview, not a deliverable; join clips with video assemble",
    "movie run:no_max_credits": "gflow_movie_run requires a cap for the whole run (#1459)",
}


def _leaf_params(path: str) -> set[str]:
    """Click parameter names for one CLI leaf."""
    cmd: Any = main
    for part in path.split():
        cmd = cmd.commands[part]
    return {p.name for p in cmd.params if p.name}


def _tool_params(fn: Any) -> set[str]:
    """Declared parameter names of a registered MCP tool, unwrapping decorators."""
    while hasattr(fn, "__wrapped__"):
        fn = fn.__wrapped__
    return set(inspect.signature(fn).parameters) - {"self"}


def test_every_cli_option_reaches_its_mcp_tool(mcp_server: Any) -> None:
    """A mapped leaf's options must exist on the tool, be CLI-only, or be recorded.

    This is the check command-level parity cannot make. Its first run found #689.
    """
    unmirrored: list[str] = []
    for leaf, tool in sorted(CLI_TO_MCP.items()):
        # Read the registry, not `tools`: tools in their own modules were silently skipped.
        registered = mcp_server._tool_manager._tools.get(tool)
        if registered is None:
            continue  # test_mapped_tools_are_registered owns that failure
        tool_params = _tool_params(registered.fn)
        for raw in sorted(_leaf_params(leaf) - _CLI_ONLY_PARAMS):
            candidates = {
                raw,
                _PARAM_ALIASES.get(raw, raw),
                _LEAF_PARAM_ALIASES.get(f"{leaf}:{raw}", raw),
            }
            if candidates & tool_params or f"{leaf}:{raw}" in _OPTION_EXEMPT:
                continue
            unmirrored.append(f"{leaf} --{raw.replace('_', '-')} -> {tool}")
    assert not unmirrored, (
        "CLI options with no MCP equivalent and no recorded reason:\n  "
        + "\n  ".join(unmirrored)
        + "\n\nAGENTS.md: MCP parity is a law. Mirror the option onto the tool, or add it "
        "to _OPTION_EXEMPT with a reason (a GAP entry must carry an issue number)."
    )


def test_no_stale_option_exemptions() -> None:
    """An exemption that no longer describes reality is worse than none."""
    stale: list[str] = []
    for key in sorted(_OPTION_EXEMPT):
        leaf, _, param = key.rpartition(":")
        if leaf not in CLI_TO_MCP:
            stale.append(f"{key} (leaf is no longer mapped)")
        elif param not in _leaf_params(leaf):
            stale.append(f"{key} (CLI option no longer exists)")
    assert not stale, f"Stale option exemptions: {stale}"


def test_every_recorded_gap_carries_an_issue() -> None:
    """A GAP is an admission with an owner. Without an issue it is just an excuse."""
    untracked = [
        k for k, why in _OPTION_EXEMPT.items() if "GAP" in why and not re.search(r"#\d+", why)
    ]
    assert not untracked, f"GAP exemptions with no tracking issue: {untracked}"


#: #1808: entry points that create or rename a project or character through a parameter
#: other than ``project_name`` (every ``project_name`` is found by name).
_NAME_RULE_LEAVES = {"project create", "project rename", "character create", "movie run"}
_NAME_RULE_TOOLS = {"gflow_character_create", "gflow_movie_run"}


def test_every_value_that_names_a_new_project_or_character_obeys_the_name_rule(
    mcp_server: Any,
) -> None:
    """Each such CLI leaf and MCP tool is exercised with a refused value, through its surface.

    The surface tests assert exit 2 and ``bad-parameter`` (CLI) and the MCP envelope, so a
    leaf or tool listed here is proven to call the rule; one missing here is unchecked.
    """
    from tests.cli.test_name_rule_surfaces import _SURFACES as CLI_CHECKED
    from tests.mcp.test_name_rule_tools import SURFACES as MCP_CHECKED

    leaves = {
        leaf for leaf in _cli_leaves() if "project_name" in _leaf_params(leaf)
    } | _NAME_RULE_LEAVES
    tools = {
        name
        for name, registered in mcp_server._tool_manager._tools.items()
        if "project_name" in _tool_params(registered.fn)
    } | _NAME_RULE_TOOLS
    assert sorted(leaves - set(CLI_CHECKED)) == [], "add these to test_name_rule_surfaces.py"
    assert sorted(tools - set(MCP_CHECKED)) == [], "add these to test_name_rule_tools.py"
