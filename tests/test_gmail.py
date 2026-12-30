import base64
import hashlib
import json
import sys
import time
from datetime import datetime, timedelta, timezone
from email import policy
from email.parser import BytesParser
from io import BytesIO
from types import SimpleNamespace as NS
from unittest.mock import MagicMock, Mock
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from typer.testing import CliRunner

from zymail import ai, cli, delivery, manage
from zymail import google_auth as auth
from zymail.config import Problem, Settings, load
from zymail.secrets import account


@pytest.fixture
def profile(tmp_path, monkeypatch):
    cv = tmp_path / "résumé.pdf"
    cv.write_bytes(b"PRIVATE_CV")
    profile = Settings(name="Test", sender="old@example.org", provider="gmail", cv=cv)
    (tmp_path / "config.json").write_text(profile.model_dump_json())
    monkeypatch.setattr(manage, "directory", lambda: tmp_path)
    monkeypatch.delenv("ZYMAIL_GOOGLE_CLIENT_FILE", raising=False)
    return profile


@pytest.fixture
def vault(monkeypatch):
    values = {}

    def store(key, value=None, **kwargs):
        if value:
            values[key] = value
        elif value == "":
            values.pop(key, None)
        return values.get(key, "")

    monkeypatch.setattr(auth, "secret", store)
    monkeypatch.setattr(manage, "secret", store)
    return values


@pytest.fixture
def connected(profile, vault):
    vault[auth.KEY] = auth.Tokens(
        email=profile.sender,
        client_id="id",
        client_secret="client",
        access_token="ACCESS",
        refresh_token="REFRESH",
        expires_at=time.time() + 3600,
    ).model_dump_json()
    return profile


@pytest.fixture
def sdk(monkeypatch):
    class RefreshError(Exception):
        retryable = False

    class HttpError(Exception):
        def __init__(self, status):
            self.resp = NS(status=status)

    credentials = Mock(
        token="ACCESS",
        refresh_token="REFRESH",
        client_id="desktop",
        client_secret="CLIENT_SECRET",
        granted_scopes=[auth.SEND],
        expiry=datetime.now(timezone.utc) + timedelta(hours=1),
    )
    flow = Mock(credentials=credentials)
    flow.authorization_url.return_value = (
        "https://accounts.google.com/o/oauth2/v2/auth?state=state",
        "state",
    )
    factory = Mock(return_value=flow)
    build = MagicMock()
    service = build.return_value.__enter__.return_value
    send = service.users.return_value.messages.return_value.send
    for module, attrs in {
        "google_auth_oauthlib.flow": dict(
            InstalledAppFlow=NS(from_client_config=factory)
        ),
        "google.auth.exceptions": dict(
            RefreshError=RefreshError, TransportError=OSError
        ),
        "google.auth.transport.requests": dict(Request=Mock()),
        "google.oauth2.credentials": dict(Credentials=Mock(return_value=credentials)),
        "googleapiclient.discovery": dict(build=build),
        "googleapiclient.errors": dict(HttpError=HttpError),
        "google_auth_httplib2": dict(AuthorizedHttp=Mock()),
        "httplib2": dict(Http=Mock()),
    }.items():
        monkeypatch.setitem(sys.modules, module, NS(**attrs))
    return NS(
        credentials=credentials,
        flow=flow,
        factory=factory,
        send=send,
        execute=send.return_value.execute,
        error=HttpError,
        refresh_error=RefreshError,
    )


