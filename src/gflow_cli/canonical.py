# SPDX-License-Identifier: MIT
"""One canonical form, and one key, for a generation request however it was typed.

A caller that retries generations has to know whether two command lines ask Flow for the
same thing. Comparing argv does not say: a start frame can be positional or
``--initial-frame``, ``--end-image`` is ``--end-frame``, ``video generate`` is ``video i2v``,
``omni-1.2`` is ``omni-1.2-flash``, and i2v without ``--model`` is veo-lite.
:func:`canonicalize_argv` reads a command line with the real Click tree and applies the same
rules the command body applies, so those rules live in this package only.

What the key promises: **equal keys mean equal commands. Different keys do not prove different
requests.** The state of Flow and the project at run time is not in the key. In particular:

* A local file counts by its bytes and a media id by its value, so an image and the media id
  it got when uploaded differ.
* An option left out stays out when Flow picks its value (the model of a bare ``video t2v``),
  so it differs from naming that value.
* The account and the project are not part of the key (:data:`OMITTED_PARAMS`). A media id, an
  entity id or an ``@Name`` mention only means something in its own project, so a caller that
  uses those across projects adds the project itself.
* ``video extend`` continues from the last clip the scene has when it runs, so the same command
  line run twice has one key and can extend two different clips.
* ``--tool`` is refused: the prompt Flow gets then depends on a tool file and an LLM's answer.
* The key is for comparing requests now, not for storing: a gflow release may change it.

It is not an idempotency token: gflow and Flow never look at it, and a second submit is a
second, separately charged generation. The MCP tools take a caller's own ``idempotency_key``
for that (``gflow_cli.mcp.idempotency``); the CLI has no equivalent (#2238).
"""

from __future__ import annotations

import copy
import hashlib
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import click

from gflow_cli import telemetry
from gflow_cli._cli_helpers import BridgeCommand
from gflow_cli.api.image import Model
from gflow_cli.api.video import I2V_DEFAULT_MODEL, VideoModel, is_media_uuid
from gflow_cli.config import UiMode, resolve_ui_mode

SCHEMA_VERSION = 1

#: Parameters left out of the key: which account and project, which browser or transport, the
#: spending guard, pacing, and where or how the result is written. ``ui_mode`` is the exception
#: for images: see :func:`_agentic`.
OMITTED_PARAMS = frozenset(
    {
        "browser_visibility",
        "collection",
        "continue_on_error",
        "dry_run",
        "jitter",
        "jitter_spec",
        "json_alias",
        "max_credits",
        "no_max_credits",
        "out",
        "out_dir",
        "output_file",
        "output_format",
        "profile",
        "project_id",
        "project_name",
        "transport",
        "ui_mode",
        "yes",
    }
)

#: Options no key can cover: what they make Flow receive is not on the command line.
REFUSED_PARAMS = frozenset({"tool_specs"})
#: Context metadata key :func:`_parse` records ``expose_value=False`` options under; they
#: never reach ``ctx.params`` but still count for the idempotency fingerprint.
_CONTEXT_ONLY_META = "_canonical_context_only"


@dataclass(frozen=True)
class CanonicalRequest:
    """A generation request in canonical form.

    ``path`` is the mode verb that runs (never the ``generate`` bridge), ``params`` the
    options that decide what is generated, and ``sha256`` the key over both.
    """

    path: str
    params: dict[str, Any]
    sha256: str

    def as_dict(self) -> dict[str, Any]:
        """The ``gflow request-key --json`` document."""
        return {
            "schema": SCHEMA_VERSION,
            "path": self.path,
            "params": self.params,
            "sha256": self.sha256,
        }


def canonical_request_and_args(argv: Sequence[str]) -> tuple[CanonicalRequest, dict[str, Any]]:
    """The canonical request and the command options Click parsed for it (#2238).

    ``canonicalize_argv`` returns only the request; ``--idempotency-key`` also hashes the
    parsed options, which cover what the request key omits (output path, project, transport).
    """
    path, command, args = _resolve(argv)
    given = _parse(path, command, args)
    return _canonical_request(path, given), given


