import sys
from types import SimpleNamespace as NS
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError

from zymail import ai, secrets
from zymail.config import Problem, address, website


@pytest.fixture
def draft():
    return ai.Draft(
        subject="Développeur", body="Hello 北京", company="Test", sources=[]
    )


@pytest.mark.parametrize(
    "value",
    [
        "a@localhost",
        "User <user@example.com>",
        "a@b.com\r\nBcc: victim@evil.com",
        "x@@example.com",
        "a@example.com,b@example.com",
    ],
)
def test_invalid_address(value):
    with pytest.raises(Problem):
        address(value)


@pytest.mark.parametrize(
    "value",
    [
        "file:///etc/passwd",
        "https://127.0.0.1",
        "https://user:pw@example.com",
        "https://example.com?token=123",
        "https://localhost",
    ],
)
def test_invalid_site(value):
    with pytest.raises(Problem):
        website(value)


def test_headers(draft):
    with pytest.raises(ValidationError):
        ai.Draft(**{**draft.model_dump(), "subject": "Test\nBcc: user@example.org"})


def test_keychain(monkeypatch):
    values = {}
    backend = NS(
        get_password=lambda service, user: values.get((service, user)),
        set_password=lambda service, user, value: values.update(
            {(service, user): value}
        ),
        delete_password=lambda service, user: values.pop((service, user)),
    )
    monkeypatch.setattr(secrets, "vault", lambda: backend)
    for value in ("a" * 12000, "b" * 2000, ""):
        secrets.windows_secret(backend, "cache", value)
        assert secrets.windows_secret(backend, "cache", None) == (value or None)
    assert not values
    secrets.secret("openai", "abc")
    assert secrets.secret("openai") == "abc"
    secrets.secret("openai", "")
    with pytest.raises(Problem):
        secrets.secret("openai")


def test_no_plaintext_backend(monkeypatch):
    monkeypatch.setitem(sys.modules, "keyring", NS(get_keyring=lambda: object()))
    with pytest.raises(Problem, match="keychain"):
        secrets.secret("key", "password")


def test_client_options(monkeypatch):
    sdk = MagicMock()
    monkeypatch.setitem(sys.modules, "openai", sdk)
    from zymail.openai_adapter import client

    client("key")
    options = sdk.OpenAI.call_args.kwargs
    assert options["timeout"] > 0 and options["max_retries"] > 0
