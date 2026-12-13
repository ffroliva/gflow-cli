"""Spike (#559): why does a second 2K image upscale in one browser never deliver?

Drives the flow.google.com download menu twice in one browser and records, per click, the
upscale request and reply, the image download, what the page calls to save the file, toasts,
console errors and download events. A HAR of the batchexecute and image traffic goes beside
the event log. A 2K image upscale costs 0 credits.

Scenarios:
  native  same image twice, no capture hooks (what Flow itself does)
  hooked  same image twice, with gflow's capture hooks (what gflow sees)
  other   two different images, with gflow's capture hooks (per image, or per browser?)

Usage: ``python scripts/dev/spike_image_upscale_repeat.py <profile> <scenario>``. Output goes
to ``scripts/dev/_spike_out/`` (gitignored: the HAR holds session headers).
"""

from __future__ import annotations

import asyncio
import json
import re
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from gflow_cli.api.client import FlowApiClient
from gflow_cli.api.transports import migrated_upscale
from gflow_cli.api.transports._mc_common import guard_promo
from gflow_cli.config import get_settings
from gflow_cli.data.queries import list_images
from gflow_cli.paths import profile_subdir

_BODIES = ("LcEY2c", "SPrCad")
_TOASTS = 'mat-snack-bar-container, simple-snack-bar, [role="alert"], mat-dialog-container'
# Reports how the page saves a file. Runs before Flow's own scripts.
_SPY = """
(() => {
  const say = (m) => console.log('SPY ' + m);
  const cut = (v) => String(v).slice(0, 40);
  const create = URL.createObjectURL.bind(URL);
  URL.createObjectURL = (o) => {
    say('createObjectURL ' + (o.type || '?') + ' ' + o.size);
    return create(o);
  };
  const click = HTMLAnchorElement.prototype.click;
  HTMLAnchorElement.prototype.click = function () {
    say('anchor.click ' + cut(this.href) + ' download=' + this.hasAttribute('download'));
    return click.call(this);
  };
  const open = window.open.bind(window);
  window.open = (u, ...rest) => {
    say('window.open ' + cut(u));
    return open(u, ...rest);
  };
})();
"""


def redact(text: str) -> str:
    """Drop URLs, e-mail addresses and every long opaque string (tokens, signed values)."""
    text = re.sub(r"https?:[^\\\"' ]+", "<url>", text)
    text = re.sub(r"[\w.+-]+@[\w-]+\.[\w.]+", "<email>", text)
    return re.sub(r"[A-Za-z0-9_+/=-]{60,}", "<long>", text)


async def main(profile: str, scenario: str) -> None:
    out = Path(__file__).parent / "_spike_out" / "image_upscale_repeat"
    out = out / f"{scenario}-{time.strftime('%Y%m%d-%H%M%S')}"
    out.mkdir(parents=True, exist_ok=True)
    start = time.monotonic()
    events: list[dict[str, Any]] = []

    def log(kind: str, **fields: Any) -> None:
        event = {"t": round(time.monotonic() - start, 1), "kind": kind, **fields}
        events.append(event)
        with (out / "events.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(event) + "\n")
        print(json.dumps(event)[:700], flush=True)

    rows = [
        r
        for r in list_images(
            db_path=get_settings().resolved_db_path(), profile=profile, limit=20, offset=0
        )
        if r.project_id
    ]
    profile_dir = profile_subdir(get_settings().home, profile)
    async with FlowApiClient(profile_dir=profile_dir, transport="ui_automation") as client:
        context = client._context  # noqa: SLF001 - a spike drives the live context
        assert context is not None
        await context.route_from_har(
            out / "upscale.har",
            url=re.compile(r"batchexecute|flow-content"),
            update=True,
            update_content="embed",
        )
        await context.add_init_script(_SPY)
        page = await client._checkout_page()  # noqa: SLF001

        def on_request(request: Any) -> None:
            parts = urlsplit(request.url)
            rpc = parse_qs(parts.query).get("rpcids", [""])[0]
            if rpc in _BODIES:
                sent = parse_qs(request.post_data or "").get("f.req", [""])[0]
                log("request", rpc=rpc, f_req=redact(sent)[:600])
            elif "flow-content" in parts.netloc:
                log("image_get", path=parts.path.rsplit("/", 1)[-1][:8])

        async def on_response(response: Any) -> None:
            parts = urlsplit(response.url)
            rpc = parse_qs(parts.query).get("rpcids", [""])[0]
            try:
                if rpc in _BODIES:
                    body = await response.text()
                    log(
                        "reply",
                        rpc=rpc,
                        status=response.status,
                        size=len(body),
                        body=redact(" ".join(body.split()))[:900],
                    )
                elif "flow-content" in parts.netloc:
                    log(
                        "image_reply",
                        status=response.status,
                        type=response.headers.get("content-type"),
                        size=response.headers.get("content-length"),
                    )
            except Exception as exc:  # noqa: BLE001 - a lost body is itself a finding
                log("reply_unreadable", rpc=rpc, error=type(exc).__name__)

        def on_console(message: Any) -> None:
            if message.type == "error" or message.text.startswith("SPY "):
                log("console", level=message.type, text=redact(message.text)[:300])

        page.on("request", on_request)
        page.on("response", on_response)
        page.on("console", on_console)
        page.on("pageerror", lambda error: log("pageerror", text=redact(str(error))[:300]))
        page.on("download", lambda d: log("download_event", name=d.suggested_filename[-30:]))

        async def open_menu(row: Any) -> None:
            await migrated_upscale.open_tile_download_menu(
                page,
                project_id=row.project_id,
                media_id=row.media_id,
                tile_selector=(
                    f'img[data-media-id="{row.media_id}"], [data-media-id="{row.media_id}"]'
                ),
                tile_timeout_ms=20_000,
                kind="image",
                prefix="spike",
                route="image_upscale",
            )

        async def click_2k(row: Any, label: str) -> None:
            mark = len(events)
            log("step", step=label, media=row.media_id[:8])
            item = await migrated_upscale.find_download_menu_item(
                page, "2K", route="image_upscale", accepted=("2K", "4K")
            )
            if scenario != "native":
                await migrated_upscale.install_capture_hooks(page, "image")
            seen: set[str] = set()
            await item.click()
            for _ in range(45):
                await asyncio.sleep(1)
                for text in await page.locator(_TOASTS).all_inner_texts():
                    line = redact(" ".join(text.split()))[:200]
                    if line and line not in seen:
                        seen.add(line)
                        log("toast", text=line)
                if scenario != "native":
                    size = await page.evaluate("() => (window._gflowCapturedBase64 || '').length")
                    if size:
                        log("captured_blob", base64_chars=size)
                        break
                elif any(e["kind"] == "download_event" for e in events[mark:]):
                    break
            else:
                log("nothing_delivered", step=label, seconds=45)
            await page.screenshot(path=out / f"{label}.png")
            if scenario != "native":
                await migrated_upscale.restore_capture_hooks(page)

        try:
            await guard_promo(page)
            usable: list[Any] = []
            for row in rows[:8]:
                try:
                    await open_menu(row)
                    usable.append(row)
                except Exception as exc:  # noqa: BLE001 - stale catalog rows are expected
                    log("row_unusable", media=row.media_id[:8], error=type(exc).__name__)
                if len(usable) == (2 if scenario == "other" else 1):
                    break
            second = usable[-1]
            for label, row in (("first", usable[0]), ("second", second)):
                await open_menu(row)
                await click_2k(row, label)
        finally:
            client._checkin_page(page)  # noqa: SLF001
    print("OUT", out)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], sys.argv[2]))
