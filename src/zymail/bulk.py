"""Persistent queues for job application campaigns."""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path

from pydantic import BaseModel, Field

from .config import Problem, address, website
from .history import Blocked, History
from .ui import console

HIRING = {
    "hr",
    "careers",
    "career",
    "jobs",
    "hiring",
    "recruiting",
    "recruitment",
    "talent",
    "talentacquisition",
    "humanresources",
    "applications",
    "joinus",
}
PERSONAL = {
    "gmail.com",
    "googlemail.com",
    "yahoo.com",
    "ymail.com",
    "outlook.com",
    "hotmail.com",
    "live.com",
    "msn.com",
    "icloud.com",
    "me.com",
    "mac.com",
    "aol.com",
    "protonmail.com",
    "proton.me",
    "pm.me",
    "gmx.com",
    "mail.com",
    "fastmail.com",
    "zoho.com",
    "yandex.com",
    "hey.com",
    "mail.ru",
}


class Plan(BaseModel):
    template: Path
    role: str = ""
    prompt: str = ""
    retries: int = Field(default=2, ge=0, le=6)


@contextmanager
def campaign_lock(folder: Path) -> Iterator[None]:
    # Keep history writable (including opt-outs) while holding a crash-safe OS lock.
    with closing(sqlite3.connect(folder / "bulk.lock", timeout=0)) as lock:
        try:
            lock.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError:
            raise Problem(
                "Cannot lock bulk queue. Check for another active campaign."
            ) from None
        yield


def eligible(repo: History, recipient: str) -> None:
    repo.check_contact(recipient)
    if repo.previous(recipient) is not None:
        raise Blocked("Previously contacted or unconfirmed.")


def contacts(path: Path, sender: str) -> Iterator[tuple[str, str, str]]:
    if path.suffix.lower() != ".txt" or not path.is_file():
        raise Problem("Provide a UTF-8 .txt file with one email address per line.")
    seen = set()
    with path.open(encoding="utf-8-sig") as source:
        for number, line in enumerate(source, 1):
            raw = line.strip()
            if not raw or raw.startswith("#"):
                continue
            try:
                recipient = address(raw)
                local, domain = recipient.lower().split("@")
                site = website("https://" + domain)
            except Problem:
                yield f"Line {number}", "", "Invalid email address."
                continue
            reason = ""
            if recipient.lower() in seen:
                reason = "Duplicate in file."
            elif recipient.lower() == sender.lower():
                reason = "Sender address."
            elif (
                local not in HIRING
                or any(domain == d or domain.endswith("." + d) for d in PERSONAL)
                or domain.split(".")[0]
                in {"gmail", "hotmail", "yahoo", "outlook", "live", "gmx"}
            ):
                reason = "Expected a company hiring inbox."
            seen.add(recipient.lower())
            yield recipient, site, reason


def enqueue(
    repo: History,
    path: Path,
    sender: str,
    dry_run: bool,
    cv: Path,
    model: str,
    plan: Plan,
) -> int:
    entries = list(contacts(path, sender))
    if not entries:
        raise Problem("No addresses in file.")
    with repo.db as db:
        campaign = db.execute(
            "INSERT INTO campaigns(sender,dry_run,options) VALUES(?,?,?)",
            (sender, dry_run, plan.model_dump_json()),
        ).lastrowid
        created = datetime.now(timezone.utc).isoformat()
        for recipient, site, reason in entries:
            if not reason:
                try:
                    eligible(repo, recipient)
                except Blocked as exc:
                    reason = str(exc)
            key = db.execute(
                """INSERT INTO emails(recipient,website,cv,created,status,model,error)
                VALUES(?,?,?,?,?,?,?)""",
                (
                    recipient,
                    site,
                    cv.name,
                    created,
                    "skipped" if reason else "queued",
                    model,
                    reason,
                ),
            ).lastrowid
            db.execute("INSERT INTO campaign_items VALUES(?,?)", (campaign, key))
    return campaign


def items(repo: History, campaign: int) -> list[sqlite3.Row]:
    rows = repo.db.execute(
        """SELECT id,recipient,website,status,error FROM emails
        JOIN campaign_items ON email=id WHERE campaign=? ORDER BY id""",
        (campaign,),
    ).fetchall()
    if not rows:
        raise Problem("Campaign not found.")
    return rows


def saved_plan(repo: History, campaign: int, sender: str, dry_run: bool) -> Plan:
    row = repo.db.execute("SELECT * FROM campaigns WHERE id=?", (campaign,)).fetchone()
    if not row:
        raise Problem("Campaign not found.")
    if row["sender"] != sender or row["dry_run"] != dry_run:
        raise Problem("Resume with the original sender and dry-run setting.")
    return Plan.model_validate_json(row["options"])


def backoff(attempt: int, reason: Problem) -> None:
    wait = 2 ** (attempt + 1)
    with console.status(f"{reason} Retrying in {wait}s…"):
        time.sleep(wait)
