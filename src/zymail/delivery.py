from __future__ import annotations

import base64
import mimetypes
import smtplib
import ssl
from email import policy
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from pathlib import Path

import httpx

from . import google_auth
from .ai import Draft
from .config import Problem, Settings, Temporary, cv_file
from .secrets import account, secret


class Uncertain(Problem):
    """Submission began, but acceptance could not be confirmed."""


def message(s: Settings, recipient: str, draft: Draft, cv: Path) -> EmailMessage:
    msg = EmailMessage(policy=policy.SMTP)
    msg["From"] = Address(display_name=s.name, addr_spec=s.sender)
    msg["To"] = recipient
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=s.sender.split("@")[1])
    msg["Subject"] = draft.subject
    msg.set_content(draft.body, charset="utf-8", cte="quoted-printable")
    mime, encoding = mimetypes.guess_type(cv.name)
    kind, sub = (mime if mime and not encoding else "application/octet-stream").split(
        "/", 1
    )
    msg.add_attachment(
        cv_file(cv).read_bytes(), maintype=kind, subtype=sub, filename=cv.name
    )
    return msg


def outlook_login(s: Settings, interactive: bool) -> str:
    import msal

    cache = msal.SerializableTokenCache()
    cache.deserialize(secret(account(s), required=False) or None)
    app = msal.PublicClientApplication(
        s.client_id,
        authority="https://login.microsoftonline.com/" + s.tenant,
        token_cache=cache,
        timeout=30,
    )
    scopes = ["https://graph.microsoft.com/Mail.Send"]
    accounts = app.get_accounts(username=s.sender)
    result = app.acquire_token_silent(scopes, account=accounts[0]) if accounts else None
    if not result and interactive:
        result = app.acquire_token_interactive(scopes, login_hint=s.sender, timeout=180)
    if (
        not result
        or not result.get("access_token")
        or result.get("id_token_claims", {})
        .get("preferred_username", s.sender)
        .casefold()
        != s.sender.casefold()
        or not app.get_accounts(username=s.sender)
    ):
        raise Problem(
            "Outlook sign-in failed or expired. Run setup with the primary account address."
        )
    if cache.has_state_changed:
        secret(account(s), cache.serialize())
    return result["access_token"]


def outlook(s: Settings, msg: EmailMessage) -> None:
    payload = base64.b64encode(msg.as_bytes())
    if len(payload) >= 4_000_000:
        raise Problem(
            "Message exceeds the Graph single-request limit. Use a smaller CV."
        )
    token = outlook_login(s, False)
    try:
        response = httpx.post(
            "https://graph.microsoft.com/v1.0/me/sendMail",
            headers={"Authorization": "Bearer " + token, "Content-Type": "text/plain"},
            content=payload,
            timeout=40,
        )
    except httpx.HTTPError:
        raise Uncertain(
            "Graph acceptance unknown. Check Sent Items before retrying."
        ) from None
    if response.status_code == 429:
        raise Temporary("Graph rate limit reached.")
    if response.status_code == 408 or response.status_code >= 500:
        raise Uncertain("Graph acceptance unknown. Check Sent Items before retrying.")
    if response.status_code != 202:
        raise Problem(
            f"Graph did not accept the message (HTTP {response.status_code})."
        )


def gmail_send(sender: str, token: str, raw: str) -> int:
    try:
        import httplib2
        from google.oauth2.credentials import Credentials
        from google_auth_httplib2 import AuthorizedHttp
        from googleapiclient.discovery import build
        from googleapiclient.errors import HttpError
    except ImportError:
        raise Problem(google_auth.MISSING_LIBRARIES) from None

    # Refresh explicitly so every new token is persisted in the system keychain.
    transport = AuthorizedHttp(
        Credentials(token=token), http=httplib2.Http(timeout=40), max_refresh_attempts=0
    )
    with build(
        "gmail", "v1", http=transport, cache_discovery=False, static_discovery=True
    ) as service:
        request = service.users().messages().send(userId=sender, body={"raw": raw})
        try:
            request.execute(num_retries=0)
        except HttpError as exc:
            return exc.resp.status
        except Exception:  # noqa: BLE001 - the server may already have accepted the message
            raise Uncertain(
                "Gmail acceptance unknown. Check Sent before retrying."
            ) from None
    return 200


def gmail(s: Settings, msg: EmailMessage) -> None:
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")
    unknown = "Gmail acceptance unknown. Check Sent before retrying."
    for retry in (False, True):
        token = google_auth.access_token(s.sender, force=retry)
        status = gmail_send(s.sender, token, raw)
        if status == 200:
            return
        if status == 401:
            if retry:
                raise Problem(google_auth.LOGIN)
            continue  # Only repeat after an explicit authentication rejection.
        if status >= 500 or status == 408:
            raise Uncertain(unknown)
        if status == 403:
            raise Problem(
                "Gmail rejected sending (403). Check the selected account, API enablement and quota. Run zymail auth login to grant sending."
            )
        if status == 429:
            raise Temporary("Gmail rate limit reached. Try again later.")
        raise Problem(
            f"Gmail rejected the message (HTTP {status}). Check recipient and attachment size."
        )


def smtp(s: Settings, msg: EmailMessage) -> None:
    s.check_smtp()
    host, port, user, implicit = s.host, s.port, s.username, s.security == "ssl"
    password = secret(account(s))
    context = ssl.create_default_context()
    conn = (
        smtplib.SMTP_SSL(host, port, timeout=40, context=context)
        if implicit
        else smtplib.SMTP(host, port, timeout=40)
    )
    try:
        if not implicit:
            conn.starttls(context=context)
        conn.login(user, password)
        try:
            refused = conn.send_message(
                msg, from_addr=s.sender, to_addrs=[str(msg["To"])]
            )
        except smtplib.SMTPRecipientsRefused as exc:
            if exc.recipients and all(
                400 <= code < 500 for code, _ in exc.recipients.values()
            ):
                raise Temporary("SMTP temporarily refused the recipient.") from None
            raise Problem("SMTP provider refused the recipient.") from None
        except smtplib.SMTPResponseException as exc:
            if 400 <= exc.smtp_code < 500:
                raise Temporary("SMTP temporarily rejected the message.") from None
            raise Problem("SMTP provider rejected the message.") from None
        except OSError:
            raise Uncertain(
                "SMTP acceptance unknown. Check with the provider before retrying."
            ) from None
        if refused:
            raise Problem("SMTP provider refused the recipient.")
    finally:
        try:
            conn.quit()
        except OSError:
            conn.close()


def deliver(s: Settings, recipient: str, draft: Draft, cv: Path) -> None:
    msg = message(s, recipient, draft, cv)
    try:
        {"gmail": gmail, "outlook": outlook, "custom": smtp}[s.provider](s, msg)
    except Problem:
        raise
    except smtplib.SMTPAuthenticationError:
        raise Problem(
            "SMTP authentication failed. Check your credentials with zymail setup."
        ) from None
    except Exception:  # noqa: BLE001 - provider exceptions can contain credentials
        raise Problem(
            "Mail provider connection failed. Check TLS, account and provider settings."
        ) from None
