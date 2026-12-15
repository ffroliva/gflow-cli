"""Client identification headers for configured LLM endpoints."""

from __future__ import annotations

from urllib.parse import urlsplit

from gflow_cli import __version__


def llm_client_headers(url: str) -> dict[str, str]:
    """Return gflow identification headers, with provider headers for known hosts."""
    hostname = (urlsplit(url).hostname or "").lower()
    headers = {"User-Agent": f"gflow-cli/{__version__}"}
    if hostname == "generativelanguage.googleapis.com":
        headers["x-goog-api-client"] = f"gflow-cli/{__version__}"
    if hostname == "openrouter.ai" or hostname.endswith(".openrouter.ai"):
        headers["HTTP-Referer"] = "https://github.com/ffroliva/gflow-cli"
        headers["X-Title"] = "gflow-cli"
    return headers
