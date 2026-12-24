"""Google identities come only from visible account labels on allowlisted origins."""

from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, patch

import pytest

from gflow_cli.chrome_google_accounts import (
    account_from_result,
    discover_google_accounts,
    google_origin,
)


@pytest.mark.parametrize(
    "url",
    [
        "http://www.google.com/",
        "https://www.google.com.evil.test/",
        "https://www.google.com@evil.test/",
        "https://www.google.com:444/",
        "https://example.com/",
        "chrome://settings/",
    ],
)
def test_untrusted_origins_are_rejected(url: str) -> None:
    assert google_origin(url) is None


def test_account_response_requires_one_plain_email() -> None:
    assert account_from_result({"message": '```json\n"one@example.com"\n```'}) == "one@example.com"
    assert (
        account_from_result({"message": '```json\n["one@example.com","two@example.com"]\n```'})
        is None
    )
    assert account_from_result({"message": '```json\n"invalid"\n```'}) is None


@pytest.mark.asyncio
async def test_one_failed_google_tab_does_not_hide_other_account() -> None:
    @asynccontextmanager
    async def session():
        yield object()

    async def tool(_session, name, args):
        if name == "list_pages":
            return {
                "pages": [
                    {"id": 1, "url": "https://mail.google.com/mail/u/0/"},
                    {"id": 2, "url": "https://www.google.com/search?q=private"},
                    {"id": 3, "url": "https://www.google.com.evil.test/"},
                ]
            }
        assert "private" not in args["function"]
        if args["pageId"] == 1:
            raise ValueError("unavailable")
        assert args["pageId"] == 2
        return {"message": '```json\n"one@example.com"\n```'}

    with (
        patch("gflow_cli.chrome_google_accounts.chrome_session", session),
        patch(
            "gflow_cli.chrome_google_accounts.call_tool", new=AsyncMock(side_effect=tool)
        ) as call,
    ):
        accounts, incomplete = await discover_google_accounts()
    assert accounts == ["one@example.com"]
    assert incomplete is True
    assert call.await_count == 3
