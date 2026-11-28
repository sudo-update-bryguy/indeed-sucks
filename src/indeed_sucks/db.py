"""SQLite storage: jobs, where each was seen, map lookups, and fetch runs."""

from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime
from pathlib import Path

from indeed_sucks.normalize import Job, location_key, norm_company, norm_title, same_job

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id            INTEGER PRIMARY KEY,
    site          TEXT NOT NULL,      -- first site it was seen on
    title         TEXT NOT NULL,
    company       TEXT,
    city          TEXT,
    state         TEXT,
    is_remote     INTEGER NOT NULL,
    pay_min       REAL,
    pay_max       REAL,
    pay_interval  TEXT,
    pay_source    TEXT,               -- listing / description / estimated
    posted_date   TEXT,
    url           TEXT NOT NULL,
    description   TEXT,
    norm_company  TEXT NOT NULL,
    loc_key       TEXT NOT NULL,
    first_seen    TEXT NOT NULL,      -- local ISO datetime
    screened_at   TEXT,               -- NULL until the filters have run
    status        TEXT,               -- keep / borderline / dropped
    reason        TEXT,
    tags          TEXT,               -- JSON list, e.g. ["no pay listed"]
    drive_minutes REAL,
    pay_display   TEXT,
    rule_findings TEXT,               -- JSON [[status, text], ...] from the rule checks
    ai_status     TEXT,               -- pending / done / skipped / failed
    ai_key        TEXT,               -- ai.cache_key the final status was built with
    ai_summary    TEXT                -- one line for `list`, or why the AI failed
);
CREATE INDEX IF NOT EXISTS jobs_dedup ON jobs (norm_company, loc_key);

CREATE TABLE IF NOT EXISTS job_sources (
    job_id      INTEGER NOT NULL REFERENCES jobs (id),
    site        TEXT NOT NULL,
    site_job_id TEXT,
    url         TEXT NOT NULL,
    first_seen  TEXT NOT NULL,
    UNIQUE (site, url)
);
CREATE INDEX IF NOT EXISTS job_sources_id ON job_sources (site, site_job_id);

-- One row per "city, state" looked up on Nominatim. lat NULL = not found.
CREATE TABLE IF NOT EXISTS places (
    place        TEXT PRIMARY KEY,
    lat          REAL,
    lon          REAL,
    display_name TEXT,
    looked_up_at TEXT NOT NULL
);

-- One row per origin/destination pair from OSRM. minutes NULL = no route.
CREATE TABLE IF NOT EXISTS drive_times (
    origin       TEXT NOT NULL,
    place        TEXT NOT NULL,
    minutes      REAL,
    miles        REAL,
    looked_up_at TEXT NOT NULL,
    PRIMARY KEY (origin, place)
);

-- The model's raw answer per job, so nothing is screened twice. A new model,
-- prompt, resume or facts file gives a new cache_key.
CREATE TABLE IF NOT EXISTS ai_screens (
    job_id     INTEGER NOT NULL REFERENCES jobs (id),
    cache_key  TEXT NOT NULL,
    model      TEXT NOT NULL,
    answer     TEXT NOT NULL,         -- JSON from the model
    seconds    REAL NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (job_id, cache_key)
);

-- Fit score (1-10) for kept jobs, cached like ai_screens.
CREATE TABLE IF NOT EXISTS ai_fits (
    job_id     INTEGER NOT NULL REFERENCES jobs (id),
    cache_key  TEXT NOT NULL,
    fit        INTEGER NOT NULL,
    reason     TEXT NOT NULL,
    seconds    REAL NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (job_id, cache_key)
);

