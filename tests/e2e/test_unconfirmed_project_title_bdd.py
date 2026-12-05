"""A real browser with every request intercepted. No account or Flow writes."""

from __future__ import annotations

import asyncio
import json
from collections import Counter
from typing import Any
from urllib.parse import parse_qs, urlsplit

from playwright.async_api import Page, Route, async_playwright
from pytest_bdd import given, scenarios, then, when

from gflow_cli.api.transports import migrated_composer as mc
from gflow_cli.errors import RpcResponseUnavailableError, is_retryable

scenarios("../features/unconfirmed_project_title.feature")

_PROJECT = "11111111-1111-4111-8111-111111111111"
_OTHER = "22222222-2222-4222-8222-222222222222"
_ROOT = """<flow-projects-page><button><mat-icon>add</mat-icon></button></flow-projects-page>
<script>
document.querySelector("button").onclick =
    () => fetch("/batchexecute?rpcids=jHPbke");
</script>"""
_PROJECT_PAGE = """<flow-editable-text><input value="Flow default"></flow-editable-text>
<script>
document.querySelector("input").onkeydown = (event) => {
    if (event.key === "Enter") fetch("/batchexecute?rpcids=o8DA4").catch(() => {});
};
</script>"""


@given("readback opens the same project", target_fixture="readback_project")
def same_project() -> str:
    return _PROJECT


@given("readback opens a different project", target_fixture="readback_project")
def other_project() -> str:
    return _OTHER


@when("Flow confirms creation and drops the title reply", target_fixture="outcome")
def lose_title_reply(readback_project: str) -> tuple[Any, Counter[str]]:
    counts: Counter[str] = Counter()

    async def drive() -> Any:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(
                headless=True,
                args=["--host-resolver-rules=MAP flow.google.com ~NOTFOUND"],
            )
            try:
                context = await browser.new_context()
                owner = await context.new_page()
                probes: list[Page] = []

                def remember_probe(probe: Page) -> None:
                    probes.append(probe)

                context.on("page", remember_probe)

                async def respond(route: Route) -> None:
                    url = urlsplit(route.request.url)
                    rpc = parse_qs(url.query).get("rpcids", [""])[0]
                    if rpc == mc.CREATE_PROJECT_RPC:
                        counts["create"] += 1
                        payload = json.dumps([_PROJECT, ["Flow default"]])
                        frame = [["wrb.fr", rpc, payload, None, None, None, "generic"]]
                        await route.fulfill(body=")]}'\n10\n" + json.dumps(frame) + "\n")
                    elif rpc == mc.RENAME_PROJECT_RPC:
                        counts["rename"] += 1
                        await route.abort()
                    elif url.path == "/":
                        await route.fulfill(body=_ROOT, content_type="text/html")
                    elif url.path == f"/project/{_PROJECT}":
                        body = _PROJECT_PAGE
                        if route.request.frame.page != owner and readback_project != _PROJECT:
                            # Stay inside the intercepted response, including the wrong-path case.
                            body = (
                                "<script>"
                                f"history.replaceState(null, '', '/project/{readback_project}');"
                                f"</script>{body}"
                            )
                        await route.fulfill(body=body, content_type="text/html")
                    else:
                        counts["unexpected"] += 1
                        await route.abort()

                await context.route("**/*", respond)
                try:
                    result = await mc.create_project(owner, "Wanted title", timeout_s=1.0)
                except RpcResponseUnavailableError as exc:
                    result = exc
                (probe,) = probes
                assert urlsplit(probe.url).path == f"/project/{readback_project}"
                assert probe.is_closed()
                return result
            finally:
                await browser.close()

    return asyncio.run(drive()), counts


@then("the created project is returned with its saved title")
def project_is_kept(outcome: tuple[Any, Counter[str]]) -> None:
    project, _ = outcome
    assert (project.project_id, project.title) == (_PROJECT, "Flow default")
    assert project.title_unconfirmed


@then("the response asks to reconcile without a generation charge")
def reconcile(outcome: tuple[Any, Counter[str]]) -> None:
    error, _ = outcome
    assert isinstance(error, RpcResponseUnavailableError)
    assert (error.charged, error.next_action) == ("no", "reconcile")
    assert _PROJECT in error.remediation_hint
    assert not is_retryable(error)


@then("only one create and one rename were attempted")
def writes_not_repeated(outcome: tuple[Any, Counter[str]]) -> None:
    _, counts = outcome
    assert counts == {"create": 1, "rename": 1}
