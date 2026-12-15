"""Redaction utilities for sensitive text in error messages, payloads, and logs."""

from __future__ import annotations

from gflow_cli.data.redaction import redact_error_detail

__all__ = ["redact_prompt", "redact_sensitive_text"]

PROMPT_REDACTION_MIN_LENGTH = 8  # Short matches corrupt ordinary words in provider errors.


def redact_sensitive_text(text: str) -> str:
    """Scrub sensitive information (tokens, credentials, signed URLs) from free-text strings."""
    if not text:
        return ""
    return redact_error_detail(text)


def redact_prompt(text: str, prompt: str) -> str:
    """Redact an echoed prompt only when its stripped value is specific enough."""
    prompt = prompt.strip()
    if len(prompt) < PROMPT_REDACTION_MIN_LENGTH:
        return text
    return text.replace(prompt, "<redacted:prompt>")