def canonicalize_argv(argv: Sequence[str]) -> CanonicalRequest:
    """The canonical form of the generation *argv* asks for (without the leading ``gflow``).

    Runs nothing: no browser, no network, no profile. It reads the local media files the
    command line names, and for an image the UI mode setting (``GFLOW_CLI_UI_MODE``). It does
    not check that the command or Flow would accept the request.

    Raises:
        click.UsageError: *argv* does not parse, names a missing file, uses ``--tool``, or is
            not one generation (see :data:`SUPPORTED`).
    """
    return canonical_request_and_args(argv)[0]


def _canonical_request(path: str, given: dict[str, Any]) -> CanonicalRequest:
    params = {k: v for k, v in given.items() if k not in OMITTED_PARAMS}
    _NORMALIZERS[path](params)
    if path.startswith("image ") and _agentic(given):
        params["ui_mode"] = UiMode.AGENTIC.value
    for name in ("initial_frame", "end_frame"):
        if params.get(name) is not None:
            params[name] = _media(params[name])
    if "source" in params:
        params["source"] = _media(params["source"], in_home=True)
    if "refs" in params:  # only `image i2i` takes an id there; elsewhere it is a file's name
        params["refs"] = [_media(ref, or_id=path == "image i2i") for ref in params["refs"]]
    # An unset option is left out, so a release that adds one keeps the existing keys.
    params = {k: v for k, v in sorted(params.items()) if not _unset(v)}
    params = json.loads(json.dumps(params))  # tuples and str enums -> plain JSON
    body = json.dumps({"path": path, "params": params}, sort_keys=True, separators=(",", ":"))
    return CanonicalRequest(path, params, hashlib.sha256(body.encode()).hexdigest())


def _resolve(argv: Sequence[str]) -> tuple[str, click.Command, list[str]]:
    """The mode verb *argv* runs, its path and its own arguments."""
    from gflow_cli.cli import hoist_global_options, main

    argv = hoist_global_options(main, list(argv))
    _check_groups(main, argv)
    path, command, args = telemetry.resolve_command(main, argv)
    if isinstance(command, BridgeCommand):
        mode, _why = command.route(_parse(path, command, args))
        path, command = f"{path.rsplit(' ', 1)[0]} {mode.name}", mode
    if path not in SUPPORTED:
        named = f"`gflow {path}`" if command is not main else f"{' '.join(argv)!r}"
        msg = f"{named} is not one generation command; a key exists for: {_listed(SUPPORTED)}."
        raise click.UsageError(msg)
    return path, command, args


def _check_groups(root: click.Group, argv: Sequence[str]) -> None:
    """Refuse what the groups before the command would: ``resolve_command`` skips their options."""
    group: click.Command | None = root
    name, rest = "gflow", list(argv)
    while isinstance(group, click.Group):
        ctx = click.Context(group, info_name=name, **group.context_settings)
        given, rest, _order = group.make_parser(ctx).parse_args(rest)
        for param in group.get_params(ctx):
            if not param.expose_value and given.get(param.name or ""):  # --help, --version
                msg = f"{max(param.opts, key=len)} prints text; it does not generate anything."
                raise click.UsageError(msg, ctx=ctx)
        if given.get("env_file") is not None:  # its settings would not reach the key
            msg = "Put --env-file before request-key, so that its settings are the ones read."
            raise click.UsageError(msg, ctx=ctx)
        if not rest:
            return
        name, group = f"{name} {rest[0]}", group.commands.get(rest[0])
        rest = rest[1:]


def _parse(path: str, command: click.Command, args: list[str]) -> dict[str, Any]:
    """*command*'s own parse of *args*, without what running the omitted options would do.

    The callback of ``--browser-visibility`` changes a process-wide setting and that of
    ``--tool`` reads the user's tool files, so the omitted and refused options are read without
    theirs. Options with ``expose_value=False`` never reach ``ctx.params``; their value is
    recorded instead, so the idempotency fingerprint still tells them apart.
    """
    command = copy.copy(command)
    inert = OMITTED_PARAMS | REFUSED_PARAMS
    command.params = [_inert(p) if p.name in inert else p for p in command.params]
    ctx = click.Context(command, info_name=f"gflow {path}", **command.context_settings)
    ahead = args[: args.index("--")] if "--" in args else args
    if asked := next((a for a in ahead if a in ctx.help_option_names), None):
        msg = f"{asked} prints help; it does not generate anything."
        raise click.UsageError(msg, ctx=ctx)
    with ctx.scope(cleanup=False):
        command.parse_args(ctx, list(args))
    if ctx.params.get("tool_specs"):
        msg = (
            "--tool has no key: an LLM rewrites the prompt when the command runs. Rewrite it first "
            "with `gflow tools run`, then use the new prompt without --tool."
        )
        raise click.UsageError(msg, ctx=ctx)
    given = dict(ctx.params)
    given.update(ctx.meta.get(_CONTEXT_ONLY_META) or {})
    return given


