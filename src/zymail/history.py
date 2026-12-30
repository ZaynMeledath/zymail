from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from .ai import Draft, Usage
from .config import Problem


class Blocked(Problem):
    """Recipient is suppressed or already contacted."""


class History:
    def __init__(self, root: Path):
        self.db = sqlite3.connect(root / "history.sqlite3", timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS emails(
            id INTEGER PRIMARY KEY, recipient TEXT COLLATE NOCASE, website TEXT, cv TEXT,
            created TEXT, status TEXT, company TEXT, subject TEXT, body TEXT, error TEXT,
            model TEXT, inputs INTEGER, outputs INTEGER, cached INTEGER, searches INTEGER, cost REAL);
        CREATE TABLE IF NOT EXISTS unsubscribed(recipient TEXT PRIMARY KEY COLLATE NOCASE);
        CREATE TABLE IF NOT EXISTS campaigns(id INTEGER PRIMARY KEY, sender TEXT, dry_run INTEGER, options TEXT);
        CREATE TABLE IF NOT EXISTS campaign_items(
            campaign INTEGER, email INTEGER PRIMARY KEY);
        CREATE INDEX IF NOT EXISTS by_campaign ON campaign_items(campaign);
        CREATE INDEX IF NOT EXISTS by_recipient ON emails(recipient,status);
        """)

    def unsubscribe(self, recipient: str) -> None:
        with self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO unsubscribed VALUES(?)", (recipient,)
            )

    def check_contact(self, recipient: str) -> None:
        if self.db.execute(
            "SELECT 1 FROM unsubscribed WHERE recipient=?", (recipient,)
        ).fetchone():
            raise Blocked("Recipient unsubscribed.")

    def start(self, recipient: str, site: str, cv: Path, model: str) -> int:
        with self.db:
            return self.db.execute(
                """INSERT INTO emails(recipient,website,cv,created,status,model)
                VALUES(?,?,?,?,'drafting',?)""",
                (
                    recipient,
                    site,
                    cv.name,
                    datetime.now(timezone.utc).isoformat(),
                    model,
                ),
            ).lastrowid

    def save(
        self, key: int, status: str, draft: Draft | None, usage: Usage, error: str = ""
    ) -> None:
        with self.db:
            self.db.execute(
                """UPDATE emails SET status=?,company=?,subject=?,body=?,error=?,
                inputs=?,outputs=?,cached=?,searches=?,cost=? WHERE id=?""",
                (
                    status,
                    draft.company if draft else "",
                    draft.subject if draft else "",
                    draft.body if draft else "",
                    error,
                    usage.inputs,
                    usage.outputs,
                    usage.cached,
                    usage.searches,
                    usage.cost,
                    key,
                ),
            )

    def previous(self, recipient: str) -> int | None:
        row = self.db.execute(
            """SELECT id,status FROM emails WHERE recipient=? AND
            status IN ('sending','accepted','unknown') ORDER BY status='sending' DESC,id DESC LIMIT 1""",
            (recipient,),
        ).fetchone()
        if row and row["status"] == "sending":
            raise Blocked(
                "A submission is pending. Check provider records and history before retrying."
            )
        return row["id"] if row else None

    def reserve(self, key: int, recipient: str, confirmed: int | None) -> None:
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.check_contact(recipient)
            if self.previous(recipient) != confirmed:
                raise Blocked(
                    "Another submission was recorded. Review history before retrying."
                )
            self.db.execute("UPDATE emails SET status='sending' WHERE id=?", (key,))

    def release(self, key: int) -> None:
        with self.db:
            changed = self.db.execute(
                "UPDATE emails SET status='unknown',error='Interrupted submission' WHERE id=? AND status='sending'",
                (key,),
            ).rowcount
            if not changed:
                raise Problem("No pending submission with that ID.")

    def rows(self, limit: int, search: str) -> list[sqlite3.Row]:
        return self.db.execute(
            """SELECT * FROM emails WHERE instr(lower(recipient || ' ' ||
            website || ' ' || coalesce(company,'') || ' ' || coalesce(subject,'')),lower(?))>0
            ORDER BY id DESC LIMIT ?""",
            (search, limit),
        ).fetchall()
