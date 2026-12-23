"""Read visible Google account labels from already-open, approved Chrome tabs."""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any, cast
from urllib.parse import urlsplit

from gflow_cli.chrome_devtools_mcp import call_tool, chrome_session

_HOSTS = frozenset(
    {
        "google.com",
        "www.google.com",
        "mail.google.com",
        "drive.google.com",
        "myaccount.google.com",
        "www.youtube.com",
        "gemini.google.com",
        "aistudio.google.com",
        "one.google.com",
        "docs.google.com",
    }
)
_EMAIL = re.compile(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}")


def google_origin(url: str) -> str | None:
    """Allow only exact HTTPS Google service origins, never page paths or content."""
    try:
        parts = urlsplit(url)
        if (
            parts.scheme != "https"
            or parts.hostname not in _HOSTS
            or parts.username
            or parts.password
            or parts.port not in (None, 443)
        ):
            return None
        return f"https://{parts.hostname}"
    except ValueError:
        return None


def account_from_result(result: object) -> str | None:
    if not isinstance(result, dict):
        return None
    message: object = cast("dict[str, Any]", result).get("message")
    match = re.search(r"```json\s*(.*?)\s*```", message, re.S) if isinstance(message, str) else None
    try:
        value: object = json.loads(match.group(1)) if match else None
    except (ValueError, TypeError):
        return None
    return value if isinstance(value, str) and _EMAIL.fullmatch(value) else None


def account_label_script(origin: str) -> str:
    """Return only a single visible Google Account button's email."""
    return """() => {
      if (location.origin !== ORIGIN) return null;
      const emails = [];
      const buttons = document.querySelectorAll('a[href^="https://accounts.google.com/"][aria-label]');
      for (const a of buttons) {
        if (!a.checkVisibility({checkOpacity:true, checkVisibilityCSS:true})) continue;
        const label = a.getAttribute('aria-label') || '';
        if (!/^Google Account(?:\\s|:)/i.test(label)) continue;
        const matches = label.match(/[\\w.+-]+@[\\w.-]+\\.[A-Za-z]{2,}/g) || [];
        if (matches.length === 1) emails.push(matches[0]);
      }
      const unique = [...new Set(emails.map(e => e.toLowerCase()))];
      return unique.length === 1 ? unique[0] : null;
    }""".replace("ORIGIN", json.dumps(origin))


async def discover_google_accounts() -> tuple[list[str], bool]:
    """Return identities from existing Google tabs; flag timeouts and failed tabs."""
    accounts: set[str] = set()
    incomplete = False
    async with chrome_session() as session:
        listing: object = await asyncio.wait_for(call_tool(session, "list_pages", {}), 15)
        pages: object = (
            cast("dict[str, Any]", listing).get("pages") if isinstance(listing, dict) else None
        )
        if not isinstance(pages, list):
            raise ValueError("Chrome did not return its page list.")
        deadline = asyncio.get_running_loop().time() + 30
        for item in cast("list[object]", pages):
            if not isinstance(item, dict):
                continue
            row = cast("dict[str, Any]", item)
            url, page_id = row.get("url"), row.get("id")
            origin = google_origin(url) if isinstance(url, str) else None
            if not origin or not isinstance(page_id, int):
                continue
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                incomplete = True
                break
            try:
                result: object = await asyncio.wait_for(
                    call_tool(
                        session,
                        "evaluate_script",
                        {
                            "pageId": page_id,
                            "function": account_label_script(origin),
                            "waitForStableDom": False,
                        },
                    ),
                    min(5, remaining),
                )
                account = account_from_result(result)
                if account:
                    accounts.add(account.casefold())
            except Exception:
                incomplete = True
    return sorted(accounts), incomplete