def _capture_context_only(ctx: click.Context, param: click.Parameter, value: Any) -> Any:
    """Record a context-only option's value; its real callback has side effects."""
    if param.name and not _unset(value):
        captured: dict[str, Any] = ctx.meta.setdefault(_CONTEXT_ONLY_META, {})
        captured[param.name] = value
    return value


def _inert(param: click.Parameter) -> click.Parameter:
    param = copy.copy(param)
    param.callback = None if param.expose_value else _capture_context_only
    return param


def _media(value: str | Path, *, or_id: bool = True, in_home: bool = False) -> dict[str, str]:
    """A media argument by what it is: a Flow media id, or a local file's bytes.

    *or_id* and *in_home* say whether the command takes an id there and expands ``~``.
    """
    text = str(value)
    if or_id and is_media_uuid(text):
        return {"media_id": text.lower()}
    try:
        path = Path(text).expanduser() if in_home else Path(text)
        if path.is_file():  # False for a pipe, which reading would drain
            with path.open("rb") as file:
                return {"sha256": hashlib.file_digest(file, "sha256").hexdigest()}
    except (OSError, ValueError, RuntimeError):  # unreadable, a NUL, or no such home
        pass
    msg = f"{text!r} is neither a media id nor a readable file."
    raise click.UsageError(msg)


def _unset(value: object) -> bool:
    return value is None or value is False or value in ((), [], "")


def _listed(paths: frozenset[str]) -> str:
    return ", ".join(sorted(paths))


def _agentic(given: dict[str, Any]) -> bool:
    """Whether an image command asks for Flow's agentic UI, by the flag, ``-i`` or the settings.

    The agentic driver can send a reworded prompt that names no model, so that is another
    request. The Gemini API has no UI.
    """
    if given["provider"].lower() == "gemini":
        return False
    mode = resolve_ui_mode(given["ui_mode"])
    if given["instructions"] and mode is UiMode.CLASSIC:
        msg = "The classic UI is incompatible with -i (instructions need the agentic UI)."
        raise click.UsageError(msg)
    return bool(given["instructions"]) or mode is UiMode.AGENTIC


def _image(params: dict[str, Any]) -> None:
    params["model"] = Model.from_cli(params["model"]).value


def _t2i(params: dict[str, Any]) -> None:
    prompts = params.pop("prompts")
    if params.pop("prompts_file") is not None or params.pop("read_stdin") or len(prompts) != 1:
        msg = "A key covers one prompt: give exactly one PROMPT, not a list, a file or stdin."
        raise click.UsageError(msg)
    params["prompt"] = prompts[0]
    _image(params)


def _video(params: dict[str, Any]) -> None:
    model = VideoModel.from_cli(params["model"])
    params["model"] = model.value if model is not None else None
    if params.get("duration") is not None:
        params["duration"] = int(params["duration"])


def _i2v(params: dict[str, Any]) -> None:
    from gflow_cli.cli_video import _resolve_i2v_args  # pyright: ignore[reportPrivateUsage]

    params["initial_frame"], params["prompt"] = _resolve_i2v_args(
        params.pop("image"), params["prompt"], params["initial_frame"]
    )
    deprecated = params.pop("end_image_deprecated")
    if params["end_frame"] is None:
        params["end_frame"] = deprecated
    _video(params)
    params["model"] = params["model"] or I2V_DEFAULT_MODEL.value


def _extend(params: dict[str, Any]) -> None:
    params["scene_id"] = params.pop("resume_from") or params["scene_id"]
    if params["segments"] is None:
        params["segments"] = len(params["prompts"])


_NORMALIZERS: dict[str, Callable[[dict[str, Any]], None]] = {
    "image t2i": _t2i,
    "image i2i": _image,
    "video t2v": _video,
    "video i2v": _i2v,
    "video r2v": _video,
    "video edit": _video,
    "video extend": _extend,
}

#: The commands a key exists for. The bridge verbs (``image generate``, ``video generate``)
#: resolve to one of these.
SUPPORTED = frozenset(_NORMALIZERS)
