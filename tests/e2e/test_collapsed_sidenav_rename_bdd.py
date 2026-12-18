"""A real browser with every request intercepted. No account or Flow writes.

The page reproduces the DOM reported in #2145 for Flow's agent-centric layout: with
``localStorage['flow-sidenav-collapsed'] === 'true'`` the header shows only the rail's
``left_panel_open`` toggle and no ``flow-editable-text``; the toggle stores the rail as open and
mounts the title input. The open layout keeps a hidden expand toggle ahead of the input, so a
wait that took the first match in document order would stall on it.
"""

from __future__ import annotations

import asyncio
import json
from collections import Counter
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.async_api import Locator, Route, async_playwright
from pytest_bdd import given, scenarios, then, when

from gflow_cli.api.transports import migrated_composer as mc
from gflow_cli.errors import UiSelectorDriftError

scenarios("../features/collapsed_sidenav_rename.feature")

_PROJECT = "11111111-1111-4111-8111-111111111111"
_TITLE = "Renamed title"


def _project_page(
    *,
    collapsed_prefix: str = "",
    persistent_prefix: str = "",
    title_delay_ms: int = 0,
    icon: str = "i",
) -> str:
    prefix_js = json.dumps(collapsed_prefix)
    return f"""{persistent_prefix}<div id="header"></div>
<script>
const header = document.getElementById("header");
const collapsedPrefix = {prefix_js};
const titleDelayMs = {int(title_delay_ms)};
const renderExpanded = () => {{
  header.className = "project-header-row";
  header.innerHTML =
    '<button style="display:none"><i class="google-symbols">left_panel_open</i></button>' +
    '<button><i class="google-symbols">left_panel_close</i></button>' +
    '<flow-editable-text><input value="Flow default"></flow-editable-text>';
  header.querySelector("input").onkeydown = (event) => {{
    if (event.key === "Enter") fetch("/batchexecute?rpcids=o8DA4").catch(() => {{}});
  }};
}};
const render = () => {{
  if (localStorage.getItem("flow-sidenav-collapsed") === "true") {{
    header.className = "project-header-row is-collapsed";
    header.innerHTML =
      collapsedPrefix +
      '<button id="open"><{icon} class="google-symbols">left_panel_open</{icon}></button>';
    document.getElementById("open").onclick = () => {{
      localStorage.setItem("flow-sidenav-collapsed", "false");
      render();
    }};
    return;
  }}
  if (titleDelayMs > 0) {{
    header.className = "project-header-row";
    header.innerHTML =
      '<button id="open"><{icon} class="google-symbols">left_panel_open</{icon}></button>';
    setTimeout(renderExpanded, titleDelayMs);
    return;
  }}
  renderExpanded();
}};
render();
</script>"""


@given("a project page whose left rail is collapsed", target_fixture="page_setup")
def rail_collapsed() -> tuple[bool, str, str, float, int, str]:
    return (True, "", "", 10.0, 0, "i")


@given("a project page whose left rail is open", target_fixture="page_setup")
def rail_open() -> tuple[bool, str, str, float, int, str]:
    return (False, "", "", 10.0, 0, "i")


@given(
    "an open project page whose expand toggle renders before the title input",
    target_fixture="page_setup",
)
def rail_open_toggle_renders_first() -> tuple[bool, str, str, float, int, str]:
    return (False, "", "", 10.0, 300, "i")


@given(
    "a collapsed project page with a hidden expand toggle ahead of the visible one",
    target_fixture="page_setup",
)
def rail_collapsed_with_hidden_toggle() -> tuple[bool, str, str, float, int, str]:
    decoy = '<button style="display:none"><i class="google-symbols">left_panel_open</i></button>'
    return (True, decoy, "", 2.0, 0, "i")


@given(
    "a collapsed project page with a CSS-hidden title input",
    target_fixture="page_setup",
)
def rail_collapsed_with_hidden_title_input() -> tuple[bool, str, str, float, int, str]:
    decoy = (
        '<flow-editable-text style="display:none"><input value="Flow default"></flow-editable-text>'
    )
    return (True, decoy, "", 2.0, 0, "i")


@given(
    "a collapsed project page with a persistent CSS-hidden title input",
    target_fixture="page_setup",
)
def rail_collapsed_with_persistent_hidden_title_input() -> tuple[bool, str, str, float, int, str]:
    decoy = (
        '<flow-editable-text style="display:none">'
        '<input id="hidden-title" value="Hidden decoy"></flow-editable-text>'
    )
    return (True, "", decoy, 2.0, 0, "i")


@given(
    "a collapsed project page whose expand toggle draws its ligature in a mat-icon",
    target_fixture="page_setup",
)
def rail_collapsed_mat_icon_toggle() -> tuple[bool, str, str, float, int, str]:
    return (True, "", "", 10.0, 0, "mat-icon")


@given(
    "a collapsed project page with a second visible expand toggle ahead of the rail's",
    target_fixture="page_setup",
)
def rail_collapsed_with_visible_decoy() -> tuple[bool, str, str, float, int, str]:
    decoy = '<button id="decoy"><i class="google-symbols">left_panel_open</i></button>'
    return (True, decoy, "", 2.0, 0, "i")


