from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from .ai import Draft, Usage
from .config import Problem


class History:
    def __init__(self, root: Path):
        self.db = sqlite3.connect(root / "history.sqlite3", timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS emails(
            id INTEGER PRIMARY KEY, recipient TEXT COLLATE NOCASE, website TEXT, cv TEXT,
            created TEXT, status TEXT, company TEXT, subject TEXT, body TEXT, error TEXT,
            model TEXT, inputs INTEGER, outputs INTEGER, cached INTEGER, searches INTEGER, cost REAL);
        CREATE INDEX IF NOT EXISTS by_recipient ON emails(recipient,status);
        """)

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
            raise Problem(
                "A submission is pending. Check provider records and history before retrying."
            )
        return row["id"] if row else None

    def reserve(self, key: int, recipient: str, confirmed: int | None) -> None:
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self.previous(recipient) != confirmed:
                raise Problem(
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
