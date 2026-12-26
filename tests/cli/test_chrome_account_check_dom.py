"""The account check reads only Google's account control, on a real DOM.

Run in a real browser against fixtures, because a mocked true/false cannot show which
element the selector reads. Kept apart from the async tests: a sync Playwright session
holds an event loop in this thread for the module's lifetime.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from playwright.sync_api import Browser, sync_playwright

from gflow_cli.cli_chrome_i2v import account_check_script

ACCOUNT = "owner@example.com"
SIGNOUT = "https://accounts.google.com/SignOutOptions?hl=en&continue=x"


def _anchor(email: str, name: str = "Owner") -> str:
    return f'<a href="{SIGNOUT}" aria-label="Google Account: {name} ({email})">me</a>'


@pytest.fixture(scope="module")
def browser() -> Iterator[Browser]:
    with sync_playwright() as p:
        missing: list[str] = []
        # Playwright's Chromium, else an installed Google Chrome (a fresh temporary profile).
        for options in ({}, {"channel": "chrome"}):
            try:
                b = p.chromium.launch(**options)
                break
            except Exception as exc:  # pragma: no cover - depends on the machine
                # Skip only a missing browser; any other launch failure is a real failure.
                if "Executable doesn't exist" not in str(exc) and "is not found" not in str(exc):
                    raise
                missing.append(str(exc).splitlines()[0])
        else:  # pragma: no cover
            pytest.skip(f"No Chromium or Chrome to run the DOM check: {missing}")
        yield b
        b.close()


def _check(browser: Browser, html: str, account: str = ACCOUNT) -> object:
    page = browser.new_page()
    try:
        page.set_content(html)
        return page.evaluate(account_check_script(account))
    finally:
        page.close()


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        pytest.param(_anchor(ACCOUNT), True, id="the-account-control-names-the-account"),
        pytest.param(_anchor("OWNER@Example.com"), True, id="case-insensitive"),
        pytest.param(_anchor("other@example.com"), False, id="another-account-signed-in"),
        pytest.param("<main>no account control</main>", False, id="no-account-control"),
        pytest.param(_anchor(ACCOUNT) + _anchor(ACCOUNT), False, id="two-controls-ambiguous"),
        pytest.param(
            _anchor("other@example.com") + f'<div aria-label="Shared with ({ACCOUNT})"></div>',
            False,
            id="address-elsewhere-cannot-pass",
        ),
        pytest.param(
            _anchor(ACCOUNT) + '<div aria-label="Shared with (someone@else.com)"></div>',
            True,
            id="other-address-elsewhere-does-not-break-it",
        ),
        pytest.param(
            f'<a href="{SIGNOUT}" aria-label="{ACCOUNT} / x@y.com">me</a>',
            False,
            id="two-addresses-on-the-control",
        ),
        pytest.param(
            f'<a href="{SIGNOUT}" aria-label="Tài khoản Google: Chủ {ACCOUNT}">me</a>',
            True,
            id="localized-label-no-parentheses",
        ),
    ],
)
def test_account_check_reads_only_the_account_control(
    browser: Browser, html: str, expected: bool
) -> None:
    assert _check(browser, html) is expected
