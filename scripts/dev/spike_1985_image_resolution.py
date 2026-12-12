r"""Measure how Flow asks for native 2K Nano Banana 3 images (#1985).

Questions: (1) does the image settings pane offer a 1K/2K control per model, and on what
structural anchors; (2) what changes in the outgoing submit when 2K is chosen; (3) what
does Flow return (saved dimensions); (4) can the field ride gflow's direct path.

Pre-registered readings, written before the first run (2026-12-12):

| Observation                                              | Reading                                  |
|----------------------------------------------------------|------------------------------------------|
| pane inventory shows a control only with NB3 selected    | resolution is an NB3 pane axis           |
| the same control also shows for nano2 / nano2-lite       | the axis is model-independent            |
| no control in any inventory                              | selector/anchor miss OR not offered on   |
|                                                          | this account; says nothing about Flow    |
| 1K and 2K submit bodies differ in exactly one slot       | that slot carries the resolution         |
| bodies differ in several slots                           | report all; attribute none by guess      |
| the 2K submit is refused                                 | quote the refusal; body is still data    |

Cost: ``inventory`` is $0 (it creates one project, left behind, named ``spike-1985-*``).
``submit`` makes images: 0 Flow credits, daily image quota only; the caller caps the count.
Captures carry tokens: the output redacts ``at``, reCAPTCHA tokens and the prompt.

Usage::

    uv run python scripts/dev/spike_1985_image_resolution.py inventory --profile alpxylene
    uv run python scripts/dev/spike_1985_image_resolution.py submit --profile alpxylene \
        --project ID --model nb3 --aspect 16:9 [--resolution 2k]
"""

# ruff: noqa: E501

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote_plus

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _spike_common import build_client, default_out_path, resolve_profile_dir, step  # noqa: E402

from gflow_cli.api.image import Aspect, GenerateImageRequest  # noqa: E402
from gflow_cli.api.image import Model as ImageModel  # noqa: E402
from gflow_cli.api.transports._mc_common import (  # noqa: E402
    COMPOSER,
    _ligature,  # pyright: ignore[reportPrivateUsage]
    batch_rpcids,
    url_rpcids,
)
from gflow_cli.api.transports.migrated_composer import MigratedComposer  # noqa: E402

MODELS = {
    "nb3": ImageModel.BELUGA_THINKING_MED,
    "nano2": ImageModel.NARWHAL,
    "nano2-lite": ImageModel.HARBOR_SEAL,
    "pro": ImageModel.GEM_PIX_2,
}

_INVENTORY_JS = """(root) => {
  const out = [];
  for (const e of root.querySelectorAll('*')) {
    const tag = e.tagName.toLowerCase();
    const own = [...e.childNodes].filter(n => n.nodeType === 3)
      .map(n => n.textContent.trim()).filter(Boolean).join(' | ');
    const attrs = {};
    for (const a of e.attributes) {
      if (['role','aria-checked','aria-pressed','aria-haspopup','aria-expanded','aria-label',
           'type','href','data-value','value','aria-selected'].includes(a.name) ||
          a.name.startsWith('data-')) attrs[a.name] = String(a.value).slice(0, 80);
    }
    out.push({tag, cls: String(e.className && e.className.baseVal === undefined
      ? e.className : '').slice(0, 100), own: own.slice(0, 80), attrs,
      depth: (() => { let d = 0, n = e; while (n && n !== root) { d++; n = n.parentElement; }
        return d; })()});
  }
  return out;
}"""


def redact(text: str) -> str:
    """Strip tokens and the prompt-bearing parts from a decoded body."""
    text = re.sub(r"(\"at\"|at=)[^&\"]*", r"\1<at>", text)
    return re.sub(r"\[\"(03A|0cA|[0-9A-Za-z_-]{300,})[^\"]*\",1\]", '["<recaptcha>",1]', text)