def test_browser_login_status_logout(
    tmp_path, profile, vault, monkeypatch, capsys, sdk
):
    vault[account(profile)] = "legacy"
    userinfo = Mock(
        return_value=httpx.Response(
            200, json={"email": "new@example.org", "email_verified": True}
        )
    )
    monkeypatch.setattr(httpx, "get", userinfo)
    (tmp_path / "google-client.json").write_text(
        json.dumps(
            {"installed": {"client_id": "desktop", "client_secret": "CLIENT_SECRET"}}
        )
    )
    query = {}

    class LocalServer(auth.HTTPServer):
        def __init__(self, address, handler):
            assert address == ("127.0.0.1", 0)
            super().__init__(address, handler, bind_and_activate=False)
            self.server_port = 12345

        def handle_request(self):
            for state, expected in [("bogus", 400), (query["state"][0], 200)]:
                request = Mock()
                request.makefile.return_value = BytesIO(
                    f"GET /?state={state}&code=AUTH_CODE HTTP/1.0\r\n\r\n".encode()
                )
                self.finish_request(request, ("127.0.0.1", 1234))
                assert (
                    request.sendall.call_args_list[0]
                    .args[0]
                    .startswith(f"HTTP/1.0 {expected}".encode())
                )

    monkeypatch.setattr(auth, "HTTPServer", LocalServer)

    def browser(url):
        assert url.startswith("https://accounts.google.com/o/oauth2/v2/auth?")
        query.update(parse_qs(urlsplit(url).query))
        return True

    monkeypatch.setattr(auth.webbrowser, "open", browser)
    post = Mock(return_value=httpx.Response(200))
    monkeypatch.setattr(httpx, "post", post)
    monkeypatch.setattr(sys, "argv", ["zymail", "auth", "login"])
    with pytest.raises(SystemExit) as result:
        cli.main()
    assert result.value.code == 0
    assert sdk.factory.call_args.kwargs == {
        "scopes": [
            "openid",
            "https://www.googleapis.com/auth/userinfo.email",
            auth.SEND,
        ],
        "autogenerate_code_verifier": True,
    }
    sdk.flow.authorization_url.assert_called_once_with(
        prompt="select_account consent", access_type="offline"
    )
    assert sdk.flow.redirect_uri == "http://127.0.0.1:12345/"
    sdk.flow.fetch_token.assert_called_once_with(code="AUTH_CODE", timeout=30)
    assert load(tmp_path).sender == "new@example.org"
    assert load(tmp_path).name == profile.name
    assert auth.cached().email == "new@example.org"
    assert userinfo.call_args.kwargs["headers"]["Authorization"] == "Bearer ACCESS"
    assert account(profile) not in vault
    runner = CliRunner()
    status = runner.invoke(cli.app, ["auth", "status"])
    assert "new@example.org" in status.output
    sdk.credentials.refresh.assert_called_once()
    output = capsys.readouterr()
    for secret in ["CLIENT_SECRET", "ACCESS", "REFRESH", "AUTH_CODE"]:
        assert (
            secret
            not in output.out
            + output.err
            + status.output
            + (tmp_path / "config.json").read_text()
        )
    assert runner.invoke(cli.app, ["auth", "logout"]).exit_code == 0
    post.assert_called_with(
        "https://oauth2.googleapis.com/revoke", data={"token": "REFRESH"}, timeout=20
    )
    assert not vault
    assert "signed out" in runner.invoke(cli.app, ["auth", "status"]).output


def test_refresh_send(connected, sdk):
    tokens = auth.cached()
    tokens.expires_at = 0
    auth.secret(auth.KEY, tokens.model_dump_json())
    sdk.credentials.token = "NEW"
    draft = ai.Draft(subject="Résumé", body="Hello 北京", company="Test", sources=[])
    delivery.deliver(connected, "hr@example.org", draft, connected.cv)
    sdk.credentials.refresh.assert_called_once()
    assert auth.cached().refresh_token == "REFRESH"
    assert auth.cached().access_token == "NEW"
    assert sdk.send.call_args.kwargs["userId"] == connected.sender
    sdk.execute.assert_called_once_with(num_retries=0)
    raw = base64.urlsafe_b64decode(sdk.send.call_args.kwargs["body"]["raw"])
    msg = BytesParser(policy=policy.default).parsebytes(raw)
    assert msg["To"] == "hr@example.org" and msg["Subject"] == draft.subject
    assert msg.get_body().get_content().strip() == draft.body
    cv = next(msg.iter_attachments())
    assert cv.get_filename() == connected.cv.name
    assert cv.get_payload(decode=True) == b"PRIVATE_CV"


def test_reauth(connected, sdk):
    sdk.execute.side_effect = sdk.error(401)
    sdk.credentials.refresh.side_effect = sdk.refresh_error("SECRET")
    with pytest.raises(Problem, match="auth login"):
        delivery.gmail(connected, Mock(as_bytes=lambda: b"msg"))
    sdk.execute.assert_called_once()


def test_unknown(connected, sdk):
    sdk.execute.side_effect = TimeoutError("SECRET")
    with pytest.raises(delivery.Uncertain, match="Check Sent"):
        delivery.gmail(connected, Mock(as_bytes=lambda: b"msg"))
    sdk.execute.assert_called_once()


def test_revoke_offline(connected, vault, monkeypatch):
    monkeypatch.setattr(httpx, "post", Mock(side_effect=httpx.ConnectError("SECRET")))
    with pytest.raises(Problem, match="myaccount.google.com"):
        auth.logout()
    assert not vault


def test_no_gmail_smtp(profile):
    profile.provider = "custom"
    profile.host = "SMTP.GMAIL.COM."
    with pytest.raises(Problem, match="Choose Gmail"):
        profile.check_smtp()


def test_no_send_without_matching_account(connected, monkeypatch):
    post = Mock()
    monkeypatch.setattr(httpx, "post", post)
    connected.sender = "wrong@example.org"
    with pytest.raises(Problem, match="auth login"):
        delivery.gmail(connected, Mock(as_bytes=lambda: b"msg"))
    post.assert_not_called()


