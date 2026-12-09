"""Measure the flow.google.com character editor options for #1908 (no generation).

The model probe opens and dismisses the editor's picker; the format probe only
inventories the component anchor. Locale is recorded from the routed URL and
document language because it may be an application route concern, not a control.

Pre-registered reading: a model chip with a structural dropdown trigger and
visible menu entries establishes a selectable model; a format component in the
draft DOM establishes the editor action; no locale control and an unchanged
document language after ``?hl=fr`` leaves the locale behavior unmeasured (the
query may be ignored). Nothing in this script submits a prompt or generates an
image. Navigation and DOM reads cost no Flow credits or image quota.

Usage: ``uv run python scripts/dev/spike_1908_character_editor_options.py
--profile ffroliva --project <id>``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _spike_common import build_client, resolve_profile_dir, step  # noqa: E402

from gflow_cli.api.transports import migrated_character  # noqa: E402
from gflow_cli.api.transports._mc_editor_gate import clear_overlays  # noqa: E402

INVENTORY = r"""() => {
  const nearestFlow = (node) => {
    for (let el = node; el && el !== document.body; el = el.parentElement) {
      if (el.tagName.toLowerCase().startsWith('flow-')) return el.tagName.toLowerCase();
    }
    return null;
  };
  const visible = (el) => {
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };
  const modelSelector = [
    'button:has(mat-icon)',
    'button:has(i.google-symbols)',
    "[role='button']:has(mat-icon)",
    "[role='button']:has(i.google-symbols)"
  ].join(', ');
  const modelTriggers = [...document.querySelectorAll(modelSelector)]
    .filter((el) => visible(el) &&
      el.querySelector('mat-icon, i.google-symbols')?.textContent.trim() === 'arrow_drop_down')
    .map((el) => ({
      tag: el.tagName.toLowerCase(),
      role: el.getAttribute('role'),
      icon: 'arrow_drop_down',
      component: nearestFlow(el),
      text: (el.innerText || '').trim().slice(0, 100),
      html: el.outerHTML.slice(0, 350)
    }));
  const format = [...document.querySelectorAll('flow-format-prompt-button')]
    .filter(visible)
    .map((el) => ({component: el.tagName.toLowerCase(), html: el.outerHTML.slice(0, 450)}));
  const menu = [...document.querySelectorAll("[role='menuitem']")].filter(visible)
    .map((el) => ({
      role: el.getAttribute('role'), component: nearestFlow(el), text: (el.innerText || '').trim()
    }));
  return {
    url: location.href,
    lang: document.documentElement.lang,
    modelTriggers, format, menu,
    formatLigatures: [...document.querySelectorAll('mat-icon, i.google-symbols')]
      .filter(visible)
      .map((el) => el.textContent.trim())
      .filter((s) => ['personal_recommendations', 'arrow_forward'].includes(s))
  };
}"""


async def main(args: argparse.Namespace) -> int:
    async with build_client(args.profile_dir, headless=False) as client:
        page = await client._checkout_page()  # noqa: SLF001 - uses the production profile
        try:
            await page.goto(
                migrated_character.DRAFT_URL.format(project_id=args.project),
                wait_until="domcontentloaded",
                timeout=45_000,
            )
            await page.wait_for_timeout(6000)
            await clear_overlays(page)
            before = await page.evaluate(INVENTORY)
            step("before", json.dumps(before, ensure_ascii=False))
            triggers = page.locator(
                "button:has(mat-icon:text-is('arrow_drop_down')), "
                "button:has(i.google-symbols:text-is('arrow_drop_down')), "
                "[role='button']:has(mat-icon:text-is('arrow_drop_down')), "
                "[role='button']:has(i.google-symbols:text-is('arrow_drop_down'))"
            )
            chosen = None
            for index in range(await triggers.count()):
                candidate = triggers.nth(index)
                if "Nano Banana" in (await candidate.inner_text()).strip():
                    chosen = candidate
                    break
            if chosen is not None:
                await chosen.click(timeout=4000)
                await page.wait_for_timeout(500)
                opened = await page.evaluate(INVENTORY)
                step("model menu", json.dumps(opened, ensure_ascii=False))
                await page.keyboard.press("Escape")
            else:
                step("model menu", "no structural arrow_drop_down chip naming a model was observed")
            locale_url = migrated_character.DRAFT_URL.format(project_id=args.project) + "?hl=fr"
            await page.goto(locale_url, wait_until="domcontentloaded", timeout=45_000)
            await page.wait_for_timeout(4000)
            locale = await page.evaluate(INVENTORY)
            step("locale probe", json.dumps(locale, ensure_ascii=False))
        finally:
            client._checkin_page(page)  # noqa: SLF001
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--project", required=True)
    args = parser.parse_args()
    args.profile_dir = resolve_profile_dir(args.profile)
    raise SystemExit(asyncio.run(main(args)))
