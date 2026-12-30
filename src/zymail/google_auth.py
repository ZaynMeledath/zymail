"""Desktop OAuth for the single Gmail connection."""

from __future__ import annotations

import json
import time
import webbrowser
from datetime import timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
from pydantic import BaseModel, Field, ValidationError

from .config import Problem, address
from .secrets import secret
from .ui import show

KEY = "gmail-oauth-v1"
TOKEN_URI = "https://oauth2.googleapis.com/token"
MISSING_LIBRARIES = "Google libraries missing. Reinstall ZyMail with pipx install --force . from the project directory."
SEND = "https://www.googleapis.com/auth/gmail.send"
LOGIN_SCOPES = ["openid", "https://www.googleapis.com/auth/userinfo.email", SEND]
LOGIN = "Gmail authorization missing or expired. Run zymail auth login."
REVOKE_FAILED = (
    "Local Gmail credentials removed. Could not confirm revocation. "
    "Remove access at https://myaccount.google.com/connections"
)


class Tokens(BaseModel):
    email: str
    client_id: str
    client_secret: str = Field(repr=False)
    access_token: str = Field(min_length=1, repr=False)
    refresh_token: str = Field(min_length=1, repr=False)
    expires_at: float


def cached() -> Tokens | None:
    value = secret(KEY, required=False)
    if not value:
        return None
    try:
        return Tokens.model_validate_json(value)
    except ValidationError:
        raise Problem("Invalid Gmail keychain entry. Run zymail auth login.") from None


def desktop_client(path: Path) -> dict:
    try:
        client = json.loads(path.read_text(encoding="utf-8"))["installed"]
        ident, key = client["client_id"], client["client_secret"]
        if (
            isinstance(ident, str)
            and ident.strip()
            and isinstance(key, str)
            and key.strip()
        ):
            # Never use arbitrary authorization or token endpoints from an input file.
            return {
                "installed": {
                    "client_id": ident,
                    "client_secret": key,
                    "auth_uri": "https://accounts.google.com/o/oauth2/v2/auth",
                    "token_uri": TOKEN_URI,
                }
            }
    except (OSError, ValueError, KeyError, TypeError):
        pass
    raise Problem(
        f"Cannot read Google Desktop app credentials at {path}. "
        "Download credentials.json and run zymail auth login --credentials PATH."
    )


def authorize(flow) -> str:
    result = None

    class Callback(BaseHTTPRequestHandler):
        timeout = 3

        def log_message(self, *args):
            pass  # Never log authorization codes or state.

        def do_GET(self):
            nonlocal result
            url = urlsplit(self.path)
            params = parse_qs(url.query)
            if url.path != "/" or params.get("state") != [state]:
                self.send_error(400, "Invalid OAuth callback")
                return
            result = params.get("code", [""])[0] if "error" not in params else ""
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(
                b"Return to the ZyMail terminal to check sign-in. You may close this tab."
            )

    try:
        with HTTPServer(("127.0.0.1", 0), Callback) as server:
            flow.redirect_uri = f"http://127.0.0.1:{server.server_port}/"
            url, state = flow.authorization_url(
                prompt="select_account consent", access_type="offline"
            )
            show("Choose your Google account in the browser and allow Gmail sending.")
            if not webbrowser.open(url):
                raise Problem(
                    "Cannot open the default browser. Configure it and retry login."
                )
            deadline = time.monotonic() + 180
            while result is None:
                server.timeout = deadline - time.monotonic()
                if server.timeout <= 0:
                    raise Problem("Google sign-in timed out. Retry login.")
                server.handle_request()
    except (OSError, webbrowser.Error):
        raise Problem(
            "Cannot start Google sign-in. Check the browser and localhost access."
        ) from None
    if not result:
        raise Problem(
            "Google sign-in cancelled or denied. Run zymail auth login to retry."
        )
    return result


def save(email: str, credentials) -> str:
    if (
        credentials.granted_scopes is not None
        and SEND not in credentials.granted_scopes
    ):
        raise Problem(
            "Gmail send permission required. Run zymail auth login and allow sending."
        )
    if not credentials.token or not credentials.refresh_token or not credentials.expiry:
        raise Problem(LOGIN)
    tokens = Tokens(
        email=email,
        client_id=credentials.client_id,
        client_secret=credentials.client_secret,
        access_token=credentials.token,
        refresh_token=credentials.refresh_token,
        expires_at=credentials.expiry.replace(tzinfo=timezone.utc).timestamp(),
    )
    secret(KEY, tokens.model_dump_json())
    return tokens.access_token


def verified_email(token: str) -> str:
    try:
        response = httpx.get(
            "https://openidconnect.googleapis.com/v1/userinfo",
            headers={"Authorization": f"Bearer {token}"},
            timeout=20,
        )
        if response.status_code == 200:
            info = response.json()
            if (
                isinstance(info, dict)
                and info.get("email_verified") is True
                and isinstance(info.get("email"), str)
            ):
                return address(info["email"])
    except httpx.HTTPError:
        raise Problem(
            "Cannot reach Google to verify your email. Check your connection and retry."
        ) from None
    except (ValueError, Problem):
        pass
    raise Problem(
        "Google did not provide a verified email. Run zymail auth login and allow email access."
    )


def login(path: Path) -> str:
    client = desktop_client(path)
    secret(KEY, required=False)
    try:
        from google_auth_oauthlib.flow import InstalledAppFlow
    except ImportError:
        raise Problem(MISSING_LIBRARIES) from None

    try:
        flow = InstalledAppFlow.from_client_config(
            client, scopes=LOGIN_SCOPES, autogenerate_code_verifier=True
        )
        code = authorize(flow)
        flow.fetch_token(code=code, timeout=30)
        credentials = flow.credentials
        if not credentials.token:
            raise Problem(LOGIN)
        email = verified_email(credentials.token)
        save(email, credentials)
        return email
    except Problem:
        raise
    except Exception:  # noqa: BLE001 - OAuth exceptions can contain tokens
        raise Problem(
            "Google sign-in failed. Check the Desktop app credentials, test users, "
            "network and send permission, then retry login."
        ) from None


def access_token(email: str, *, force: bool = False) -> str:
    tokens = cached()
    if not tokens or tokens.email.casefold() != email.casefold():
        raise Problem(LOGIN)
    if not force and tokens.expires_at > time.time() + 60:
        return tokens.access_token

    try:
        from google.auth.exceptions import RefreshError, TransportError
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
    except ImportError:
        raise Problem(MISSING_LIBRARIES) from None

    credentials = Credentials(
        token=tokens.access_token,
        refresh_token=tokens.refresh_token,
        token_uri=TOKEN_URI,
        client_id=tokens.client_id,
        client_secret=tokens.client_secret,
        scopes=[SEND],
    )
    try:
        credentials.refresh(Request())
    except RefreshError as exc:
        if not exc.retryable:
            raise Problem(LOGIN) from None
        raise Problem("Google token service unavailable. Try again later.") from None
    except TransportError:
        raise Problem(
            "Cannot refresh Gmail authorization. Check your connection."
        ) from None
    return save(email, credentials)


def logout() -> None:
    try:
        tokens = cached()
        if not tokens:
            return
        response = httpx.post(
            "https://oauth2.googleapis.com/revoke",
            data={"token": tokens.refresh_token},
            timeout=20,
        )
        if response.status_code != 200:
            raise Problem(REVOKE_FAILED)
    except (httpx.HTTPError, Problem):
        raise Problem(REVOKE_FAILED) from None
    finally:
        secret(KEY, "")
