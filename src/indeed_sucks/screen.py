"""Run every rule on a job and give it a status and a plain-English reason."""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from indeed_sucks import ai, db
from indeed_sucks.ai import OllamaClient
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
    findings: list[Finding] = field(default_factory=list)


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
    return Verdict(status, reason, pay.tags, minutes, pay.display, findings)


def screen_unscreened(conn: sqlite3.Connection, settings: Settings, commute: Commute | None) -> int:
    """The rule checks (commute, pay, job type) for jobs not checked yet."""
    rows = db.unscreened(conn)
    for row in rows:
        v = screen_job(row, settings, commute)
        db.save_verdict(
            conn, row["id"], v.status, v.reason, v.tags, v.drive_minutes, v.pay_display,
            [[f.status, f.text] for f in v.findings],
        )  # fmt: skip
        conn.commit()
    return len(rows)


@dataclass
class AIRun:
    asked: int = 0  # jobs the model was asked about
    from_cache: int = 0  # jobs whose answer was already cached
    failed: int = 0
    seconds: list[float] = field(default_factory=list)


def ai_screen(
    conn: sqlite3.Connection,
    settings: Settings,
    client: OllamaClient,
    resume: str,
    facts: dict,
    progress: Callable[[int, int, sqlite3.Row, str, float | None, bool], None] | None = None,
) -> AIRun:
    """Ask the model about every job that passed the rules and has no answer
    under the current cache key; re-judge cached answers. Saves after each job."""
    key = ai.cache_key(settings.ai_model, resume, facts)
    rows = db.ai_todo(conn, key)
    run = AIRun()
    for i, row in enumerate(rows, 1):
        rule_findings = [Finding(st, tx) for st, tx in json.loads(row["rule_findings"] or "[]")]
        cached = db.get_ai(conn, row["id"], key)
        seconds = None
        if cached is not None:
            answer = json.loads(cached["answer"])
            run.from_cache += 1
        else:
            description = ai.text_for_model(row["description"], settings.ai_max_description_chars)
            prompt = ai.build_prompt(row["title"], row["company"], description, resume, facts)
            started = time.monotonic()
            try:
                answer, _ = client.screen(prompt)
            except ai.AIError as e:
                run.failed += 1
                findings = [*rule_findings, Finding(BORDERLINE, "AI screening failed; check it yourself")]
                status, reason = combine(findings)
                db.save_final(conn, row["id"], status, reason, "failed", None, str(e))
                conn.commit()
                if progress:
                    progress(i, len(rows), row, status, None, False)
                continue
            seconds = time.monotonic() - started
            run.asked += 1
            run.seconds.append(seconds)
            db.put_ai(conn, row["id"], key, settings.ai_model, answer, seconds)
        ai_findings, summary = ai.interpret(answer, row["title"], row["description"], resume, settings.hard_drop_degree)
        status, reason = combine([*rule_findings, *ai_findings])
        db.save_final(conn, row["id"], status, reason, "done", key, summary)
        conn.commit()
        if progress:
            progress(i, len(rows), row, status, seconds, cached is not None)
    return run


def tags_of(row: sqlite3.Row) -> list[str]:
    return json.loads(row["tags"]) if row["tags"] else []
