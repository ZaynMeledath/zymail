import base64
import smtplib
import sys
from email import policy
from email.parser import BytesParser
from types import SimpleNamespace as NS
from unittest.mock import MagicMock, Mock

import httpx
import pytest
from pydantic import ValidationError

from zymail import ai, delivery, secrets, templates
from zymail.config import Problem, Settings, address, website


@pytest.fixture
def profile(tmp_path, monkeypatch):
    cv = tmp_path / "résumé.pdf"
    cv.write_bytes(b"CV")
    monkeypatch.setattr(delivery, "secret", lambda *args, **kw: "token")
    return Settings(name="Tést", sender="sender@example.org", provider="gmail", cv=cv)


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


def test_smtp(profile, draft, monkeypatch):
    factory = MagicMock()
    smtp = factory.return_value
    smtp.send_message.return_value = {}
    profile.provider = "custom"
    profile.host = "mail.example.org"
    profile.username = profile.sender
    profile.port = 465
    profile.security = "ssl"
    monkeypatch.setattr(smtplib, "SMTP_SSL", factory)
    delivery.deliver(profile, "hr@example.org", draft, profile.cv)
    assert factory.call_args.args == ("mail.example.org", 465)
    assert factory.call_args.kwargs["context"].check_hostname
    smtp.login.assert_called_once_with(profile.sender, "token")
    msg = smtp.send_message.call_args.args[0]
    parsed = BytesParser(policy=policy.default).parsebytes(msg.as_bytes())
    assert parsed["Subject"] == draft.subject
    assert parsed.get_body().get_content().strip() == draft.body
    attachment = next(parsed.iter_attachments())
    assert attachment.get_filename() == profile.cv.name
    assert attachment.get_content_type() == "application/pdf"
    assert attachment.get_payload(decode=True) == b"CV"
    smtp.send_message.return_value = {"hr@example.org": (550, b"secret")}
    with pytest.raises(Problem, match="refused"):
        delivery.deliver(profile, "hr@example.org", draft, profile.cv)


def test_starttls(profile, draft, monkeypatch):
    factory = MagicMock()
    smtp = factory.return_value
    smtp.send_message.side_effect = smtplib.SMTPServerDisconnected()
    monkeypatch.setattr(smtplib, "SMTP", factory)
    profile.provider = "custom"
    profile.host = "mail.example.org"
    profile.username = "user"
    with pytest.raises(delivery.Uncertain):
        delivery.deliver(profile, "hr@example.org", draft, profile.cv)
    assert [call[0] for call in smtp.method_calls] == [
        "starttls",
        "login",
        "send_message",
        "quit",
    ]


def test_graph(profile, draft, monkeypatch):
    profile.provider = "outlook"
    monkeypatch.setattr(delivery, "outlook_login", lambda *args: "token")
    post = Mock(return_value=NS(status_code=202))
    monkeypatch.setattr(httpx, "post", post)
    delivery.deliver(profile, "hr@example.org", draft, profile.cv)
    assert b"application/pdf" in base64.b64decode(post.call_args.kwargs["content"])
    post.return_value.status_code = 403
    with pytest.raises(Problem, match="403"):
        delivery.deliver(profile, "hr@example.org", draft, profile.cv)
    post.side_effect = httpx.ReadTimeout("secret")
    with pytest.raises(delivery.Uncertain):
        delivery.deliver(profile, "hr@example.org", draft, profile.cv)


def test_msal(profile, monkeypatch):
    msal = MagicMock()
    monkeypatch.setitem(sys.modules, "msal", msal)
    app = msal.PublicClientApplication.return_value
    app.get_accounts.return_value = [{"username": profile.sender}]
    app.acquire_token_silent.return_value = None
    app.acquire_token_interactive.return_value = {
        "access_token": "ok",
        "id_token_claims": {"preferred_username": profile.sender},
    }
    assert delivery.outlook_login(profile, True) == "ok"
    with pytest.raises(Problem):
        delivery.outlook_login(profile, False)
    app.acquire_token_interactive.assert_called_once()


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


def test_cv_excluded(profile):
    with pytest.raises(Problem, match="CV"):
        templates.read(profile.cv, profile.cv)


def test_client_options(monkeypatch):
    sdk = MagicMock()
    monkeypatch.setitem(sys.modules, "openai", sdk)
    from zymail.openai_adapter import client

    client("key")
    options = sdk.OpenAI.call_args.kwargs
    assert options["timeout"] > 0 and options["max_retries"] > 0


@pytest.mark.parametrize(
    "status, error", [(429, delivery.Temporary), (503, delivery.Uncertain)]
)
def test_mail_retry_classification(profile, draft, monkeypatch, status, error):
    monkeypatch.setattr(delivery.google_auth, "access_token", lambda *a, **kw: "token")
    monkeypatch.setattr(delivery, "gmail_send", lambda *a: status)
    with pytest.raises(error):
        delivery.deliver(profile, "hr@example.org", draft, profile.cv)
    profile.provider = "outlook"
    monkeypatch.setattr(delivery, "outlook_login", lambda *args: "token")
    monkeypatch.setattr(httpx, "post", Mock(return_value=NS(status_code=status)))
    with pytest.raises(error):
        delivery.deliver(profile, "hr@example.org", draft, profile.cv)


def test_smtp_temporary_rejection(profile, draft, monkeypatch):
    factory = MagicMock()
    factory.return_value.send_message.side_effect = smtplib.SMTPRecipientsRefused(
        {"hr@example.org": (450, b"secret")}
    )
    monkeypatch.setattr(smtplib, "SMTP", factory)
    profile.provider = "custom"
    profile.host = "mail.example.org"
    profile.username = "user"
    with pytest.raises(delivery.Temporary):
        delivery.deliver(profile, "hr@example.org", draft, profile.cv)
