from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from email_validator import EmailNotValidError, validate_email
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class Problem(Exception):
    """A message safe to show in the terminal and save in history."""


class Temporary(Problem):
    """A transient failure known to be safe to retry."""


def address(value: str) -> str:
    try:
        return validate_email(
            value, check_deliverability=False, allow_smtputf8=False
        ).ascii_email
    except EmailNotValidError:
        raise Problem(
            "Invalid email address. Use a single address like hr@company.com."
        ) from None


def website(value: str) -> str:
    try:
        parts = urlsplit(value)
        if (
            parts.scheme in ("https", "http")
            and parts.hostname
            and not parts.username
            and "@" not in parts.netloc
            and parts.port is None
            and not parts.query
            and not parts.fragment
            and not any(c.isspace() or not c.isprintable() or c == "\\" for c in value)
        ):
            host = address("info@" + parts.hostname).split("@")[1]
            return f"{parts.scheme}://{host}{parts.path}"
    except (ValueError, Problem):
        pass
    raise Problem(
        "Use a public HTTP(S) website without credentials, port, query or fragment."
    )


def cv_file(path: Path) -> Path:
    path = path.expanduser().absolute()
    if not path.is_file() or not os.access(path, os.R_OK) or path.stat().st_size == 0:
        raise Problem(f"Missing, empty or unreadable CV at {path}")
    if any(ord(c) < 32 for c in path.name):
        raise Problem("Invalid CV filename.")
    return path


class Rates(BaseModel):
    """USD per million tokens and per web call."""

    model_config = ConfigDict(allow_inf_nan=False)
    input: float = Field(ge=0)
    cached: float = Field(ge=0)
    output: float = Field(ge=0)
    web: float = Field(ge=0)


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    rates: dict[str, dict[str, Rates]] = Field(default_factory=dict)
    ai_provider: str = "openai"
    model: str = Field(default="", max_length=512)
    saved_models: dict[str, str] = Field(default_factory=dict)
    name: str = Field(min_length=1, max_length=150)
    sender: str
    provider: Literal["gmail", "outlook", "custom"]
    cv: Path
    instructions: str = Field(default="", max_length=8000)
    signature: str = Field(default="", max_length=4000)
    host: str = ""
    port: int = Field(default=587, ge=1, le=65535)
    security: Literal["starttls", "ssl"] = "starttls"
    username: str = ""
    google_client_file: Path | None = None
    client_id: str = ""
    tenant: str = Field(default="common", pattern=r"^[a-zA-Z0-9.-]+$")

    @field_validator("sender")
    @classmethod
    def valid_sender(cls, v: str) -> str:
        return address(v)

    def check_smtp(self) -> None:
        # Keep old profiles readable so setup/reset can remove legacy credentials.
        if self.provider != "custom" or self.host.lower().rstrip(".") in {
            "smtp.gmail.com",
            "smtp.googlemail.com",
            "smtp-relay.gmail.com",
        }:
            raise Problem("Choose Gmail in zymail setup for Google authorization.")

    @model_validator(mode="after")
    def valid_profile(self) -> Settings:
        if not self.cv.is_absolute() or not self.name.isprintable():
            raise Problem("Use an absolute CV path and a printable sender name.")
        if self.provider == "custom" and (
            not self.host
            or not self.username
            or not self.host.replace(".", "").replace("-", "").isalnum()
        ):
            raise Problem("Custom SMTP requires a hostname and username.")
        if self.provider == "outlook" and not self.client_id:
            raise Problem("Outlook requires an Entra application client ID.")
        return self


def directory() -> Path:
    if sys.platform == "win32":
        from platformdirs import user_config_path

        path = user_config_path("zymail", appauthor=False)
    else:
        path = Path.home() / ".config" / "zymail"
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if sys.platform != "win32":
        path.chmod(0o700)
    return path


def load(root: Path) -> Settings:
    path = root / "config.json"
    if not path.exists():
        raise Problem("No profile found. Run zymail setup first.")
    return Settings.model_validate_json(path.read_text(encoding="utf-8"))


def write(path: Path, content: str) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(content.encode("utf-8"))
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            f.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
