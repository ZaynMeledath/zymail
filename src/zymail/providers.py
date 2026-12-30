from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import httpx

from .ai import Provider
from .config import Problem, Settings, Temporary
from .native import AnthropicAdapter, GoogleAdapter
from .openai_adapter import OpenAIAdapter

ADAPTERS = {
    "openai": OpenAIAdapter,
    "anthropic": AnthropicAdapter,
    "google": GoogleAdapter,
}


def provider_name(name: str) -> str:
    name = name.strip().lower()
    if name not in ADAPTERS:
        raise Problem("Choose an AI provider from " + ", ".join(ADAPTERS) + ".")
    return name


def saved(profile: Settings, provider: str) -> str:
    return (
        profile.model
        if profile.ai_provider == provider
        else profile.saved_models.get(provider, "")
    )


def remember(profile: Settings, provider: str, model: str) -> None:
    if profile.model:
        profile.saved_models[profile.ai_provider] = profile.model
    profile.ai_provider = provider
    profile.model = model
    profile.saved_models.pop(provider, None)


@contextmanager
def api_errors(name: str) -> Iterator[None]:
    """Keep request payloads, credentials and SDK diagnostics out of history."""
    try:
        yield
    except Problem:
        raise
    except Exception as exc:  # noqa: BLE001 - translate provider errors at the boundary
        code = getattr(exc, "status_code", None) or getattr(
            getattr(exc, "response", None), "status_code", None
        )
        if code in (401, 403):
            message = "access denied. Check permissions or replace the key with zymail provider select --new-key."
        elif code == 429:
            message = "quota or rate limit reached. Check billing and retry later."
        elif code in (400, 404, 410, 422):
            message = "rejected the model, tool or request. Check the key, run zymail models refresh and zymail model select."
        else:
            message = (
                "request failed. Check connectivity and model support, then retry."
            )
        kind = (
            Temporary
            if code in (408, 429, 500, 502, 503, 504)
            or isinstance(
                exc,
                (
                    TimeoutError,
                    ConnectionError,
                    httpx.TimeoutException,
                    httpx.NetworkError,
                ),
            )
            else Problem
        )
        raise kind(f"{ADAPTERS[name].label} {message}") from None


def connect(name: str, key: str) -> Provider:
    if not key:
        raise Problem("Missing AI key. Run zymail provider select.")
    with api_errors(name):
        return ADAPTERS[name](key)