def decode_frames(raw: str) -> dict[str, Any]:
    """``f.req`` of one batchexecute body as parsed JSON plus the (redacted) at token flag."""
    form = parse_qs(raw)
    out: dict[str, Any] = {"has_at": "at" in form}
    freq = form.get("f.req", [""])[0]
    try:
        frames = json.loads(freq)
    except ValueError:
        out["f.req_raw"] = freq[:2000]
        return out
    calls = []
    for call in frames[0]:
        rpc, inner = call[0], call[1]
        try:
            payload: Any = json.loads(inner)
        except (TypeError, ValueError):
            payload = inner
        calls.append({"rpc": rpc, "payload": payload})
    out["calls"] = calls
    return out


def redact_prompt_text(text: str, prompt: str | None) -> str:
    """``text`` with every copy of ``prompt`` replaced, raw and at each JSON escape level
    (``f.req`` nests JSON inside JSON), whatever the prompt's length."""
    if not prompt:
        return text
    once = json.dumps(prompt)[1:-1]
    forms = {prompt, once, json.dumps(once)[1:-1]}
    for form in sorted(forms, key=len, reverse=True):
        text = text.replace(form, "<prompt>")
    return text


def scrub(node: Any, prompt: str | None = None) -> Any:
    """Redact the prompt from every string, then replace token-looking long strings
    (reCAPTCHA); keep everything else."""
    if isinstance(node, dict):
        return {k: scrub(v, prompt) for k, v in node.items()}
    if isinstance(node, list):
        return [scrub(n, prompt) for n in node]
    if isinstance(node, str):
        node = redact_prompt_text(node, prompt)
        if len(node) > 200:
            return f"<{len(node)}-char string>"
    return node


def capture_request(req: Any, prompt: str | None) -> dict[str, Any] | None:
    """One captured ``batchexecute`` request, or ``None`` for any other request."""
    if "batchexecute" not in str(req.url):
        return None
    try:
        raw = str(getattr(req, "post_data", None) or "")
    except Exception:  # noqa: BLE001 - Playwright's post_data raises on undecodable bytes
        return None
    # Parse the raw form body once: form-decoding first turns a ``+`` or ``&`` inside the
    # JSON into a space or a field break before parse_qs sees it.
    rpcs = list(batch_rpcids(url_rpcids(req.url), unquote_plus(raw)))
    return {"url_rpcs": rpcs, "decoded": scrub(decode_frames(raw), prompt)}


async def inventory(args: argparse.Namespace) -> dict[str, Any]:
    out: dict[str, Any] = {"models": {}}
    async with build_client(resolve_profile_dir(args.profile), headless=True) as client:
        page = client.transport._page  # noqa: SLF001
        project = (
            args.project
            or (await client.create_project(f"spike-1985-{time.strftime('%H%M%S')}")).project_id
        )
        out["project"] = project
        step("project", project)
        composer = MigratedComposer()
        await composer.ensure_editor(page, project)
        for name in args.models:
            step("model", name)
            entry: dict[str, Any] = {}
            pane = await composer._open_pane(page)  # noqa: SLF001
            try:
                await composer._select(page, pane, axis="mode", lig="image")  # noqa: SLF001
                await composer._select_image_model(page, pane, MODELS[name])  # noqa: SLF001
                await page.wait_for_timeout(800)
                pane = page.locator(".cdk-overlay-pane flow-prompt-box-settings").last
                entry["pane_html_head"] = (await pane.evaluate("e => e.outerHTML"))[:6000]
                entry["inventory"] = await pane.evaluate(_INVENTORY_JS)
                shot = default_out_path(f"spike_1985_pane_{name}", ".png")
                await page.screenshot(path=str(shot))
                entry["screenshot"] = str(shot)
            except Exception as exc:  # noqa: BLE001
                entry["error"] = f"{type(exc).__name__}: {str(exc)[:400]}"
            finally:
                await composer._close_pane(page, strict=False)  # noqa: SLF001
            out["models"][name] = entry
    return out