_ADD_DECOY_JS = """
if (!document.getElementById("decoy")) {
  document.getElementById("header").insertAdjacentHTML(
    "afterbegin",
    '<button id="decoy"><i class="google-symbols">left_panel_open</i></button>',
  );
}
"""


@given(
    "a collapsed project page that adds a second visible expand toggle once the toggles are"
    " counted",
    target_fixture="page_setup",
)
def rail_collapsed_decoy_after_count(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[bool, str, str, float, int, str]:
    """The decoy lands between the unique-toggle count and the click."""
    real_count = Locator.count

    async def count_then_add_decoy(self: Locator) -> int:
        shown = await real_count(self)
        if "left_panel_open" in str(self) and shown == 1:
            await self.page.evaluate(_ADD_DECOY_JS)
        return shown

    monkeypatch.setattr(Locator, "count", count_then_add_decoy)
    return (True, "", "", 2.0, 0, "i")


@when("the project is renamed", target_fixture="outcome")
def rename(
    page_setup: tuple[bool, str, str, float, int, str],
) -> tuple[str, Counter[str], str | None, str | None]:
    collapsed, collapsed_prefix, persistent_prefix, timeout_s, title_delay_ms, icon = page_setup
    page_html = _project_page(
        collapsed_prefix=collapsed_prefix,
        persistent_prefix=persistent_prefix,
        title_delay_ms=title_delay_ms,
        icon=icon,
    )
    counts: Counter[str] = Counter()

    async def drive() -> tuple[str, str | None, str | None]:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(
                headless=True,
                args=["--host-resolver-rules=MAP flow.google.com ~NOTFOUND"],
            )
            try:
                context = await browser.new_context()
                flag = "true" if collapsed else "false"
                await context.add_init_script(
                    f"localStorage.getItem('flow-sidenav-collapsed') === null && "
                    f"localStorage.setItem('flow-sidenav-collapsed', '{flag}');"
                )
                page = await context.new_page()

                async def respond(route: Route) -> None:
                    url = urlsplit(route.request.url)
                    rpc = parse_qs(url.query).get("rpcids", [""])[0]
                    if rpc == mc.RENAME_PROJECT_RPC:
                        counts["rename"] += 1
                        frame = [["wrb.fr", rpc, json.dumps([_TITLE]), None, None, None, "1"]]
                        await route.fulfill(body=")]}'\n10\n" + json.dumps(frame) + "\n")
                    elif url.path == f"/project/{_PROJECT}":
                        await route.fulfill(body=page_html, content_type="text/html")
                    else:
                        counts["unexpected"] += 1
                        await route.abort()

                await context.route("**/*", respond)

                async def toggle_clicked(which: int) -> None:
                    counts["toggle" if which == 1 else "decoy"] += 1

                await page.expose_function("__toggleClicked", toggle_clicked)
                await page.add_init_script(
                    "document.addEventListener('click', (e) => {"
                    " if (e.target.closest('#open')) window.__toggleClicked(1);"
                    " if (e.target.closest('#decoy')) window.__toggleClicked(2); }, true);"
                )
                try:
                    saved = await mc.rename_project(page, _PROJECT, _TITLE, timeout_s=timeout_s)
                except UiSelectorDriftError:
                    saved = "selector drift"
                stored = await page.evaluate("localStorage.getItem('flow-sidenav-collapsed')")
                hidden_val = await page.evaluate(
                    "document.getElementById('hidden-title')?.value ?? null"
                )
                return saved, stored, hidden_val
            finally:
                await browser.close()

    saved, stored, hidden_val = asyncio.run(drive())
    return saved, counts, stored, hidden_val


@then("the rail's expand toggle was clicked once")
def toggle_clicked_once(outcome: tuple[str, Counter[str], str | None, str | None]) -> None:
    _, counts, stored, _ = outcome
    assert counts["toggle"] == 1
    assert stored == "false"  # Flow itself stores the rail as open


@then("the rail's expand toggle was not clicked")
def toggle_not_clicked(outcome: tuple[str, Counter[str], str | None, str | None]) -> None:
    _, counts, stored, _ = outcome
    assert counts["toggle"] == 0
    assert stored == "false"


@then("the rename was sent once and Flow's title is returned")
def renamed(outcome: tuple[str, Counter[str], str | None, str | None]) -> None:
    saved, counts, _, _ = outcome
    assert saved == _TITLE
    assert counts["rename"] == 1
    assert counts["unexpected"] == 0


@then("the hidden title input was not typed into")
def hidden_input_untouched(outcome: tuple[str, Counter[str], str | None, str | None]) -> None:
    _, _, _, hidden_val = outcome
    assert hidden_val == "Hidden decoy"


@then("no expand toggle was clicked and the rename reports selector drift")
def ambiguous_not_clicked(outcome: tuple[str, Counter[str], str | None, str | None]) -> None:
    saved, counts, stored, _ = outcome
    assert (counts["toggle"], counts["decoy"], counts["rename"]) == (0, 0, 0)
    assert saved == "selector drift"
    assert stored == "true"
