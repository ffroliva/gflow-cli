"""CLI output glue for image generation through the Gemini API."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

import click
from rich.console import Console

from gflow_cli import json_output
from gflow_cli._cli_helpers import OutputFormat, print_result_warnings, run_with_handlers
from gflow_cli.api.image import PARTIAL_RESULT_EXIT_CODE, GenerateImageRequest
from gflow_cli.config import get_settings
from gflow_cli.errors import ConfigurationError, GFlowError
from gflow_cli.services.api_image_generation import generate_api_images
from gflow_cli.services.image_generators.gemini import gemini_image_provider

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from gflow_cli.api.image import ImageRef
    from gflow_cli.services.api_image_generation import ApiImageOutcome


def provider_option() -> Any:
    """The shared Flow-default provider option for t2i and i2i."""
    return click.option(
        "--provider",
        type=click.Choice(("flow", "gemini"), case_sensitive=False),
        default="flow",
        show_default=True,
        help="Gemini is billed to your API key.",
    )


def refuse_gemini_options(**options: object) -> None:
    """Reject Flow-only switches before resolving a profile or making a client."""
    if browser_visibility_was_set():
        options["browser_visibility"] = True
    ctx = click.get_current_context(silent=True)
    command = f"image {ctx.info_name}" if ctx is not None else "image t2i"
    as_json = bool(ctx.params.get("as_json")) if ctx is not None else False
    output_format = str(ctx.params.get("output_format", "table")) if ctx is not None else "table"
    for name, value in options.items():
        if value:
            option = (
                "multiple positional prompts"
                if name == "prompts"
                else f"--{name.replace('_', '-')}"
            )
            message = f"{option} is not available with --provider gemini."

            async def refuse(detail: str = message) -> None:
                raise ConfigurationError(detail, charged="no", next_action="fix_input")

            run_with_handlers(
                refuse,
                cli_command=command,
                as_json=as_json or output_format == OutputFormat.JSON.value,
                output_format=output_format,
            )


def browser_visibility_was_set() -> bool:
    """The shared visibility option is hidden from callback kwargs."""
    ctx = click.get_current_context(silent=True)
    if ctx is None:
        return False
    source = ctx.get_parameter_source("browser_visibility")
    return source == click.core.ParameterSource.COMMANDLINE


def run_gemini_image(
    *,
    command: str,
    request: Callable[[], GenerateImageRequest],
    count: int,
    out: Path | None,
    output_file: Path | None,
    as_json: bool,
    output_format: str,
    references: Sequence[ImageRef | Path] | None = None,
) -> None:
    """Run the shared use case and render its result in the CLI's image format.

    ``request`` builds the request inside the error handlers, so a refused input is a
    typed error and not a traceback."""
    is_json = as_json or output_format == OutputFormat.JSON.value
    run_with_handlers(
        lambda: _run(
            command=command,
            request=request,
            count=count,
            out=out,
            output_file=output_file,
            as_json=is_json,
            output_format=output_format,
            references=references,
        ),
        cli_command=command,
        as_json=is_json,
        output_format=output_format,
    )


async def _run(
    *,
    command: str,
    request: Callable[[], GenerateImageRequest],
    count: int,
    out: Path | None,
    output_file: Path | None,
    as_json: bool,
    output_format: str,
    references: Sequence[ImageRef | Path] | None,
) -> None:
    try:
        built = request()
    except ValueError as exc:
        raise ConfigurationError(str(exc), charged="no", next_action="fix_input") from None
    settings = get_settings()
    provider = gemini_image_provider(settings)
    try:
        outcome = await generate_api_images(
            provider,
            built,
            count=count,
            out=out,
            output_file=output_file,
            settings=settings,
            command=command,
            references=references,
        )
    except (KeyboardInterrupt, asyncio.CancelledError):
        click.echo(
            "The Gemini API call may have been charged; reconcile key usage before retrying.",
            err=True,
        )
        raise
    _render(outcome, command, built, count, as_json, output_format)


def _render(
    outcome: ApiImageOutcome,
    command: str,
    request: GenerateImageRequest,
    count: int,
    as_json: bool,
    output_format: str,
) -> None:
    payload = json_output.image_result(
        command=command,
        project_id="",
        model=request.model.value,
        images=outcome.images,
        saved_paths=outcome.saved_paths,
        requested=count,
        ref_count=(
            len(request.refs) + len(request.ref_paths)
            if request.refs or request.ref_paths
            else None
        ),
        warnings=outcome.warnings,
    )
    payload.update(provider="gemini", project_id=None, route="api")
    if outcome.error is not None:
        _render_partial(payload, outcome, outcome.error, as_json, output_format)
    else:
        _render_success(outcome, payload, as_json, output_format)


def _render_partial(
    payload: dict[str, Any],
    outcome: ApiImageOutcome,
    error: GFlowError,
    as_json: bool,
    output_format: str,
) -> None:
    error_details = json_output.error_payload(error)["error"]
    payload.update(
        error=error_details,
        partial=True,
        requested=outcome.requested,
        returned=len(outcome.images),
        **{key: error_details[key] for key in ("charged", "next_action") if key in error_details},
    )
    if as_json:
        json_output.emit(payload)
    else:
        if output_format == OutputFormat.ID.value:
            for image in outcome.images:
                click.echo(image.media_name)
        else:
            for path in outcome.saved_paths:
                click.echo(f"Saved: {path}")
        print_result_warnings(Console(stderr=True), outcome.warnings)
        click.echo(f"Generated {len(outcome.images)} image(s); {error}", err=True)
        click.echo(
            f"charged: {error.charged}; next action: {error.next_action}",
            err=True,
        )
        if error.remediation_hint:
            click.echo(error.remediation_hint, err=True)
    sys.exit(PARTIAL_RESULT_EXIT_CODE)


def _render_success(
    outcome: ApiImageOutcome,
    payload: dict[str, Any],
    as_json: bool,
    output_format: str,
) -> None:
    if as_json:
        json_output.emit(payload)
    elif output_format == OutputFormat.ID.value:
        for image in outcome.images:
            click.echo(image.media_name)
    else:
        for path in outcome.saved_paths:
            click.echo(f"Saved: {path}")
        print_result_warnings(Console(stderr=True), outcome.warnings)