def test_partial_consent(sdk):
    sdk.credentials.granted_scopes = ["email"]
    with pytest.raises(Problem, match="send permission"):
        auth.save("me@example.org", sdk.credentials)


def test_refresh_after_rejection(connected, sdk):
    sdk.execute.side_effect = [sdk.error(401), {"id": "ok"}]
    sdk.credentials.refresh_token = "ROTATED"
    delivery.gmail(connected, Mock(as_bytes=lambda: b"msg"))
    assert sdk.execute.call_count == 2
    assert auth.cached().refresh_token == "ROTATED"


@pytest.mark.parametrize("content", [None, "invalid", '{"web":{"client_id":"id"}}'])
def test_invalid_client(tmp_path, content):
    path = tmp_path / "credentials.json"
    if content:
        path.write_text(content)
    with pytest.raises(Problem, match="Desktop app"):
        auth.login(path)


def test_installed_google_libraries(tmp_path, monkeypatch):
    """Exercise real PKCE and the generated Gmail API request offline in CI."""
    flow_module = pytest.importorskip("google_auth_oauthlib.flow")
    import httplib2
    from google_auth_httplib2 import AuthorizedHttp

    path = tmp_path / "credentials.json"
    path.write_text(
        json.dumps({"installed": {"client_id": "desktop", "client_secret": "secret"}})
    )
    flow = flow_module.InstalledAppFlow.from_client_config(
        auth.desktop_client(path),
        scopes=auth.LOGIN_SCOPES,
        autogenerate_code_verifier=True,
    )
    flow.redirect_uri = "http://127.0.0.1:12345/"
    url, _ = flow.authorization_url()
    query = parse_qs(urlsplit(url).query)
    assert query["scope"][0].split() == auth.LOGIN_SCOPES
    assert query["code_challenge_method"] == ["S256"]
    digest = hashlib.sha256(flow.code_verifier.encode()).digest()
    assert query["code_challenge"] == [
        base64.urlsafe_b64encode(digest).decode().rstrip("=")
    ]
    request = Mock(return_value=(httplib2.Response({"status": "200"}), b'{"id":"ok"}'))
    monkeypatch.setattr(
        AuthorizedHttp,
        "request",
        lambda self, *args, **kwargs: request(*args, **kwargs),
    )
    assert delivery.gmail_send("me@example.org", "TOKEN", "YWJj") == 200
    request.assert_called_once()
    assert "/messages/send" in request.call_args.args[0]


def test_denied_consent_keeps_previous_credentials(
    tmp_path, connected, vault, monkeypatch, sdk
):
    path = tmp_path / "credentials.json"
    path.write_text(
        json.dumps({"installed": {"client_id": "id", "client_secret": "secret"}})
    )
    before = vault.copy()

    class Denial(auth.HTTPServer):
        def __init__(self, address, handler):
            super().__init__(address, handler, bind_and_activate=False)
            self.server_port = 12345

        def handle_request(self):
            request = Mock()
            request.makefile.return_value = BytesIO(
                b"GET /?state=state&error=access_denied HTTP/1.0\r\n\r\n"
            )
            self.finish_request(request, ("127.0.0.1", 1234))

    monkeypatch.setattr(auth, "HTTPServer", Denial)
    monkeypatch.setattr(auth.webbrowser, "open", lambda url: True)
    with pytest.raises(Problem, match="cancelled or denied"):
        auth.login(path)
    sdk.flow.fetch_token.assert_not_called()
    assert vault == before


def test_missing_credentials_no_submission(profile, vault, sdk):
    with pytest.raises(Problem, match="auth login"):
        delivery.gmail(profile, Mock(as_bytes=lambda: b"msg"))
    sdk.send.assert_not_called()


def test_active_token_no_refresh(connected, sdk):
    assert auth.access_token(connected.sender) == "ACCESS"
    sdk.credentials.refresh.assert_not_called()


@pytest.mark.parametrize(
    "info", [{}, {"email": "wrong@example.org", "email_verified": False}]
)
def test_unverified_email_preserves_connection(
    connected, vault, monkeypatch, sdk, tmp_path, info
):
    path = tmp_path / "credentials.json"
    path.write_text(
        json.dumps({"installed": {"client_id": "id", "client_secret": "secret"}})
    )
    before = vault.copy()
    monkeypatch.setattr(auth, "authorize", lambda flow: "CODE")
    monkeypatch.setattr(httpx, "get", Mock(return_value=httpx.Response(200, json=info)))
    with pytest.raises(Problem, match="verified email"):
        auth.login(path)
    assert vault == before
