r"""Does a local-file attach's ``maseQ`` upload go unanswered on flow.google.com? (#719, $0)

#719 reports ``video i2v --initial-frame <local>`` and ``video r2v --ref <local>`` ending in
``MediaUploadRejectedError`` (exit 27, "no maseQ reply within 60s"). Image uploads
(``image upload --project``, ``i2i --ref``) were answered 35/35; the i2v/r2v attach had not
been measured, because a credit-capped run refuses before the attach.

This spike drives the SAME production attach functions ``run_video`` calls
(``apply_video_settings`` -> ``attach_video_frames`` -> ``attach_start_frame`` for i2v;
``attach_references`` for r2v) and STOPS before the prompt and the submit. Each attempt is a
fresh page load and a fresh, distinct local image, so each is a fresh upload.

Guards (zero credits):
  * every ``batchexecute`` request except ``maseQ`` (never intercepted, so the upload path is
    untouched) is routed through :func:`is_submit_request`; a generation submit is ABORTED
    before it leaves the browser and the spike exits 3 at once;
  * ``SubmitWatch`` (production) observes every attempt as a backstop;
  * ``gflow credits user`` is read before and after the run; a drop or an unreadable balance
    exits 4.

    python scripts/dev/spike_719_attach_uploads.py --profile ffroliva \
        --project <id> --surface i2v --count 12 --large 2

Writes JSONL to ``scripts/dev/_spike_out/`` (gitignored): one line per attempt with the
surface, file size, maseQ sent/answered (+ seconds) and the error class/exit code if any.
"""

# ruff: noqa: E501

from __future__ import annotations

import argparse
import asyncio
import json
import random
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import unquote_plus

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gflow_cli.api.transports._mc_common import (  # noqa: E402
    IMAGE_SUBMIT_RPC,
    SUBMIT_RPCS,
    UPLOAD_RPC,
    SubmitWatch,
    batch_rpcids,
    url_rpcid,
    url_rpcids,
)
from gflow_cli.api.transports.migrated_composer import MigratedComposer  # noqa: E402
from gflow_cli.api.transports.migrated_existing_frames import attach_video_frames  # noqa: E402
from gflow_cli.api.video import GenerateVideoRequest, Mode  # noqa: E402

from _spike_common import build_client, default_out_path, resolve_profile_dir, step  # noqa: E402, isort: skip

SUBMIT_IDS = frozenset((*SUBMIT_RPCS, IMAGE_SUBMIT_RPC))


def is_submit_request(url: str, body: str) -> bool:
    """True for any request that could start a billed generation."""
    if "batchexecute" in url:
        # f.req is percent-encoded on the wire; nprQif is named only there (#639)
        return not SUBMIT_IDS.isdisjoint(batch_rpcids(url_rpcids(url), unquote_plus(body)))
    # The labs-era REST generate endpoints; never expected on flow.google.com.
    return "aisandbox-pa.googleapis.com" in url and "generate" in url.lower()


def routed(url: str) -> bool:
    """Which URLs the guard intercepts: everything but the upload itself."""
    if "batchexecute" in url:
        return url_rpcid(url) != UPLOAD_RPC
    return "aisandbox-pa.googleapis.com" in url


