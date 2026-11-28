"""Fit score (1-10) for kept jobs against Bryan's resume, from the local model.
Cached per job like the screening answers."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from collections.abc import Callable

from indeed_sucks import ai, db
from indeed_sucks.ai import AIError, OllamaClient
from indeed_sucks.config import Settings

FIT_PROMPT_VERSION = 2

FIT_SCHEMA = {
    "type": "object",
    "properties": {"fit": {"type": "integer"}, "reason": {"type": "string"}},
    "required": ["fit", "reason"],
}

FIT_SYSTEM = """You rate how well one job fits one job seeker. Use ONLY the RESUME and the POSTING.

fit, a whole number from 1 to 10:
- 9-10: the resume shows the seeker has already done most of this job's main duties.
- 7-8: the resume shows closely related work.
- 5-6: some of the seeker's experience carries over.
- 3-4: little related experience.
- 1-2: unrelated work, or the seeker clearly lacks what the job needs.
Judge the kind of work and the experience asked for. Ignore pay and location (already checked).

Most store, warehouse, cleaning and front-desk jobs are entry level and train on the job. For those, count
experience that carries over (register, stocking, inventory, order picking, cleaning up a store, helping
customers), and do NOT lower the score just because the resume lacks the exact job title or the product
knowledge the job teaches. DO lower it for what the seeker clearly lacks: management experience for a
manager role, a required license, trade skills, or years of a specific kind of work.

reason: ONE plain sentence naming the specific resume experience, or the gap, behind the score.
Never claim experience the resume doesn't show. No dashes between clauses."""


def fit_key(model: str, resume: str) -> str:
    blob = json.dumps([model, FIT_PROMPT_VERSION, FIT_SYSTEM, resume])
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def fit_prompt(row, resume: str, limit: int) -> str:
    description = ai.text_for_model(row["description"], limit)
    return f"POSTING\nTitle: {row['title']}\nCompany: {row['company'] or '?'}\n\n{description}\n\nRESUME\n{resume}\n"


def parse_fit(answer: dict) -> tuple[int, str]:
    fit = answer.get("fit")
    if isinstance(fit, float) and fit.is_integer():
        fit = int(fit)
    if not isinstance(fit, int) or isinstance(fit, bool) or not 1 <= fit <= 10:
        raise AIError(f"fit score {fit!r} isn't a whole number from 1 to 10")
    reason = " ".join(str(answer.get("reason") or "").split()).replace("—", ", ").replace(" – ", ", ")
    if not reason:
        raise AIError("no reason given for the fit score")
    first = reason.split(". ")[0].rstrip(".") + "."  # one sentence
    return fit, first


def rank_kept(
    conn: sqlite3.Connection,
    settings: Settings,
    client: OllamaClient,
    resume: str,
    progress: Callable[[int, int, sqlite3.Row, int | None, float | None], None] | None = None,
) -> list[float]:
    """Score every kept job that has no fit score under the current key.
    Returns the seconds each model call took. Failures aren't cached."""
    key = fit_key(settings.ai_model, resume)
    rows = conn.execute(
        """SELECT * FROM jobs WHERE status = 'keep' AND id NOT IN
               (SELECT job_id FROM ai_fits WHERE cache_key = ?) ORDER BY id""",
        (key,),
    ).fetchall()
    times = []
    for i, row in enumerate(rows, 1):
        started = time.monotonic()
        try:
            answer, _ = client.chat_json(FIT_SYSTEM, fit_prompt(row, resume, settings.ai_max_description_chars), FIT_SCHEMA, 200)
            fit, reason = parse_fit(answer)
        except AIError:
            if progress:
                progress(i, len(rows), row, None, None)
            continue
        seconds = time.monotonic() - started
        times.append(seconds)
        conn.execute(
            "INSERT OR REPLACE INTO ai_fits (job_id, cache_key, fit, reason, seconds, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (row["id"], key, fit, reason, seconds, db.now()),
        )
        conn.commit()
        if progress:
            progress(i, len(rows), row, fit, seconds)
    return times


def fits(conn: sqlite3.Connection, settings: Settings, resume: str) -> dict[int, tuple[int, str]]:
    key = fit_key(settings.ai_model, resume)
    return {r["job_id"]: (r["fit"], r["reason"]) for r in conn.execute("SELECT * FROM ai_fits WHERE cache_key = ?", (key,))}
