"""Identification headers for configured language model endpoints."""

from gflow_cli import __version__
from gflow_cli.llm_headers import llm_client_headers


def test_google_endpoint_gets_google_client_header() -> None:
    headers = llm_client_headers("https://generativelanguage.googleapis.com/v1beta")

    assert headers == {
        "User-Agent": f"gflow-cli/{__version__}",
        "x-goog-api-client": f"gflow-cli/{__version__}",
    }


def test_openrouter_root_and_subdomains_get_attribution_headers() -> None:
    for url in ("https://openrouter.ai/api", "https://models.openrouter.ai/v1"):
        headers = llm_client_headers(url)
        assert headers["HTTP-Referer"] == "https://github.com/ffroliva/gflow-cli"
        assert headers["X-Title"] == "gflow-cli"


def test_unrecognized_host_gets_only_user_agent() -> None:
    headers = llm_client_headers("https://not-openrouter.ai/v1")

    assert headers == {"User-Agent": f"gflow-cli/{__version__}"}


def test_host_matching_is_case_insensitive() -> None:
    headers = llm_client_headers("https://GENERATIVELANGUAGE.GOOGLEAPIS.COM/v1")

    assert "x-goog-api-client" in headers