def read_credits(profile: str) -> int | None:
    proc = subprocess.run(  # noqa: S603, S607 - fixed argv, uv on PATH
        ["uv", "run", "gflow", "credits", "user", "--profile", profile, "--json"],  # noqa: S607 - uv on PATH
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    try:
        data = json.loads(proc.stdout)
    except ValueError:
        return None
    for key in ("credits", "balance", "remaining"):
        value = data.get(key) if isinstance(data, dict) else None
        if isinstance(value, int):
            return value
    return None


def make_images(out_dir: Path, surface: str, count: int, large: int) -> list[Path]:
    """``count`` distinct small PNG/JPEG files plus ``large`` noise PNGs of ~2-4 MB."""
    from PIL import Image  # noqa: PLC0415 - dev dependency of a dev script

    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%H%M%S")
    paths: list[Path] = []
    for i in range(count):
        rng = random.Random(f"{surface}-{stamp}-{i}")  # noqa: S311 - test pixels
        img = Image.new("RGB", (640, 640), tuple(rng.randrange(256) for _ in range(3)))
        for _ in range(40):  # distinct content per file
            x, y = rng.randrange(600), rng.randrange(600)
            img.paste(tuple(rng.randrange(256) for _ in range(3)), (x, y, x + 40, y + 40))
        path = out_dir / f"{surface}_{stamp}_{i:02d}.{'jpg' if i % 2 else 'png'}"
        img.save(path)
        paths.append(path)
    for i in range(large):
        side = 1000 + 100 * i  # random RGB noise compresses poorly: ~3-4 MB as PNG
        img = Image.frombytes(
            "RGB",
            (side, side),
            random.Random(f"L{stamp}{i}").randbytes(side * side * 3),  # noqa: S311
        )
        path = out_dir / f"{surface}_{stamp}_large{i}.png"
        img.save(path)
        paths.append(path)
    return paths


async def _session(profile: str, project: str, surface: str, images: list[Path], out: Path) -> int:
    mode = Mode.I2V if surface == "i2v" else Mode.R2V
    submits: list[str] = []
    uploads: list[dict[str, Any]] = []
    t0 = time.monotonic()

    async with build_client(resolve_profile_dir(profile)) as client:
        context = client._context  # noqa: SLF001 - spike drives the live context
        assert context is not None

        async def guard(route: Any) -> None:
            req = route.request
            try:
                body = req.post_data or ""
            except UnicodeDecodeError:
                body = ""
            if is_submit_request(req.url, body):
                submits.append(req.url[:160])
                step("ABORT", f"submit-type request blocked: {req.url[:120]}")
                await route.abort()
                return
            await route.continue_()

        await context.route(routed, guard)

        def on_request(req: Any) -> None:
            if url_rpcid(req.url) == UPLOAD_RPC:
                uploads.append(
                    {"t_sent": time.monotonic(), "req": req, "status": None, "t_reply": None}
                )

        def on_response(resp: Any) -> None:
            for u in uploads:
                if u["req"] is resp.request:
                    u["status"], u["t_reply"] = resp.status, time.monotonic()

        context.on("request", on_request)
        context.on("response", on_response)
        page = await context.new_page()
        composer = MigratedComposer()
        failures = 0
        for n, path in enumerate(images):
            uploads.clear()
            request = GenerateVideoRequest(
                prompt="spike 719 attach (never submitted)",
                mode=mode,
                start_image=path if mode is Mode.I2V else None,
                reference_images=(path,) if mode is Mode.R2V else (),
            )
            rec: dict[str, Any] = {
                "n": n,
                "surface": surface,
                "file": path.name,
                "bytes": path.stat().st_size,
            }
            start = time.monotonic()
            with SubmitWatch(page) as watch:
                try:
                    await page.goto(
                        f"https://flow.google.com/project/{project}", wait_until="domcontentloaded"
                    )
                    kind = await composer.ensure_editor_for(page, project, needs_classic=True)
                    rec["composer"] = kind
                    await composer.apply_video_settings(page, request)
                    if mode is Mode.I2V:
                        media_id, _ = await attach_video_frames(
                            composer, page, project, request, {}
                        )
                    else:
                        (media_id,) = await composer.attach_references(
                            page, project, request.reference_images
                        )
                    rec.update(ok=True, media_id=bool(media_id))
                except Exception as exc:  # noqa: BLE001 - record every failure shape
                    failures += 1
                    rec.update(
                        ok=False,
                        error=type(exc).__name__,
                        exit_code=getattr(exc, "exit_code", None),
                        detail=str(getattr(exc, "detail", exc))[:400],
                        incident=str(getattr(exc, "incident_id", "") or ""),
                    )
                rec["submit_seen"] = watch.seen() or bool(submits)
            rec["seconds"] = round(time.monotonic() - start, 1)
            rec["maseq"] = [
                {
                    "status": u["status"],
                    "reply_s": round(u["t_reply"] - u["t_sent"], 2) if u["t_reply"] else None,
                    "body_bytes": len(u["req"].post_data_buffer or b""),
                }
                for u in uploads
            ]
            with out.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec) + "\n")
            step(
                f"{surface}#{n}",
                json.dumps({k: rec.get(k) for k in ("ok", "bytes", "maseq", "error", "seconds")}),
            )
            if rec["submit_seen"]:
                step("STOP", "a submit-type request was seen; aborting the run")
                return 3
        step(
            "done",
            f"{surface}: {len(images) - failures}/{len(images)} attached in {time.monotonic() - t0:.0f}s",
        )
        return 1 if failures else 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--profile", required=True)
    ap.add_argument("--project", required=True)
    ap.add_argument("--surface", choices=("i2v", "r2v"), required=True)
    ap.add_argument("--count", type=int, default=12)
    ap.add_argument("--large", type=int, default=2)
    args = ap.parse_args()

    out = default_out_path(f"spike_719_{args.surface}", ".jsonl")
    before = read_credits(args.profile)
    step("credits", f"before={before}")
    if before is None:
        step("STOP", "credit balance unreadable before the run")
        return 4
    images = make_images(out.parent / "719_images", args.surface, args.count, args.large)
    rc = asyncio.run(_session(args.profile, args.project, args.surface, images, out))
    after = read_credits(args.profile)
    step("credits", f"after={after}")
    with out.open("a", encoding="utf-8") as fh:
        fh.write(
            json.dumps(
                {"summary": True, "credits_before": before, "credits_after": after, "rc": rc}
            )
            + "\n"
        )
    step("out", str(out))
    if after is None or after < before:
        step("STOP", "credit balance dropped or unreadable after the run")
        return 4
    return rc


if __name__ == "__main__":
    sys.exit(main())