-- What Bryan did with a job on the review page: applied / skip / not_interested.
-- Title, company and town are copied so reposts of the same job can be hidden.
CREATE TABLE IF NOT EXISTS decisions (
    id         INTEGER PRIMARY KEY,
    job_id     INTEGER NOT NULL REFERENCES jobs (id),
    action     TEXT NOT NULL,
    decided_at TEXT NOT NULL,
    title      TEXT NOT NULL,
    company    TEXT,
    city       TEXT,
    state      TEXT,
    is_remote  INTEGER NOT NULL,
    url        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS fetch_runs (
    id          INTEGER PRIMARY KEY,
    started_at  TEXT NOT NULL,
    finished_at TEXT,                 -- NULL if the run crashed or is still going
    terms       TEXT NOT NULL,        -- JSON list
    sites       TEXT NOT NULL,        -- JSON list
    new_jobs    INTEGER,
    duplicates  INTEGER,
    already_seen INTEGER,
    problems    TEXT,                 -- JSON list
    planned_searches   INTEGER,       -- terms x sites
    completed_searches INTEGER NOT NULL DEFAULT 0,  -- updated after every search
    canceled    INTEGER NOT NULL DEFAULT 0          -- 1 = stopped with Ctrl+C
);
"""


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    _migrate(conn)
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    """Bring databases made by older versions up to date."""
    added = {
        "drive_times": {"miles": "REAL"},
        "jobs": {"rule_findings": "TEXT", "ai_status": "TEXT", "ai_key": "TEXT", "ai_summary": "TEXT"},
        "fetch_runs": {
            "planned_searches": "INTEGER",
            "completed_searches": "INTEGER NOT NULL DEFAULT 0",
            "canceled": "INTEGER NOT NULL DEFAULT 0",
        },
    }
    for table, columns in added.items():
        have = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        for name, kind in columns.items():
            if name not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
    # Jobs screened before rule findings were stored get their (cached, cheap)
    # rule checks run again, so the AI step can add to them.
    conn.execute("UPDATE jobs SET screened_at = NULL WHERE screened_at IS NOT NULL AND rule_findings IS NULL")
    conn.commit()


def _row_to_job(row: sqlite3.Row) -> Job:
    return Job(
        site=row["site"], title=row["title"], company=row["company"], city=row["city"],
        state=row["state"], is_remote=bool(row["is_remote"]), pay_min=row["pay_min"],
        pay_max=row["pay_max"], pay_interval=row["pay_interval"],
        pay_source=row["pay_source"], posted_date=row["posted_date"], url=row["url"],
        description=row["description"],
    )  # fmt: skip


def already_seen(conn: sqlite3.Connection, job: Job) -> bool:
    if job.site_job_id:
        hit = conn.execute(
            "SELECT 1 FROM job_sources WHERE site = ? AND site_job_id = ?",
            (job.site, job.site_job_id),
        ).fetchone()
        if hit:
            return True
    return bool(
        conn.execute(
            "SELECT 1 FROM job_sources WHERE site = ? AND url = ?", (job.site, job.url)
        ).fetchone()
    )


def find_duplicate(conn: sqlite3.Connection, job: Job) -> int | None:
    company = norm_company(job.company)
    if not company:
        return None
    rows = conn.execute(
        "SELECT * FROM jobs WHERE norm_company = ? AND loc_key = ?",
        (company, location_key(job)),
    ).fetchall()
    for row in rows:
        if same_job(_row_to_job(row), job):
            return row["id"]
    return None


def add_job(conn: sqlite3.Connection, job: Job) -> str:
    """Store a fetched job. Returns 'seen', 'duplicate' or 'new'."""
    if already_seen(conn, job):
        return "seen"
    seen_at = now()
    dup_id = find_duplicate(conn, job)
    if dup_id is not None:
        _fill_gaps(conn, dup_id, job)
        result = "duplicate"
        job_id = dup_id
    else:
        cur = conn.execute(
            """INSERT INTO jobs (site, title, company, city, state, is_remote, pay_min,
                   pay_max, pay_interval, pay_source, posted_date, url, description,
                   norm_company, loc_key, first_seen)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (job.site, job.title, job.company, job.city, job.state, int(job.is_remote),
             job.pay_min, job.pay_max, job.pay_interval, job.pay_source, job.posted_date,
             job.url, job.description, norm_company(job.company), location_key(job),
             seen_at),
        )  # fmt: skip
        job_id = cur.lastrowid
        result = "new"
    conn.execute(
        "INSERT OR IGNORE INTO job_sources (job_id, site, site_job_id, url, first_seen) VALUES (?, ?, ?, ?, ?)",
        (job_id, job.site, job.site_job_id, job.url, seen_at),
    )
    return result


def _fill_gaps(conn: sqlite3.Connection, job_id: int, job: Job) -> None:
    """A duplicate from another site can fill in pay or a description the first
    copy lacked, but only before the job has been screened."""
    row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if row["screened_at"]:
        return
    no_pay = row["pay_min"] is None and row["pay_max"] is None
    if (no_pay or row["pay_source"] == "estimated") and (
        job.pay_min is not None or job.pay_max is not None
    ) and job.pay_source != "estimated":
        conn.execute(
            "UPDATE jobs SET pay_min = ?, pay_max = ?, pay_interval = ?, pay_source = ? WHERE id = ?",
            (job.pay_min, job.pay_max, job.pay_interval, job.pay_source, job_id),
        )
    if len(job.description or "") > len(row["description"] or ""):
        conn.execute("UPDATE jobs SET description = ? WHERE id = ?", (job.description, job_id))


