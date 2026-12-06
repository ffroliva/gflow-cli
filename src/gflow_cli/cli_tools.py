"""`gflow tools` — discover and run prompt tools (Flow "Tools" analogue)."""

from __future__ import annotations

import click
from rich.console import Console
from rich.table import Table

from gflow_cli import json_output
from gflow_cli._cli_helpers import (
    OutputFormat,
    output_format_option,
    run_with_handlers,
    spends_credits,
)
from gflow_cli.tools.registry import get_tool, iter_tools
from gflow_cli.tools.runtime import MAX_PANELS, MIN_PANELS, apply_tool
from gflow_cli.tools.spec import ToolSpec

console = Console()

#: HTTP 4xx the LLM endpoint will repeat on a re-run (a bad key, an unserved model);
#: 408 and 429 are the transient 4xx.
_REFUSED = frozenset(range(400, 500)) - {408, 429}


@click.group()
def tools() -> None:
    """Discover and run prompt tools."""


@spends_credits(False)
@tools.command("list")
@output_format_option(help="Output format (json|table|id).")
def list_tools(as_json: bool, output_format: str = "table") -> None:
    """List the prompt tools available on this install."""
    specs = iter_tools()
    if output_format == OutputFormat.ID.value:
        for s in specs:
            click.echo(s.name)
        return
    if as_json or output_format == OutputFormat.JSON.value:
        json_output.emit(
            {
                "tools": [
                    {
                        "name": s.name,
                        "title": s.title,
                        "description": s.description,
                        "category": s.category,
                        "requires_env": list(s.requires_env),
                    }
                    for s in specs
                ]
            }
        )
        return
    table = Table(title="Tools")
    for col in ("Name", "Title", "Category", "Description"):
        table.add_column(col)
    for s in specs:
        table.add_row(s.name, s.title, s.category, s.description)
    console.print(table)


@spends_credits(False)
@tools.command("show")
@click.argument("name")
def show_tool(name: str) -> None:
    """Show one prompt tool: what it does and what it needs."""
    spec = get_tool(name)
    console.print(f"[bold]{spec.title}[/bold] ({spec.name}) — {spec.category}")
    console.print(spec.description)
    if spec.requires_env:
        console.print(f"Requires env: {', '.join(spec.requires_env)}")
    if spec.config.domains:
        # A style name can exist for both image and video (e.g. "product"); show
        # the category in parentheses so the two are distinguishable.
        console.print(
            "Styles: "
            + ", ".join(
                d.name if d.category == "both" else f"{d.name} ({d.category})"
                for d in spec.config.domains
            )
        )


@spends_credits(False)
@tools.command("run")
@click.argument("name")
@click.argument("text")
@click.option("--style", default=None, help="Domain style mode (see `tools show`).")
@click.option(
    "--panels",
    type=click.IntRange(min=MIN_PANELS, max=MAX_PANELS),
    default=None,
    help="Number of storyboard panels (default 4).",
)
@output_format_option(allow_id=False, help="Output format (json|table).")
def run_tool(
    name: str,
    text: str,
    style: str | None,
    panels: int | None,
    as_json: bool,
    output_format: str = "table",
) -> None:
    """Run a prompt tool on TEXT and print the rewritten prompt."""
    run_with_handlers(
        lambda: _run_tool(name, text, style, panels, as_json, output_format),
        cli_command="tools run",
        as_json=as_json or output_format == OutputFormat.JSON.value,
        output_format=output_format,
    )


def _run_options(
    spec: ToolSpec, name: str, style: str | None, panels: int | None
) -> dict[str, str]:
    """Build the tool options from ``--style`` and ``--panels``."""
    options = {"style": style} if style else {}
    if panels is not None:
        if "panels" not in spec.options_schema:
            raise click.UsageError(
                f"tool {name!r} does not support --panels; valid options: "
                f"{sorted(spec.options_schema)}"
            )
        options["panels"] = str(panels)
    return options


async def _run_tool(
    name: str,
    text: str,
    style: str | None,
    panels: int | None,
    as_json: bool,
    output_format: str,
) -> None:
    """Run a tool inside the shared CLI error boundary."""
    spec = get_tool(name)
    result = apply_tool(spec, text, _run_options(spec, name, style, panels))
    if not result.was_expanded:
        from gflow_cli.errors import ConfigurationError, NetworkError
        from gflow_cli.tools.expander import FRAME_FAILURE

        if result.not_configured:
            raise ConfigurationError(
                detail="Prompt-tool LLM is not configured.",
                remediation_hint=(
                    "Set GFLOW_CLI_LLM_API_KEY with `gflow config set GFLOW_CLI_LLM_API_KEY`, "
                    "or configure a keyless gateway with `gflow config set "
                    "GFLOW_CLI_LLM_BASE_URL`."
                ),
            )
        if result.was_truncated:
            # A tool's own pin wins over GFLOW_CLI_LLM_MODEL (resolve_model): name the one in effect.
            model_setting = (
                f"the model pinned in the tool's definition ({spec.config.model!r})"
                if spec.config.model
                else "GFLOW_CLI_LLM_MODEL"
            )
            fewer_panels = ", or request fewer panels" if "panels" in spec.options_schema else ""
            raise NetworkError(
                detail=f"Prompt expansion failed: {result.failure_reason}.",
                charged="no",
                next_action="fix_input",
                remediation_hint=(
                    "Nothing was sent to Flow. The model hit its output token limit "
                    "(reasoning models count thinking tokens against max_tokens). "
                    f"Use a non-reasoning model in {model_setting}{fewer_panels}."
                ),
            )
        # No Flow call happens here, so nothing was charged. An endpoint that refused the
        # request (bad key, unserved model) will refuse it again; a timeout or 5xx may not.
        status = result.failure_status
        refused = status in _REFUSED
        # No status = never reached the endpoint (DNS, connection, non-JSON body); 3xx = redirected
        # away. Both point at the base URL, unless the failure was local (frame extraction).
        unreachable = result.failure_reason != FRAME_FAILURE and (
            status is None or 300 <= status < 400
        )
        if refused:
            hint = "Check GFLOW_CLI_LLM_API_KEY, GFLOW_CLI_LLM_BASE_URL and GFLOW_CLI_LLM_MODEL."
        elif unreachable:
            hint = (
                "Nothing was sent to Flow. Check that GFLOW_CLI_LLM_BASE_URL points at a "
                "reachable OpenAI-compatible endpoint, then run the tool again."
            )
        else:
            hint = "Nothing was sent to Flow. Run the tool again."
        raise NetworkError(
            detail=f"Prompt expansion failed: {result.failure_reason or 'unknown LLM error'}.",
            charged="no",
            next_action="fix_input" if refused else "retry",
            remediation_hint=hint,
        )
    if as_json or output_format == OutputFormat.JSON.value:
        json_output.emit(
            {
                "name": spec.name,
                "original": result.original,
                "expanded": result.expanded,
                "was_expanded": result.was_expanded,
            }
        )
        return
    console.print(result.expanded)
