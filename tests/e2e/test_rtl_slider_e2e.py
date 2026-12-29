"""Real Chromium checks for RTL duration sliders and localized Unicode digits (#2333).

Cost: zero. Every page is local with network aborted; no Google account, profile, or credits.
"""

from __future__ import annotations

from typing import Any

from pytest_bdd import given, scenarios, then, when

from gflow_cli.api.transports import _mc_common
from gflow_cli.api.transports import migrated_extend as mx
from gflow_cli.api.transports.migrated_composer import MigratedComposer
from gflow_cli.engine_guard import async_playwright

scenarios("../features/rtl_slider.feature")

_ARABIC_DIGITS_JS = "String(v).replace(/[0-9]/g, d => '٠١٢٣٤٥٦٧٨٩'[d])"

_OMNI_RTL_HTML = f"""
<div dir="rtl" class="pane">
  <flow-duration-slider>
    <input type="range" min="0" max="12" step="1" value="0">
    <span class="duration-slider-value">٣ ثانية</span>
  </flow-duration-slider>
</div>
<script>
  (() => {{
    const input = document.querySelector('input[type="range"]');
    const label = document.querySelector('.duration-slider-value');
    input.addEventListener('input', () => {{
      const v = Number(input.value) + 3;
      label.textContent = {_ARABIC_DIGITS_JS} + ' ثانية';
    }});
  }})();
</script>
"""

_OMNI_LTR_HTML = """
<div dir="ltr" class="pane">
  <flow-duration-slider>
    <input type="range" min="0" max="12" step="1" value="0">
    <span class="duration-slider-value">3s</span>
  </flow-duration-slider>
</div>
<script>
  (() => {
    const input = document.querySelector('input[type="range"]');
    const label = document.querySelector('.duration-slider-value');
    input.addEventListener('input', () => {
      label.textContent = (Number(input.value) + 3) + 's';
    });
  })();
</script>
"""

_EXTEND_RTL_HTML = f"""
<div dir="rtl" class="pane">
  <flow-duration-slider>
    <span class="title">المدة</span>
    <input type="range" min="3" max="10" step="1" value="3">
    <span class="duration-slider-value">٣ ثانية</span>
  </flow-duration-slider>
</div>
<script>
  (() => {{
    const input = document.querySelector('input[type="range"]');
    const label = document.querySelector('.duration-slider-value');
    input.addEventListener('input', () => {{
      const v = Number(input.value);
      label.textContent = {_ARABIC_DIGITS_JS} + ' ثانية';
    }});
  }})();
</script>
"""

_RADIOS_HTML = """
<div dir="rtl">
  <button role="radio" id="d-ar-3">٣ ثانية</button>
  <button role="radio" id="d-ar-6">٦ ثانية</button>
  <button role="radio" id="d-fa-6">۶ ثانیه</button>
  <button role="radio" id="d-ar-16">١٦ ثانية</button>
  <button role="radio" id="d-ar-480p">٤٨٠p</button>
  <button role="radio" id="d-ar-4k">٤K</button>
  <button role="radio" id="c-ar-2">×٢</button>
  <button role="radio" id="c-ar-2-word">٢ مرات</button>
  <button role="radio" id="c-en-2">2x</button>
  <button role="radio" id="c-ja-2s">2秒</button>
  <button role="radio" id="c-fa-2s">2 ثانیه</button>
  <button role="radio" id="c-ar-12">١٢</button>
  <button role="radio" id="c-ar-2s">٢ ثانية</button>
  <button role="radio" id="c-ar-aspect">٢:١</button>
</div>
"""


@given("a headless Chromium page with no network access", target_fixture="world")
def given_chromium() -> dict[str, Any]:
    return {}


@when("Flow renders RTL and LTR duration sliders and localized radio labels")
def when_run_chromium(world: dict[str, Any]) -> None:
    import asyncio

    async def _run() -> dict[str, Any]:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            page = await browser.new_page()
            await page.route("**/*", lambda route: route.abort())

            await page.set_content(_OMNI_RTL_HTML)
            pane = page.locator(".pane")
            await MigratedComposer()._select_omni12_duration(page, pane, 6)  # noqa: SLF001
            omni_rtl_val = await pane.locator('input[type="range"]').input_value()
            omni_rtl_label = await pane.locator(".duration-slider-value").inner_text()

            await page.set_content(_OMNI_LTR_HTML)
            pane = page.locator(".pane")
            await MigratedComposer()._select_omni12_duration(page, pane, 8)  # noqa: SLF001
            omni_ltr_val = await pane.locator('input[type="range"]').input_value()
            omni_ltr_label = await pane.locator(".duration-slider-value").inner_text()

            await page.set_content(_EXTEND_RTL_HTML)
            pane = page.locator(".pane")
            extend_moved = await mx._set_extend_duration_slider(pane, 6)  # noqa: SLF001
            extend_val = await pane.locator('input[type="range"]').input_value()

            await page.set_content(_RADIOS_HTML)
            duration_ids = await (
                page.locator("[role='radio']")
                .filter(has_text=_mc_common._duration("6s"))  # noqa: SLF001
                .evaluate_all("els => els.map(el => el.id)")
            )
            count_ids = await (
                page.locator("[role='radio']")
                .filter(has_text=_mc_common._count("x2"))  # noqa: SLF001
                .evaluate_all("els => els.map(el => el.id)")
            )
            await browser.close()
            return {
                "omni_rtl": (omni_rtl_val, omni_rtl_label),
                "omni_ltr": (omni_ltr_val, omni_ltr_label),
                "extend": (extend_moved, extend_val),
                "duration_ids": duration_ids,
                "count_ids": count_ids,
            }

    world.update(asyncio.run(_run()))


@then("keyboard stepping and JS RegExp filters match only the intended durations and counts")
def then_assert_results(world: dict[str, Any]) -> None:
    assert world["omni_rtl"] == ("3", "٦ ثانية")
    assert world["omni_ltr"] == ("5", "8s")
    assert world["extend"] == (True, "6")
    assert world["duration_ids"] == ["d-ar-6", "d-fa-6"]
    assert world["count_ids"] == ["c-ar-2", "c-ar-2-word", "c-en-2"]
