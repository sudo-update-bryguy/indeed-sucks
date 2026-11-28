"""Real jobs the AI got wrong, labeled by Bryan on the review page.

Stored in private/real_cases.json (real postings, so they stay private).
`indeed-sucks eval --real` runs the current model on them. This is the honest
accuracy test: the made-up fixtures were used to tune the prompt, these weren't."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from indeed_sucks import ai, rank
from indeed_sucks.ai import CATEGORIES, AIError
from indeed_sucks.config import REAL_CASES_PATH, Settings

PARTS = {
    "degree": "Degree",
    "category": "Category",
    "commission": "Commission",
    "missing_requirement": "Missing requirement",
    "fit": "Fit score",
}


def validate(part: str, correct):
    """Check the right answer Bryan gave has the right shape; return it cleaned."""
    if part == "degree":
        if correct not in ("required", "preferred", "none"):
            raise ValueError("degree must be required, preferred or none")
        return correct
    if part == "category":
        if correct not in CATEGORIES:
            raise ValueError(f"category must be one of {', '.join(CATEGORIES)}")
        return correct
    if part == "commission":
        if correct not in (True, False, "yes", "no"):
            raise ValueError("commission must be yes or no")
        return correct in (True, "yes")
    if part == "missing_requirement":
        if not isinstance(correct, dict) or correct.get("kind") not in ("should_flag", "should_not_flag") or not str(correct.get("text", "")).strip():
            raise ValueError("say whether it should or shouldn't be flagged, and which requirement")
        return {"kind": correct["kind"], "text": str(correct["text"]).strip()}
    if part == "fit":
        score = int(correct)
        if not 1 <= score <= 10:
            raise ValueError("fit must be 1 to 10")
        return score
    raise ValueError(f"unknown part {part!r}")


def load(path: Path = REAL_CASES_PATH) -> list[dict]:
    return json.loads(path.read_text()) if path.exists() else []


def save_case(job, part: str, correct, ai_said, note: str = "", path: Path = REAL_CASES_PATH) -> dict:
    cases = load(path)
    case = {
        "id": max((c["id"] for c in cases), default=0) + 1,
        "saved_at": datetime.now().isoformat(timespec="seconds"),
        "job_id": job["id"],
        "title": job["title"],
        "company": job["company"],
        "url": job["url"],
        "description": job["description"],
        "part": part,
        "ai_said": ai_said,
        "correct": validate(part, correct),
        "note": note.strip(),
    }
    cases.append(case)
    path.write_text(json.dumps(cases, indent=2) + "\n")
    return case


def _flagged(findings) -> list[str]:
    return [f.text.removeprefix("requires ").split(" (")[0] for f in findings if f.text.startswith("requires ")]


def check_case(case: dict, client, settings: Settings, resume: str, facts: dict) -> tuple[bool, str]:
    """Run the current model on one case. Returns (right, what it said)."""
    part, correct = case["part"], case["correct"]
    if part == "fit":
        row = {"title": case["title"], "company": case["company"], "description": case["description"]}
        answer, _ = client.chat_json(rank.FIT_SYSTEM, rank.fit_prompt(row, resume, settings.ai_max_description_chars), rank.FIT_SCHEMA, 200)
        fit, _ = rank.parse_fit(answer)
        return abs(fit - correct) <= 1, f"fit {fit} (right answer {correct}, within 1 counts)"
    description = ai.text_for_model(case["description"], settings.ai_max_description_chars)
    answer, _ = client.screen(ai.build_prompt(case["title"], case["company"], description, resume, facts))
    if part == "degree":
        return answer.get("degree") == correct, f"degree {answer.get('degree')!r}"
    if part == "category":
        return answer.get("category") == correct, f"category {answer.get('category')!r}"
    if part == "commission":
        return answer.get("hidden_commission") == correct, f"hidden_commission {answer.get('hidden_commission')!r}"
    findings, _ = ai.interpret(answer, case["title"], case["description"], settings.hard_drop_degree)
    flagged = _flagged(findings)
    hit = any(correct["text"].lower() in f.lower() or f.lower() in correct["text"].lower() for f in flagged)
    right = hit if correct["kind"] == "should_flag" else not hit
    return right, f"flagged {flagged or 'nothing'}"


@dataclass
class RealReport:
    total: int = 0
    right: int = 0
    by_part: dict[str, list[int]] = field(default_factory=dict)  # part -> [right, total]
    seconds: list[float] = field(default_factory=list)


def run_real(
    settings: Settings, client, resume: str, facts: dict, progress: Callable[[str], None] = print,
    cases: list[dict] | None = None,
) -> RealReport:  # fmt: skip
    report = RealReport()
    for case in load() if cases is None else cases:
        started = time.monotonic()
        try:
            right, said = check_case(case, client, settings, resume, facts)
        except AIError as e:
            right, said = False, f"AI error: {e}"
        report.seconds.append(time.monotonic() - started)
        report.total += 1
        report.right += right
        tally = report.by_part.setdefault(case["part"], [0, 0])
        tally[0] += right
        tally[1] += 1
        progress(f"{'RIGHT' if right else 'WRONG'}  #{case['id']:<3} {PARTS[case['part']]:<20} {case['title'][:40]:40} | now: {said}")
    return report