def unscreened(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM jobs WHERE screened_at IS NULL ORDER BY id").fetchall()


def save_verdict(
    conn: sqlite3.Connection, job_id: int, status: str, reason: str, tags: list[str],
    drive_minutes: float | None, pay_display: str, rule_findings: list | None = None,
) -> None:  # fmt: skip
    """Rule-check results. Jobs the rules didn't drop wait for the AI step."""
    conn.execute(
        """UPDATE jobs SET screened_at = ?, status = ?, reason = ?, tags = ?,
               drive_minutes = ?, pay_display = ?, rule_findings = ?, ai_status = ?,
               ai_key = NULL, ai_summary = NULL WHERE id = ?""",
        (now(), status, reason, json.dumps(tags), drive_minutes, pay_display,
         json.dumps(rule_findings or []), "skipped" if status == "dropped" else "pending", job_id),
    )  # fmt: skip


def ai_todo(conn: sqlite3.Connection, key: str) -> list[sqlite3.Row]:
    """Rule-checked jobs that weren't dropped and don't have a final status
    built from the current AI cache key yet."""
    return conn.execute(
        """SELECT * FROM jobs WHERE screened_at IS NOT NULL AND ai_status != 'skipped'
               AND (ai_status != 'done' OR ai_key IS NOT ?) ORDER BY id""",
        (key,),
    ).fetchall()


def get_ai(conn: sqlite3.Connection, job_id: int, key: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM ai_screens WHERE job_id = ? AND cache_key = ?", (job_id, key)
    ).fetchone()


def put_ai(conn: sqlite3.Connection, job_id: int, key: str, model: str, answer: dict, seconds: float) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO ai_screens (job_id, cache_key, model, answer, seconds, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (job_id, key, model, json.dumps(answer), seconds, now()),
    )


def save_final(
    conn: sqlite3.Connection, job_id: int, status: str, reason: str, ai_status: str,
    ai_key: str | None, ai_summary: str,
) -> None:  # fmt: skip
    conn.execute(
        "UPDATE jobs SET status = ?, reason = ?, ai_status = ?, ai_key = ?, ai_summary = ? WHERE id = ?",
        (status, reason, ai_status, ai_key, ai_summary, job_id),
    )


def sites_for(conn: sqlite3.Connection, job_id: int) -> list[str]:
    rows = conn.execute(
        "SELECT DISTINCT site FROM job_sources WHERE job_id = ? ORDER BY rowid", (job_id,)
    )
    return [r["site"] for r in rows]


def jobs_first_seen_on(conn: sqlite3.Connection, day: date) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM jobs WHERE substr(first_seen, 1, 10) = ? ORDER BY id",
        (day.isoformat(),),
    ).fetchall()


# A run counts toward max_runs_per_day if it finished on its own, or if it got
# through more than half of its planned searches before it was stopped.
_COUNTS = """(
    (finished_at IS NOT NULL AND canceled = 0)
    OR (planned_searches > 0 AND completed_searches * 2 > planned_searches)
)"""


def runs_on(conn: sqlite3.Connection, day: date) -> int:
    """Runs on this day that count toward max_runs_per_day."""
    return conn.execute(
        f"SELECT COUNT(*) FROM fetch_runs WHERE substr(started_at, 1, 10) = ? AND {_COUNTS}",
        (day.isoformat(),),
    ).fetchone()[0]


def run_counts(conn: sqlite3.Connection, run_id: int) -> bool:
    return bool(
        conn.execute(f"SELECT {_COUNTS} FROM fetch_runs WHERE id = ?", (run_id,)).fetchone()[0]
    )


def start_run(conn: sqlite3.Connection, terms: list[str], sites: list[str], planned: int | None = None) -> int:
    planned = len(terms) * len(sites) if planned is None else planned
    cur = conn.execute(
        "INSERT INTO fetch_runs (started_at, terms, sites, planned_searches) VALUES (?, ?, ?, ?)",
        (now(), json.dumps(terms), json.dumps(sites), planned),
    )
    conn.commit()
    return cur.lastrowid


def record_progress(conn: sqlite3.Connection, run_id: int, completed: int) -> None:
    conn.execute("UPDATE fetch_runs SET completed_searches = ? WHERE id = ?", (completed, run_id))


def finish_run(
    conn: sqlite3.Connection, run_id: int, counts: dict[str, int], problems: list[str],
    *, completed: int | None = None, canceled: bool = False,
) -> None:  # fmt: skip
    conn.execute(
        """UPDATE fetch_runs SET finished_at = ?, new_jobs = ?, duplicates = ?,
               already_seen = ?, problems = ?, canceled = ?,
               completed_searches = COALESCE(?, completed_searches) WHERE id = ?""",
        (now(), counts.get("new", 0), counts.get("duplicate", 0), counts.get("seen", 0),
         json.dumps(problems), int(canceled), completed, run_id),
    )  # fmt: skip
    conn.commit()


# --------------------------------------------------------------- map caches


def get_place(conn: sqlite3.Connection, place: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM places WHERE place = ?", (place,)).fetchone()


def put_place(
    conn: sqlite3.Connection, place: str, lat: float | None, lon: float | None, name: str | None
) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO places (place, lat, lon, display_name, looked_up_at) VALUES (?, ?, ?, ?, ?)",
        (place, lat, lon, name, now()),
    )
    conn.commit()


def get_drive(conn: sqlite3.Connection, origin: str, place: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM drive_times WHERE origin = ? AND place = ?", (origin, place)
    ).fetchone()


def put_drive(
    conn: sqlite3.Connection, origin: str, place: str, minutes: float | None, miles: float | None = None
) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO drive_times (origin, place, minutes, miles, looked_up_at) VALUES (?, ?, ?, ?, ?)",
        (origin, place, minutes, miles, now()),
    )
    conn.commit()
