"""Opt-in single-scene video workflow in an owner-approved Chrome tab."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import tempfile
import time
import uuid
from contextlib import nullcontext
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import click

from gflow_cli._cli_helpers import spends_credits
from gflow_cli.chrome_batch_guard import CreditLimitError, RenderGuard, read_credit_quote
from gflow_cli.chrome_devtools_mcp import call_tool, chrome_session, run_chrome
from gflow_cli.cli_existing_chrome import find_mcp_page

if TYPE_CHECKING:
    from collections.abc import Iterator

    from mcp import ClientSession


if TYPE_CHECKING:
    from typing import BinaryIO


def nodes(tree: dict[str, Any]) -> Iterator[dict[str, Any]]:
    yield tree
    for child in tree.get("children", []):
        if isinstance(child, dict):
            yield from nodes(cast("dict[str, Any]", child))


def unique_node(tree: dict[str, Any], role: str, name: str) -> str:
    matches = [
        node
        for node in nodes(tree)
        if node.get("role") == role
        and node.get("name") == name
        and isinstance(node.get("id"), str)
        and not node.get("disabled")
    ]
    if len(matches) != 1:
        raise ValueError(f"Expected one enabled {role} named {name!r}; found {len(matches)}.")
    return cast("str", matches[0]["id"])


def video_tiles(tree: dict[str, Any]) -> dict[str, str]:
    """Use visible Flow thumbnail and card name, never an old card or a hidden URL."""
    result: dict[str, str] = {}
    for node in nodes(tree):
        name, uid = node.get("name"), node.get("id")
        if node.get("role") not in ("generic", "group", "button"):
            continue
        if not isinstance(name, str) or not name or not isinstance(uid, str):
            continue
        if any(
            child.get("role") in ("image", "img")
            and child.get("name") == "Generated video thumbnail"
            for child in nodes(node)
        ):
            if name in result:
                raise ValueError("Video card names are ambiguous; cannot identify the new result.")
            result[name] = uid
    return result


def download_state(directory: Path) -> dict[str, tuple[int, int]]:
    return {
        p.name: (p.stat().st_size, p.stat().st_mtime_ns)
        for p in directory.iterdir()
        if p.is_file() and p.suffix.lower() == ".mp4"
    }


def publish_download(source: BinaryIO, output: Path) -> None:
    """Copy the finished file before publishing its final name without overwriting."""
    with tempfile.NamedTemporaryFile(
        prefix=".gflow-download-", dir=output.parent, delete=False
    ) as dst:
        temporary = Path(dst.name)
        try:
            shutil.copyfileobj(source, dst)
            dst.flush()
            os.fsync(dst.fileno())
            os.link(temporary, output)
        finally:
            temporary.unlink(missing_ok=True)


async def copy_new_download(
    directory: Path,
    output: Path,
    baseline: dict[str, tuple[int, int]],
    *,
    timeout: float = 120,
    interval: float = 1,
) -> None:
    """Copy one new stable MP4 without overwriting either the source or destination."""
    if output.exists():
        raise FileExistsError(f"Output already exists: {output}")
    deadline = time.monotonic() + timeout
    previous: tuple[str, tuple[int, int]] | None = None
    while time.monotonic() < deadline:
        state = download_state(directory)
        changed = [(name, stat) for name, stat in state.items() if name not in baseline]
        if any(state.get(name) != value for name, value in baseline.items()):
            raise ValueError("An existing MP4 changed during the download; result is ambiguous.")
        if len(changed) > 1:
            raise ValueError("Ambiguous downloads: more than one MP4 changed.")
        pending = any(p.name.endswith(".crdownload") for p in directory.iterdir())
        if changed and changed[0] == previous and changed[0][1][0] > 0 and not pending:
            source = directory / changed[0][0]
            with source.open("rb") as src:
                header = src.read(12)
                if len(header) < 12 or header[4:8] != b"ftyp":
                    raise ValueError("The downloaded file is not an MP4 container.")
                src.seek(0)
                publish_download(src, output)
            return
        previous = changed[0] if changed else None
        await asyncio.sleep(interval)
    raise TimeoutError("No unique completed MP4 appeared in the downloads directory.")


class FlowPage:
    def __init__(self, session: ClientSession, page_id: int | None, project_url: str) -> None:
        self.session = session
        self.page_id = page_id
        self.automatic = page_id is None
        self.allow_detail = False
        self.project_url = project_url

    async def invoke(self, name: str, **kwargs: Any) -> Any:
        data: object = await call_tool(self.session, "list_pages", {})
        if not isinstance(data, dict):
            raise ValueError("Chrome did not return its page list.")
        page_list = cast("dict[str, Any]", data).get("pages")
        if not isinstance(page_list, list):
            raise ValueError("Chrome did not return its page list.")
        pages = cast("list[dict[str, object]]", page_list)
        if self.allow_detail and self.page_id is not None:
            matches = [
                row
                for row in pages
                if row.get("id") == self.page_id
                and isinstance(row.get("url"), str)
                and (
                    row["url"] == self.project_url
                    or str(row["url"]).startswith(self.project_url + "/")
                )
            ]
            if len(matches) != 1:
                raise ValueError("The selected tab left the requested Flow project.")
            selected = self.page_id
        else:
            selected = find_mcp_page(
                pages, self.project_url, None if self.automatic else self.page_id
            )
        if self.page_id is not None and selected != self.page_id:
            raise ValueError("The selected tab changed during this Chrome connection.")
        self.page_id = selected
        return await call_tool(self.session, name, {"pageId": self.page_id, **kwargs})

    async def snapshot(self) -> dict[str, Any]:
        data: object = await self.invoke("take_snapshot")
        if not isinstance(data, dict):
            raise ValueError("Chrome did not return a structured Flow snapshot.")
        snapshot = cast("dict[str, Any]", data).get("snapshot")
        if not isinstance(snapshot, dict):
            raise ValueError("Chrome did not return a structured Flow snapshot.")
        return cast("dict[str, Any]", snapshot)

    async def click(self, tree: dict[str, Any], role: str, name: str) -> None:
        await self.invoke("click", uid=unique_node(tree, role, name))


#: Google's account control: the one link to the account's sign-out options. Its href is a
#: Google endpoint, not a translated word, so it anchors the same in any language or layout.
ACCOUNT_ANCHOR = 'a[href*="accounts.google.com/SignOutOptions"][aria-label]'


def account_check_script(account: str) -> str:
    """JS returning true only when the account control names exactly ``account``.

    Scoped to the single account control so an address shown anywhere else on the page (a
    shared project, a prompt) can never satisfy the check.
    """
    return (
        f"() => {{ const links = document.querySelectorAll({json.dumps(ACCOUNT_ANCHOR)}); "
        "if (links.length !== 1) return false; "
        "const label = links[0].getAttribute('aria-label') || ''; "
        "const found = [...new Set((label.match(/[\\w.+-]+@[\\w.-]+\\.[A-Za-z]{2,}/g) || [])"
        ".map((e) => e.toLowerCase()))]; "
        f"return found.length === 1 && found[0] === {json.dumps(account.lower())}; }}"
    )


async def signed_in(page: FlowPage, account: str) -> dict[str, Any]:
    # Verify the signed-in account without opening a panel or matching a localized label.
    result: object = await page.invoke(
        "evaluate_script",
        function=account_check_script(account),
        dialogAction="dismiss",
        waitForStableDom=False,
    )
    message = cast("dict[str, Any]", result).get("message") if isinstance(result, dict) else None
    if not isinstance(message, str) or not re.search(r"```json\s*true\s*```", message):
        raise ValueError("The visible Flow account does not match the requested account.")
    return await page.snapshot()


async def verify_settings(
    page: FlowPage, tree: dict[str, Any], labels: tuple[str, ...], model: str, cap: int
) -> int:
    tree = await prompt_settings(page, tree, labels)
    for label in labels:
        selected = [
            n
            for n in nodes(tree)
            if n.get("role") == "radio" and n.get("name") == label and n.get("checked") is True
        ]
        if len(selected) != 1:
            raise ValueError(f"Flow did not confirm the selected setting {label!r}.")
    _, selected_model = await video_model(page, tree)
    if selected_model != model:
        raise ValueError(f"Flow did not confirm the requested model {model!r}.")
    quote = read_credit_quote(nodes(tree))
    if quote > cap:
        raise CreditLimitError("Flow credit quote exceeds --max-credits.")
    return quote


def settings_scope(tree: dict[str, Any], labels: tuple[str, ...]) -> dict[str, Any]:
    """Exclude project content when interpreting a settings quote."""
    candidates: list[tuple[int, dict[str, Any]]] = []
    for node in nodes(tree):
        if node is tree or node.get("role") not in ("group", "generic", "dialog"):
            continue
        descendants = list(nodes(node))
        names = {n.get("name") for n in descendants if n.get("role") == "radio"}
        if all(label in names for label in labels):
            candidates.append((len(descendants), node))
    candidates.sort(key=lambda item: item[0])
    if not candidates or (len(candidates) > 1 and candidates[0][0] == candidates[1][0]):
        raise ValueError("Cannot identify one Flow settings panel and its credit quote.")
    return candidates[0][1]


async def prompt_settings(
    page: FlowPage, tree: dict[str, Any], labels: tuple[str, ...]
) -> dict[str, Any]:
    try:
        return settings_scope(tree, labels)
    except ValueError:
        # Some Flow versions flatten the accessibility tree. Use the actual
        # settings overlay as the boundary in those versions.
        anchor = unique_node(tree, "radio", labels[0])
    controls = [
        node
        for node in nodes(tree)
        if node.get("role") in ("radio", "button", "link") and isinstance(node.get("id"), str)
    ]
    script = """(anchor, ...controls) => {
        const panel = anchor.closest('flow-prompt-box-settings');
        if (!panel) return null;
        return controls.map(control => panel.contains(control)
            && (control.tagName !== 'A' || !!control.closest('flow-credit-cost-label')));
    }"""
    flags = await settings_script(page, [anchor, *(node["id"] for node in controls)], script)
    if not isinstance(flags, list) or len(cast("list[object]", flags)) != len(controls):
        raise ValueError("Cannot identify the visible Flow prompt settings overlay.")
    selected = [
        node
        for node, inside in zip(controls, cast("list[object]", flags), strict=True)
        if inside is True
    ]
    if not all(
        any(n.get("role") == "radio" and n.get("name") == name for n in selected) for name in labels
    ):
        raise ValueError("Required controls are missing from the Flow prompt settings.")
    return {"children": selected}


async def settings_script(page: FlowPage, ids: list[str], script: str) -> object:
    result: object = await page.invoke(
        "evaluate_script",
        args=ids,
        function=script,
        dialogAction="dismiss",
        waitForStableDom=False,
    )
    message = cast("dict[str, object]", result).get("message") if isinstance(result, dict) else None
    match = re.search(r"```json\s*(.*?)\s*```", message, re.S) if isinstance(message, str) else None
    return json.loads(match.group(1)) if match else None


async def video_model(page: FlowPage, panel: dict[str, Any]) -> tuple[str, str]:
    buttons = [
        n
        for n in nodes(panel)
        if n.get("role") == "button"
        and isinstance(n.get("id"), str)
        and (
            n.get("name") == "Select model family"
            or re.search(r"\b(?:veo|omni)\b", str(n.get("name", "")), re.I)
        )
    ]
    if len(buttons) != 1:
        raise ValueError("Cannot identify one Flow video-model selector.")
    name = cast("str", buttons[0]["name"])
    uid = cast("str", buttons[0]["id"])
    if name != "Select model family":
        return uid, name
    # In the current overlay the accessibility name stays constant, while
    # the visible first line of the control identifies the selected model.
    selected = await settings_script(
        page, [uid], r"""el => el.innerText.trim().split(/\n/)[0].trim()"""
    )
    if not isinstance(selected, str) or not selected:
        raise ValueError("The Flow video model could not be read.")
    return uid, selected


async def configure_video(
    page: FlowPage, tree: dict[str, Any], model_label: str, aspect_label: str, max_credits: int
) -> int:
    # The normal settings pane must expose the explicitly selected video/frames/count.
    await page.click(tree, "button", "Settings trigger")
    for label in ("Video", "Frames"):
        tree = await page.snapshot()
        await page.click(tree, "radio", label)
        tree = await page.snapshot()
        selected = [
            n
            for n in nodes(tree)
            if n.get("role") == "radio" and n.get("name") == label and n.get("checked") is True
        ]
        if len(selected) != 1:
            raise ValueError(f"Flow did not confirm the selected setting {label!r}.")
    tree = await page.snapshot()
    panel = await prompt_settings(page, tree, ("Video", "Frames", aspect_label, "x1"))
    model_id, current_model = await video_model(page, panel)
    if current_model != model_label:
        await page.invoke("click", uid=model_id)
        tree = await page.snapshot()
        await page.click(tree, "menuitem", model_label)
    for label in (aspect_label, "x1"):
        tree = await page.snapshot()
        await page.click(tree, "radio", label)
    tree = await page.snapshot()
    try:
        quote = await verify_settings(
            page, tree, ("Video", "Frames", aspect_label, "x1"), model_label, max_credits
        )
    finally:
        await page.click(tree, "button", "Settings trigger")
    return quote


def asset_option(tree: dict[str, Any], filename: str) -> str | None:
    picker = [
        n for n in nodes(tree) if n.get("role") == "listbox" and n.get("name") == "Asset list"
    ]
    if len(picker) != 1:
        raise ValueError("The Flow asset picker is no longer uniquely open.")
    matches = [
        n
        for n in nodes(picker[0])
        if n.get("role") == "option"
        and (
            str(n.get("name", "")).split(maxsplit=1)[:1] == [filename]
            or any(child.get("name") == filename for child in nodes(n))
        )
    ]
    if len(matches) > 1:
        raise ValueError("More than one Flow asset matches the uploaded file.")
    if not matches:
        return None
    uid: object = matches[0].get("id")
    if not isinstance(uid, str):
        raise ValueError("The uploaded file has no selectable Flow tile.")
    return uid


async def select_start_asset(page: FlowPage, tree: dict[str, Any], staged: Path) -> None:
    modern = any(n.get("name") == "Upload media" and n.get("role") == "button" for n in nodes(tree))
    upload = unique_node(tree, "button", "Upload media" if modern else "Upload")
    await page.invoke("upload_file", uid=upload, filePaths=[str(staged)])
    if not modern:
        await page.invoke("wait_for", text=[staged.name], visible=True, timeout=60000)
        await page.click(await page.snapshot(), "option", staged.name)
        return
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        uid = asset_option(await page.snapshot(), staged.name)
        if uid is not None:
            await page.invoke("click", uid=uid)
            tree = await page.snapshot()
            if any(
                n.get("role") == "listbox" and n.get("name") == "Asset list" for n in nodes(tree)
            ):
                await page.click(tree, "button", "Add to prompt")
            return
        await asyncio.sleep(0.5)
    raise TimeoutError("The uploaded start frame did not appear in Flow's picker.")


async def prepare_frame(
    page: FlowPage,
    frame: Path,
    prompt: str,
    model_label: str,
    aspect_label: str,
    max_credits: int,
    guard: RenderGuard | None = None,
) -> tuple[set[str], str, int]:
    tree = await page.snapshot()
    if any(n.get("role") == "image" and n.get("name") == "Start frame" for n in nodes(tree)):
        raise ValueError("The Start frame is already occupied; clear it before this run.")
    await page.click(tree, "button", "Start")
    tree = await page.snapshot()
    with tempfile.TemporaryDirectory(prefix="gflow-frame-") as temp:
        staged = Path(temp) / f"gflow-{uuid.uuid4().hex}{frame.suffix.lower()}"
        shutil.copyfile(frame, staged)
        await select_start_asset(page, tree, staged)
    tree = await page.snapshot()
    # A visible, labelled Start-frame image is required before a billable submit.
    unique_node(tree, "image", "Start frame")
    prompt_id = unique_node(tree, "textbox", "What do you want to create?")
    await page.invoke("fill", uid=prompt_id, value=prompt)
    if guard:
        await guard.refresh(page)
    tree = await page.snapshot()
    await page.click(tree, "button", "Settings trigger")
    tree = await page.snapshot()
    try:
        quote = await verify_settings(
            page, tree, ("Video", "Frames", aspect_label, "x1"), model_label, max_credits
        )
    finally:
        await page.click(tree, "button", "Settings trigger")
    tree = await page.snapshot()
    unique_node(tree, "image", "Start frame")
    prompt_nodes = [
        n
        for n in nodes(tree)
        if n.get("role") == "textbox" and n.get("name") == "What do you want to create?"
    ]
    if len(prompt_nodes) != 1 or prompt_nodes[0].get("value") != prompt:
        raise ValueError("Flow did not retain the requested motion prompt.")
    baseline = set(video_tiles(tree))
    submit = unique_node(tree, "button", "Start generation")
    return baseline, submit, quote


async def collect_video(
    page: FlowPage,
    baseline: set[str],
    downloads: Path,
    output: Path,
    timeout: float,
    download_lock: asyncio.Lock | None = None,
) -> None:
    deadline = time.monotonic() + timeout
    new_name = None
    while time.monotonic() < deadline:
        tree = await page.snapshot()
        current = video_tiles(tree)
        new = set(current) - baseline
        if len(new) > 1:
            raise ValueError("Multiple new video cards appeared; result is ambiguous.")
        if new:
            new_name = next(iter(new))
            await page.invoke("click", uid=current[new_name])
            break
        await asyncio.sleep(2)
    if new_name is None:
        raise TimeoutError("No unique new video appeared before the timeout.")
    async with download_lock or nullcontext():
        tree = await page.snapshot()
        await page.click(tree, "button", "Download")
        tree = await page.snapshot()
        state = download_state(downloads)
        await page.click(tree, "menuitem", "Original")
        await copy_new_download(downloads, output, state)


async def run_workflow(  # noqa: PLR0913
    project_url: str,
    page_id: int | None,
    account: str,
    *,
    check: bool,
    frame: Path | None,
    prompt: str | None,
    downloads: Path | None,
    output: Path | None,
    timeout: float,
    model_label: str | None,
    aspect_label: str | None,
    max_credits: int | None,
    guard: RenderGuard | None = None,
) -> None:
    failure: Exception | None = None
    submitted = False
    async with chrome_session() as session:
        try:
            page = FlowPage(session, page_id, project_url)
            tree = await signed_in(page, account)
            unique_node(tree, "textbox", "What do you want to create?")
            if check:
                return
            assert frame is not None and prompt is not None and downloads is not None
            assert output is not None
            assert model_label is not None and aspect_label is not None and max_credits is not None
            if guard:
                await guard.refresh(page)
                tree = await page.snapshot()
                prompt_id = unique_node(tree, "textbox", "What do you want to create?")
                if any(n.get("id") == prompt_id and n.get("value") for n in nodes(tree)):
                    raise ValueError("The Flow prompt is not empty; clear or save it first.")
            quote = await configure_video(page, tree, model_label, aspect_label, max_credits)
            if guard:
                guard.check(quote)
            baseline, submit, quote = await prepare_frame(
                page, frame, prompt, model_label, aspect_label, max_credits, guard
            )
            if guard:
                guard.submit(quote)
            submitted = True
            await page.invoke("click", uid=submit)
            await collect_video(
                page, baseline, downloads, output, timeout, guard.download_lock if guard else None
            )
        except Exception as exc:
            failure = exc
    if failure is not None:
        if guard and isinstance(failure, CreditLimitError) and not submitted:
            raise failure
        message = str(failure)
        if submitted:
            message += " Generation may have been charged; inspect Flow before retrying."
        raise ValueError(message) from failure


@spends_credits(True)
@click.command("chrome-i2v")
@click.option("--project-url", required=True, help="Exact URL of the open Flow project.")
@click.option(
    "--page-id",
    type=click.IntRange(min=0),
    help="Page ID in this connection; omit to select a unique matching project tab.",
)
@click.option("--account", required=True, help="Expected visible Flow account email.")
@click.option(
    "--endpoint",
    help="User-approved Chrome HTTP debugging endpoint (e.g. an AdsPower profile's debug port).",
)
@click.option(
    "--rpc",
    is_flag=True,
    help="Send Flow's own upload and video RPCs from inside the tab instead of driving its UI. "
    "Requires --endpoint; Veo 3.1 Lite, portrait, default length.",
)
@click.option("--yes", is_flag=True, help="With --rpc: confirm the clip may spend Veo credits.")
@click.option(
    "--check", is_flag=True, help="Check the selected tab without uploading or rendering."
)
@click.option("--initial-frame", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--prompt")
@click.option("--downloads-dir", type=click.Path(exists=True, file_okay=False, path_type=Path))
@click.option("--out-file", type=click.Path(dir_okay=False, path_type=Path))
@click.option("--model-label", help="Exact video-model label shown by Flow.")
@click.option("--aspect-label", help="Exact aspect-ratio radio label shown by Flow.")
@click.option("--max-credits", type=click.IntRange(min=0), help="Maximum Flow quote to permit.")
@click.option("--timeout", type=click.FloatRange(min=1), default=600.0, show_default=True)
def chrome_i2v(  # noqa: PLR0913
    project_url: str,
    page_id: int | None,
    account: str,
    check: bool,
    initial_frame: Path | None,
    prompt: str | None,
    downloads_dir: Path | None,
    out_file: Path | None,
    timeout: float,
    model_label: str | None,
    aspect_label: str | None,
    max_credits: int | None,
    endpoint: str | None = None,
    rpc: bool = False,
    yes: bool = False,
) -> None:
    """Render one start-frame video using the selected existing Chrome tab."""
    if not re.fullmatch(r"https://flow\.google\.com/project/[0-9a-fA-F-]{36}", project_url):
        raise click.UsageError("Project URL must be an exact flow.google.com project URL.")
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", account):
        raise click.UsageError("--account must be the exact Flow account email.")
    if rpc or endpoint is not None:
        from gflow_cli.chrome_rpc_video_cli import run_rpc_video  # noqa: PLC0415 - import cycle

        run_rpc_video(
            endpoint=endpoint,
            rpc=rpc,
            page_id=page_id,
            project_url=project_url,
            account=account,
            check=check,
            frame=initial_frame,
            prompt=prompt,
            out_file=out_file,
            ui_only=(downloads_dir, model_label, aspect_label, max_credits),
            yes=yes,
            timeout=timeout,
        )
        return
    if not check and (
        not initial_frame
        or not prompt
        or not prompt.strip()
        or not downloads_dir
        or not out_file
        or not model_label
        or not aspect_label
        or max_credits is None
    ):
        raise click.UsageError(
            "Rendering requires frame, prompt, downloads directory, output, "
            "model label, aspect label and --max-credits."
        )
    if not check and out_file is not None:
        if os.path.lexists(out_file):
            raise click.UsageError("Output file already exists.")
        if out_file.suffix.lower() != ".mp4" or not out_file.parent.is_dir():
            raise click.UsageError("Output must be an MP4 in an existing directory.")
    try:
        run_chrome(
            run_workflow(
                project_url,
                page_id,
                account,
                check=check,
                frame=initial_frame,
                prompt=prompt,
                downloads=downloads_dir,
                output=out_file,
                timeout=timeout,
                model_label=model_label,
                aspect_label=aspect_label,
                max_credits=max_credits,
            )
        )
    except Exception as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo("Flow tab and account are ready." if check else f"Saved video to {out_file}")
