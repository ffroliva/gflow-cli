r"""What does one Flow Music generation send, poll and deliver? (#1539) Spends one song's credits.

Plan: docs/superpowers/plans/2026-12-05-audio-spikes/PLAN.md, Task 7.

    python scripts/dev/spike_flow_music_generate.py --profile denon82

Opens the profile's Chrome headed under its ProfileLease at https://www.flowmusic.app/. A human
generates one short instrumental track by hand; the script only records. Every request to
`www.flowmusic.app`, `sb.flowmusic.app`, `storage.googleapis.com` and any other non-static host
is appended to scripts/dev/_spike_out/flow_music_generate_<stamp>.jsonl as it happens: method,
path, query keys, request header NAMES, a redacted JSON body, status, content type and a
redacted JSON reply. WebSocket frames are recorded the same way. After the window closes (or
the wait ends) every audio URL seen is fetched once with no credentials and measured with
ffprobe.

Redaction: keys naming a token, key, secret, password, cookie, signature or credential become
"<redacted>"; JWT-looking strings become "<jwt>"; URL queries are dropped; strings are cut at
300 characters. The prompt is kept: it is ours.

Pre-registered readings (2026-12-06, before the run):

| Observation | Reading |
|---|---|
| generate is one JSON POST to /__api/, no captcha header | direct REST generation is possible |
| a captcha/attestation header or field on generate | headless-mint pattern; find its source |
| progress arrives by polling a status route | the client polls that route |
| progress arrives by WebSocket or event stream | the client holds a stream; record it |
| an audio URL downloads with no credentials | a plain fetch; record lifetime if signed |
| an audio URL needs the session | the client downloads with the bearer token |
| credit reads differ before and after | the debit for one track is measured |
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import httpx
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Request, Response, WebSocket, async_playwright

from gflow_cli.auth import profile_dir as resolve_profile_dir
from gflow_cli.browser_manager import channel_for_profile
from gflow_cli.profile_lease import ProfileLease

SITE = "https://www.flowmusic.app"
OUT = Path(__file__).parent / "_spike_out"
_STATIC = re.compile(r"\.(js|css|woff2?|png|jpe?g|svg|ico|webp|gif)$|/_next/static/", re.I)
_SKIP_HOSTS = ("posthog", "fonts.g", "gstatic", "google-analytics", "googletagmanager", "sentry")
_SECRET_KEY = re.compile(
    r"token|secret|password|apikey|api_key|cookie|signature|credential|auth", re.I
)
_AUDIO = re.compile(r"https://[^\s\"']+\.(?:m4a|wav|mp3|ogg|aac|flac)(?:\?[^\s\"']*)?", re.I)
_MAX_STR = 300


def _strip_query(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}{parts.path}"


def redact(value: Any, key: str = "") -> Any:
    if key and _SECRET_KEY.search(key) and not isinstance(value, (dict, list)):
        return "<redacted>"
    if isinstance(value, dict):
        return {k: redact(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v, key) for v in value[:50]]
    if isinstance(value, str):
        if value.startswith("eyJ") and value.count(".") >= 2:
            return "<jwt>"
        if value.startswith("http"):
            return _strip_query(value)
        return value[:_MAX_STR]
    return value


def _json_or_none(text: str | None) -> Any:
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        return {"<non-json>": text[:_MAX_STR]}


def _wanted(url: str) -> bool:
    host = urlsplit(url).netloc
    return not _STATIC.search(urlsplit(url).path) and not any(s in host for s in _SKIP_HOSTS)


def _ffprobe_seconds(path: Path) -> float | None:
    out = subprocess.run(  # noqa: S603 - fixed executable; arguments are constructed here
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
    )
    try:
        return float(out.stdout.strip())
    except ValueError:
        return None


async def capture(profile: str, wait_s: int) -> Path:
    profile_dir = resolve_profile_dir(profile)
    OUT.mkdir(exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
    log = OUT / f"flow_music_generate_{stamp}.jsonl"
    started = time.monotonic()
    audio_urls: set[str] = set()

    def emit(kind: str, **fields: Any) -> None:
        line = {"t": round(time.monotonic() - started, 2), "kind": kind, **fields}
        with log.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(line) + "\n")

    def on_request(request: Request) -> None:
        if not _wanted(request.url) or request.resource_type in ("image", "font", "stylesheet"):
            return
        emit(
            "request",
            method=request.method,
            url=_strip_query(request.url),
            query_keys=sorted({k for k, _ in parse_qsl(urlsplit(request.url).query)}),
            header_names=sorted(request.headers),
            body=redact(_json_or_none(request.post_data)),
        )

    async def on_response(response: Response) -> None:
        if not _wanted(response.url) or response.request.resource_type in ("image", "font"):
            return
        ctype = response.headers.get("content-type", "")
        body: Any = None
        if "json" in ctype:
            try:
                text = await response.text()
            except PlaywrightError:
                text = None
            audio_urls.update(_AUDIO.findall(text or ""))
            body = redact(_json_or_none(text))
        if _AUDIO.match(response.url):
            audio_urls.add(response.url)
        emit(
            "response",
            method=response.request.method,
            url=_strip_query(response.url),
            status=response.status,
            content_type=ctype,
            body=body,
        )

    def on_websocket(ws: WebSocket) -> None:
        emit("websocket", url=_strip_query(ws.url))
        ws.on("framesent", lambda p: emit("ws_sent", data=redact(_json_or_none(str(p)))))
        ws.on("framereceived", lambda p: emit("ws_recv", data=redact(_json_or_none(str(p)))))

    async with ProfileLease(profile_dir), async_playwright() as pw:
        context = await pw.chromium.launch_persistent_context(
            str(profile_dir),
            headless=False,
            channel=channel_for_profile(profile_dir),
            args=[
                "--disable-blink-features=AutomationControlled",
                "--window-position=80,60",  # the window has opened off-screen before
                "--window-size=1280,900",
            ],
        )
        context.on("request", on_request)
        context.on("response", on_response)
        context.on("page", lambda p: p.on("websocket", on_websocket))
        page = context.pages[0] if context.pages else await context.new_page()
        page.on("websocket", on_websocket)
        await page.goto(SITE)
        print("Generate one short instrumental track, then close the window.", flush=True)
        closed = asyncio.Event()
        context.on("close", lambda _: closed.set())
        try:
            await asyncio.wait_for(closed.wait(), timeout=wait_s)
        except TimeoutError:
            await context.close()

    with httpx.Client(follow_redirects=True, timeout=60) as client:
        for i, url in enumerate(sorted(audio_urls)[:6]):
            try:
                reply = client.get(url)
            except httpx.HTTPError as exc:
                emit("download_no_auth", url=_strip_query(url), error=type(exc).__name__)
                continue
            dest = OUT / f"flow_music_track_{stamp}_{i}{Path(urlsplit(url).path).suffix}"
            if reply.status_code == 200:
                dest.write_bytes(reply.content)
            emit(
                "download_no_auth",
                url=_strip_query(url),
                signed="?" in url,
                query_keys=sorted({k for k, _ in parse_qsl(urlsplit(url).query)}),
                status=reply.status_code,
                content_type=reply.headers.get("content-type"),
                bytes=len(reply.content),
                ffprobe_seconds=_ffprobe_seconds(dest) if reply.status_code == 200 else None,
            )
    return log


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--profile", required=True)
    parser.add_argument("--wait", type=int, default=900, help="seconds before the window closes")
    args = parser.parse_args()
    log = asyncio.run(capture(args.profile, args.wait))
    print(f"capture: {log}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
