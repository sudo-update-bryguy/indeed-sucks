"""Run every rule on a job and give it a status and a plain-English reason."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass

from indeed_sucks import db
from indeed_sucks.commute import Commute, check_commute
from indeed_sucks.config import Settings
from indeed_sucks.pay import phrase_pattern, check_pay, clean_text
from indeed_sucks.verdict import BORDERLINE, DROPPED, Finding, combine


@dataclass
class Verdict:
    status: str
    reason: str
    tags: list[str]
    drive_minutes: float | None
    pay_display: str


def check_job_type(title: str, description: str | None, settings: Settings) -> list[Finding]:
    """Door-to-door, B2B/outside sales and insurance are dropped regardless of pay
    when the title says so. A description-only mention goes to borderline."""
    findings = []
    title_hits = [k for k in settings.always_drop_title_keywords if phrase_pattern(k).search(title)]
    if title_hits:
        names = ", ".join(f"'{k}'" for k in title_hits)
        findings.append(Finding(DROPPED, f"always-dropped job type ({names} in title)"))
    text = clean_text(description)
    desc_hits = [
        k
        for k in settings.borderline_description_keywords
        if k not in title_hits and phrase_pattern(k).search(text)
    ]
    if desc_hits:
        names = ", ".join(f"'{k}'" for k in desc_hits)
        findings.append(Finding(BORDERLINE, f"description mentions {names}; check the job type"))
    return findings


def screen_job(row: sqlite3.Row | dict, settings: Settings, commute: Commute | None) -> Verdict:
    commute_finding, minutes = check_commute(
        row["city"],
        row["state"],
        bool(row["is_remote"]),
        commute=commute,
        max_drive_minutes=settings.max_drive_minutes,
        include_remote=settings.include_remote,
        check_margin=settings.drive_check_margin_minutes,
    )
    pay = check_pay(
        row["title"],
        row["description"],
        row["pay_min"],
        row["pay_max"],
        row["pay_interval"],
        row["pay_source"],
        commission_keywords=settings.commission_keywords,
        commission_ignore_phrases=settings.commission_ignore_phrases,
        contractor_keywords=settings.contractor_keywords,
        max_hourly_range_percent=settings.max_hourly_range_percent,
    )
    findings = [commute_finding, *check_job_type(row["title"], row["description"], settings), *pay.findings]
    if not (row["description"] or "").strip():
        findings.append(Finding(BORDERLINE, "no description to check (the listing page didn't load)"))
    status, reason = combine(findings)
    return Verdict(status, reason, pay.tags, minutes, pay.display)


def screen_unscreened(conn: sqlite3.Connection, settings: Settings, commute: Commute | None) -> int:
    rows = db.unscreened(conn)
    for row in rows:
        v = screen_job(row, settings, commute)
        db.save_verdict(conn, row["id"], v.status, v.reason, v.tags, v.drive_minutes, v.pay_display)
        conn.commit()
    return len(rows)


def tags_of(row: sqlite3.Row) -> list[str]:
    return json.loads(row["tags"]) if row["tags"] else []
