"""Compare Flow's pre-submit DOM quote with the per-tier costs inside ``HTrJv`` (#1555), at $0.

PRE-REGISTERED READINGS (written before the live run):

* ``HTrJv`` usage entries carry ``entry[4] = [[tier, [[null, cost]]], ...]``. For each
  selection below, the DOM quote equals the count times the ``x1`` cost of the usage key
  that selection bills under, for at least one tier common to all of a profile's selections
  (several can tie, so the quotes do not identify the account's tier): the mapping holds.
* A quote that matches no tier's cost, or shares no common tier across a profile's selections,
  falsifies the mapping for that model.
* A quote for count ``x2`` equal to twice the ``x1`` quote confirms the count multiplier;
  anything else is recorded as observed.
* A selection whose control cannot be applied, or with no quote element, is UNMEASURED.
* Any billed RPC or generation POST is aborted before transmission (the #1355 guard). A
  balance difference is a safety failure.

The survey navigates, opens the settings pane and selects controls. It never types a prompt,
presses Enter, submits or approves a gate. Outputs are gitignored; the raw ``HTrJv`` reply
holds model names, usage keys, costs and limits, no account data.

    uv run python scripts/dev/spike_1555_credit_price_mapping.py --profile NAME
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import time
from pathlib import Path
from typing import Any

from _spike_common import build_client, resolve_profile_dir
from spike_1355_credit_quote import OUT_ROOT, credits, dom_quotes, is_billed, verified_session

from gflow_cli.api.transports._mc_common import MIGRATED_ROOT_URL
from gflow_cli.api.transports._mc_settings_pane import SettingsPaneMixin
from gflow_cli.api.transports.batchexecute import parse_frames
from gflow_cli.api.video import GenerateVideoRequest, VideoModel

FIXTURE = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "flow_credit_quotes.json"


def _suffix(resolution: str) -> str:
    return "_360p" if resolution == "360p" else ""


# (label, model, duration, resolution, count, the HTrJv usage key the selection bills under)
SELECTIONS: list[tuple[str, VideoModel, int | None, str | None, int, str]] = [
    *[
        (
            f"omni-1.2 {d}s {r}",
            VideoModel.OMNI_1_2_FLASH,
            d,
            r,
            1,
            f"macaron_cookie_t2v_{d}s{_suffix(r)}",
        )
        for r in ("360p", "720p")
        for d in (3, 4, 6, 8, 10)
    ],
    ("omni-1.2 8s 720p x2", VideoModel.OMNI_1_2_FLASH, 8, "720p", 2, "macaron_cookie_t2v_8s"),
    *[
        (f"omni-flash {d}s {r}", VideoModel.OMNI_FLASH, d, r, 1, f"abra_t2v_{d}s{_suffix(r)}")
        for r in ("360p", "720p")
        for d in (4, 6, 8, 10)
    ],
    ("veo-lite default", VideoModel.VEO_3_1_LITE, None, None, 1, "veo_3_1_t2v_lite"),
    ("veo-lite x2", VideoModel.VEO_3_1_LITE, None, None, 2, "veo_3_1_t2v_lite"),
    ("veo-fast default", VideoModel.VEO_3_1_FAST, None, None, 1, "veo_3_1_t2v_fast"),
    ("veo-quality default", VideoModel.VEO_3_1_QUALITY, None, None, 1, "veo_3_1_t2v"),
]
QUOTE = re.compile(r"(\d+)")


def _quote(result: dict[str, Any]) -> int | None:
    for quote in result.get("quotes", []):
        if "credit-cost-label" in quote["path"]:
            match = QUOTE.search(quote["text"])
            return int(match.group(1)) if match else None
    return None


async def main(profile: str, out: Path) -> int:
    verified_session(profile)
    before = credits(profile)
    report: dict[str, Any] = {"credits_before": before, "aborted_billed": [], "quotes": {}}
    out.mkdir(parents=True, exist_ok=True)
    async with build_client(resolve_profile_dir(profile)) as client:
        page, context = client._page, client._context  # noqa: SLF001 - spike reads the live page
        assert page is not None and context is not None
        htrjv: list[Any] = []

        async def on_response(response: Any) -> None:
            if "batchexecute" in response.request.url and "HTrJv" in response.request.url:
                try:
                    htrjv.extend(p for r, p in parse_frames(await response.text()) if r == "HTrJv")
                except Exception:  # noqa: BLE001, S110 - a missed copy leaves HTrJv unmeasured
                    pass

        page.on("response", lambda r: asyncio.create_task(on_response(r)))

        async def guard(route: Any) -> None:
            request = route.request
            body = request.post_data or ""
            if ("batchexecute" in request.url and is_billed(request.url, body)) or (
                "aisandbox-pa.googleapis.com" in request.url
                and request.method == "POST"
                and re.search(r"generate|batchAsync", request.url, re.I)
            ):
                report["aborted_billed"].append(request.url.split("?")[0])
                await route.abort()
                return
            await route.continue_()

        await page.route("**/batchexecute**", guard)
        await page.route("https://aisandbox-pa.googleapis.com/**", guard)
        await page.goto(f"{MIGRATED_ROOT_URL}?hl=en", wait_until="domcontentloaded")
        await page.locator("a[href*='/project/']").first.wait_for(timeout=20_000)
        href = await page.locator("a[href*='/project/']").first.get_attribute("href")
        assert href, "UNMEASURED: no existing project link"
        await page.goto(
            href if href.startswith("http") else f"https://flow.google.com{href}",
            wait_until="domcontentloaded",
        )
        await page.wait_for_timeout(3000)
        pane = SettingsPaneMixin()
        for label, model, duration, resolution, count, _key in SELECTIONS:
            try:
                request = GenerateVideoRequest(
                    prompt="probe",
                    model=model,
                    duration=duration,
                    resolution=resolution,
                    count=count,
                )
                await pane.apply_video_settings(page, request)
                await pane._open_pane(page)  # noqa: SLF001
                await page.wait_for_timeout(600)
                report["quotes"][label] = _quote(await dom_quotes(page))
                await pane._close_pane(page, strict=False)  # noqa: SLF001
            except Exception as exc:  # noqa: BLE001 - a miss is unmeasured, never inferred
                report["quotes"][label] = f"unmeasured: {type(exc).__name__}"
            print(f"{label}: {report['quotes'][label]}", flush=True)
        if htrjv:
            (out / "htrjv_raw.json").write_text(json.dumps(htrjv[0]), encoding="utf-8")
    report["credits_after"] = credits(profile)
    (out / "summary.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"credits {before} -> {report['credits_after']}; aborted={report['aborted_billed']}")
    if report["credits_after"] != before:
        raise RuntimeError("SAFETY FAILURE: credit balance changed during the spike")
    return 0


def write_fixture(runs: list[Path]) -> None:
    """``tests/fixtures/flow_credit_quotes.json`` from runs on different accounts.

    Keeps each run's DOM quotes (accounts unnamed) and, from the first run's ``HTrJv``, only
    the measured usage keys with their cost slot, in the catalog's positional shape.
    """
    keys = {selection[5]: selection for selection in SELECTIONS}
    catalogs = [json.loads((run / "htrjv_raw.json").read_text(encoding="utf-8")) for run in runs]
    assert all(c == catalogs[0] for c in catalogs), "accounts were served different catalogs"
    families = [
        [
            family[0],
            [[u[0], None, None, None, u[4]] for u in family[1] if u[0] in keys],
            *family[2:4],
        ]
        for family in catalogs[0][0][4]
        if any(isinstance(u, list) and u and u[0] in keys for u in family[1])
    ]
    accounts = []
    for index, run in enumerate(runs):
        quotes = json.loads((run / "summary.json").read_text(encoding="utf-8"))["quotes"]
        rows = [
            {"selection": label, "key": key, "count": count, "quote": quotes[label]}
            for label, _m, _d, _r, count, key in SELECTIONS
        ]
        accounts.append({"account": chr(ord("A") + index), "quotes": rows})
    doc = {
        "_comment": (
            "Flow's pre-submit credit quote (settings pane, x count) beside the HTrJv cost slot "
            "of the usage key each selection bills under, trimmed to those keys (#1555). Written "
            "by scripts/dev/spike_1555_credit_price_mapping.py --write-fixture."
        ),
        "recorded": time.strftime("%Y-%m-%d"),
        "accounts": accounts,
        "families": families,
    }
    FIXTURE.write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")
    print(f"wrote {FIXTURE}")


def cli() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile")
    parser.add_argument("--write-fixture", nargs="+", type=Path, metavar="RUN_DIR")
    args = parser.parse_args()
    if args.write_fixture:
        write_fixture(args.write_fixture)
        return 0
    if not args.profile:
        parser.error("--profile is required")
    out = OUT_ROOT / f"spike_1555_{args.profile}_{time.strftime('%Y%m%dT%H%M%S')}"
    return asyncio.run(main(args.profile, out))


if __name__ == "__main__":
    raise SystemExit(cli())
