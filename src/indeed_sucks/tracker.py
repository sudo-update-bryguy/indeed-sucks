"""What Bryan did with each job: applied, skip, not interested.

Decided jobs never show on the review page again, and neither do reposts of
them (same company + similar title + same town, the same test as dedup)."""

from __future__ import annotations

import sqlite3

from indeed_sucks import db
from indeed_sucks.normalize import Job, same_job

ACTIONS = {"applied": "Applied", "skip": "Skip", "not_interested": "Not interested"}


def _as_job(row) -> Job:
    return Job(
        site="", title=row["title"], company=row["company"], city=row["city"], state=row["state"],
        is_remote=bool(row["is_remote"]), pay_min=None, pay_max=None, pay_interval=None,
        pay_source=None, posted_date=None, url=row["url"], description=None,
    )  # fmt: skip


def decide(conn: sqlite3.Connection, job_id: int, action: str) -> int:
    if action not in ACTIONS:
        raise ValueError(f"unknown action {action!r}")
    job = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if job is None:
        raise ValueError(f"no job {job_id}")
    cur = conn.execute(
        """INSERT INTO decisions (job_id, action, decided_at, title, company, city, state, is_remote, url)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (job_id, action, db.now(), job["title"], job["company"], job["city"], job["state"], job["is_remote"], job["url"]),
    )
    conn.commit()
    return cur.lastrowid


def undo(conn: sqlite3.Connection, decision_id: int) -> None:
    conn.execute("DELETE FROM decisions WHERE id = ?", (decision_id,))
    conn.commit()


def decisions(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM decisions ORDER BY decided_at").fetchall()


def decided(conn: sqlite3.Connection, job_row, past: list[sqlite3.Row] | None = None) -> sqlite3.Row | None:
    """The decision that covers this job: one made on it, or on an earlier
    posting of the same job."""
    past = decisions(conn) if past is None else past
    job = _as_job(job_row)
    for d in past:
        if d["job_id"] == job_row["id"] or same_job(_as_job(d), job):
            return d
    return None


def applied(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM decisions WHERE action = 'applied' ORDER BY decided_at").fetchall()