async def submit(args: argparse.Namespace) -> dict[str, Any]:
    """Drive the composer to the requested settings and capture every non-read request."""
    out: dict[str, Any] = {
        "model": args.model,
        "aspect": args.aspect,
        "resolution": args.resolution,
    }
    captured: list[dict[str, Any]] = []
    responses: list[dict[str, Any]] = []
    async with build_client(resolve_profile_dir(args.profile), headless=True) as client:
        page = client.transport._page  # noqa: SLF001

        def on_request(req: Any) -> None:
            entry = capture_request(req, args.prompt)
            if entry is not None:
                captured.append(entry)

        def on_response(resp: Any) -> None:
            if "batchexecute" not in str(resp.url):
                return

            async def _read() -> None:
                try:
                    text = await resp.text()
                except Exception:  # noqa: BLE001
                    return
                text = redact_prompt_text(text, args.prompt)
                responses.append({"url_rpcs": list(url_rpcids(resp.url)), "text_head": text[:1500]})

            asyncio.ensure_future(_read())  # noqa: RUF006

        page.on("request", on_request)
        page.on("response", on_response)
        composer = MigratedComposer()
        await composer.ensure_editor(page, args.project)
        aspect = {"16:9": Aspect.LANDSCAPE, "9:16": Aspect.PORTRAIT, "1:1": Aspect.SQUARE}[
            args.aspect
        ]
        req = GenerateImageRequest(
            prompt=args.prompt, model=MODELS[args.model], aspect=aspect, count=1
        )
        pane = await composer._open_pane(page)  # noqa: SLF001
        await composer._select(page, pane, axis="mode", lig="image")  # noqa: SLF001
        await composer._select_image_model(page, pane, req.model)  # noqa: SLF001
        await composer._select_image_aspect(page, pane, req.aspect)  # noqa: SLF001
        await composer._select(page, pane, axis="count", text="x1")  # noqa: SLF001
        if args.resolution:
            pane = page.locator(".cdk-overlay-pane flow-prompt-box-settings").last
            token = re.compile(rf"^\s*{re.escape(args.resolution)}\s*$", re.I)
            group = pane.locator("[role='radiogroup']").filter(
                has=page.locator("[role='radio']", has_text=token)
            )
            await group.locator("[role='radio']", has_text=token).first.click(timeout=4000)
            await page.wait_for_timeout(500)
            out["pane_after_resolution"] = (await pane.evaluate("e => e.outerHTML"))[:6000]
        await composer._close_pane(page, strict=True)  # noqa: SLF001
        captured.clear()
        await page.locator(COMPOSER).first.click(timeout=4000)
        await page.keyboard.insert_text(args.prompt)
        send = page.locator("button").filter(has=_ligature(page, "arrow_forward")).first
        await send.click(timeout=5000)
        await page.wait_for_timeout(args.wait * 1000)
        alerts = await page.evaluate(
            "() => [...document.querySelectorAll('[role=alert],[role=status],snack-bar-container,"
            "simple-snack-bar')].map(e => (e.innerText||'').trim()).filter(Boolean)"
        )
        out["alerts"] = scrub(alerts, args.prompt)
        shot = default_out_path("spike_1985_after_submit", ".png")
        await page.screenshot(path=str(shot))
        out["screenshot"] = str(shot)
    out["requests"] = captured
    out["responses"] = responses
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    inv = sub.add_parser("inventory")
    inv.add_argument("--profile", required=True)
    inv.add_argument("--project")
    inv.add_argument("--models", nargs="+", default=["nb3", "nano2", "nano2-lite"])
    sb = sub.add_parser("submit")
    sb.add_argument("--profile", required=True)
    sb.add_argument("--project", required=True)
    sb.add_argument("--model", choices=sorted(MODELS), default="nb3")
    sb.add_argument("--aspect", choices=["16:9", "9:16", "1:1"], default="16:9")
    sb.add_argument(
        "--resolution", help="resolution radio to click, e.g. 1k or 2k; omit to keep Flow default"
    )
    sb.add_argument("--prompt", default="a small red cube on a white table, studio light")
    sb.add_argument("--wait", type=int, default=60)
    args = ap.parse_args()
    runner = inventory if args.cmd == "inventory" else submit
    output = asyncio.run(runner(args))
    path = default_out_path(f"spike_1985_{args.cmd}", ".json")
    path.write_text(json.dumps(output, indent=1, ensure_ascii=False), encoding="utf-8")
    step("done", f"wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
