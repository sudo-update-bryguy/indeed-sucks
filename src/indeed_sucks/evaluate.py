"""`indeed-sucks eval`: run the real model on made-up postings with known
answers (tests/fixtures/eval_postings.toml) and score it."""

from __future__ import annotations

import time
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from indeed_sucks import ai
from indeed_sucks.config import PROJECT_ROOT, Settings
from indeed_sucks.pay import check_pay
from indeed_sucks.screen import check_job_type
from indeed_sucks.verdict import combine

FIXTURES = PROJECT_ROOT / "tests" / "fixtures" / "eval_postings.toml"


@dataclass
class EvalReport:
    total_checks: int = 0
    passed_checks: int = 0
    total_postings: int = 0
    passed_postings: int = 0
    seconds: list[float] = field(default_factory=list)

    @property
    def avg_seconds(self) -> float:
        return sum(self.seconds) / len(self.seconds) if self.seconds else 0.0


def load_postings(path: Path = FIXTURES) -> list[dict]:
    with path.open("rb") as f:
        return tomllib.load(f)["posting"]


def judge_posting(posting: dict, answer: dict, settings: Settings) -> tuple[str, str, list[tuple[str, bool, str]]]:
    """Final status the tool would give (rules + AI, no commute), and each
    expectation as (name, passed, what we got)."""
    title, desc = posting["title"], posting["description"]
    pay = check_pay(
        title, desc, posting.get("pay_min"), posting.get("pay_max"), posting.get("pay_interval"),
        "listing" if posting.get("pay_min") or posting.get("pay_max") else None,
        commission_keywords=settings.commission_keywords,
        commission_ignore_phrases=settings.commission_ignore_phrases,
        contractor_keywords=settings.contractor_keywords,
        max_hourly_range_percent=settings.max_hourly_range_percent,
    )  # fmt: skip
    ai_findings, _ = ai.interpret(answer, title, desc, settings.hard_drop_degree)
    status, reason = combine([*check_job_type(title, desc, settings), *pay.findings, *ai_findings])

    expect = posting["expect"]
    checks = []
    for name in ("degree", "enrollment_required", "hidden_commission"):
        if name in expect:
            checks.append((name, answer.get(name) == expect[name], repr(answer.get(name))))
    if "category" in expect:
        allowed = expect["category"] if isinstance(expect["category"], list) else [expect["category"]]
        checks.append(("category", answer.get("category") in allowed, repr(answer.get("category"))))
    missing = [str(m.get("requirement", "")) for m in answer.get("missing_requirements") or [] if isinstance(m, dict)]
    for needle in expect.get("missing_contains", []):
        checks.append((f"missing '{needle}'", any(needle.lower() in m.lower() for m in missing), repr(missing)))
    if expect.get("no_requirement_flags"):
        flagged = [f.text for f in ai_findings if f.text.startswith(("requires ", "AI unsure: missing_requirements"))]
        checks.append(("no requirement flags", not flagged, repr(flagged)))
    if "status" in expect:
        checks.append(("final status", status == expect["status"], f"{status} ({reason})"))
    return status, reason, checks


def run_eval(
    settings: Settings, client: ai.OllamaClient, resume: str, facts: dict,
    progress: Callable[[str], None] = print, postings: list[dict] | None = None,
) -> EvalReport:  # fmt: skip
    report = EvalReport()
    for posting in postings if postings is not None else load_postings():
        description = ai.text_for_model(posting["description"], settings.ai_max_description_chars)
        prompt = ai.build_prompt(posting["title"], posting.get("company"), description, resume, facts)
        started = time.monotonic()
        answer, _ = client.screen(prompt)
        report.seconds.append(time.monotonic() - started)
        status, reason, checks = judge_posting(posting, answer, settings)
        ok = all(passed for _, passed, _ in checks)
        report.total_postings += 1
        report.passed_postings += ok
        report.total_checks += len(checks)
        report.passed_checks += sum(passed for _, passed, _ in checks)
        progress(f"{'PASS' if ok else 'FAIL'}  {posting['id']:<28} {report.seconds[-1]:5.1f}s  -> {reason}")
        for name, passed, got in checks:
            if not passed:
                progress(f"        wrong {name}: got {got}")
    return report
