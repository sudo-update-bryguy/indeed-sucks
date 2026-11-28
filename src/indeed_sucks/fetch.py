"""Fetch public job listings with JobSpy, gently, and normalize them.

Gentle means: one search per term per site, a pause between every search, a
small number of results per search, no proxies, and a site that answers 403/429
is skipped for the rest of the run. Nothing here logs in or applies.
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, timedelta

import pandas as pd

from indeed_sucks.config import Settings
from indeed_sucks.normalize import Job, parse_location

log = logging.getLogger(__name__)

SUPPORTED_SITES = {"indeed", "linkedin", "google"}
# JobSpy reaches these by faking a browser's TLS fingerprint (curl_cffi
# impersonation). That's an anti-bot workaround, which CLAUDE.md forbids.
IMPERSONATING_SITES = {"glassdoor", "zip_recruiter"}
BLOCKED_MARKERS = ("status code 403", "status code 429", "too many requests", "blocked")

# JobSpy's salary_source -> ours. "estimated" means the job board guessed the pay.
_PAY_SOURCES = {"direct_data": "listing", "description": "description", "estimated": "estimated"}


class FetchError(Exception):
    pass


def label_indeed_estimates() -> None:
    """When an Indeed employer gives no pay, JobSpy fills in Indeed's own
    estimate and labels it like real pay. Re-label those as 'estimated' so the
    pay rules treat them as "no pay listed" (the same way JobSpy labels
    Glassdoor's estimates)."""
    from jobspy import indeed as indeed_mod
    from jobspy.indeed.model import Job as IndeedJob

    scraper = indeed_mod.Indeed
    if getattr(scraper._process_job, "_labels_estimates", False):
        return
    original = scraper._process_job

    def process_job(self, raw):
        post = original(self, raw)
        comp = IndeedJob.model_validate(raw).compensation
        if not comp.baseSalary and comp.estimated and comp.estimated.baseSalary:
            post = post.model_copy(update={"salary_source": "estimated"})
        return post

    process_job._labels_estimates = True
    scraper._process_job = process_job


def _value(x: object) -> object:
    if x is None:
        return None
    try:
        if pd.isna(x):
            return None
    except (TypeError, ValueError):
        pass
    return x


def normalize_row(row: dict, site: str) -> Job | None:
    v = {k: _value(x) for k, x in row.items()}
    if not v.get("title") or not v.get("job_url"):
        return None
    city, state = parse_location(v.get("location"))
    title = str(v["title"]).strip()
    if site == "google":
        # JobSpy marks a Google job remote if "remote" appears anywhere in the
        # description ("remote monitoring", "remote locations"...). Too loose.
        text = f"{title} {v.get('location') or ''}".lower()
        is_remote = "remote" in text or "work from home" in text
    else:
        is_remote = bool(v.get("is_remote"))
    posted = v.get("date_posted")
    return Job(
        site=site,
        title=title,
        company=(str(v["company"]).strip() or None) if v.get("company") else None,
        city=city,
        state=state,
        is_remote=is_remote,
        pay_min=float(v["min_amount"]) if v.get("min_amount") is not None else None,
        pay_max=float(v["max_amount"]) if v.get("max_amount") is not None else None,
        pay_interval=v.get("interval"),
        pay_source=_PAY_SOURCES.get(v.get("salary_source") or "", v.get("salary_source")),
        posted_date=posted.isoformat() if hasattr(posted, "isoformat") else posted,
        url=str(v["job_url"]),
        description=v.get("description"),
        site_job_id=v.get("id"),
    )


@dataclass
class FetchReport:
    jobs: list[Job] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    too_old: int = 0
    searches: int = 0


def check_sites(sites: list[str]) -> None:
    bad = [s for s in sites if s in IMPERSONATING_SITES]
    if bad:
        raise FetchError(
            f"{', '.join(bad)}: JobSpy fakes a browser fingerprint to reach these, "
            "which CLAUDE.md rules out. Remove them from sites in private/settings.toml."
        )
    unknown = [s for s in sites if s not in SUPPORTED_SITES]
    if unknown:
        raise FetchError(f"Unsupported site(s): {', '.join(unknown)}")


def fetch_jobs(
    settings: Settings,
    terms: list[str],
    *,
    scrape: Callable[..., pd.DataFrame] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    today: date | None = None,
) -> FetchReport:
    check_sites(settings.sites)
    if scrape is None:
        from jobspy import scrape_jobs as scrape

        label_indeed_estimates()
        logging.getLogger("jobspy").setLevel(logging.CRITICAL)  # we report errors ourselves

    today = today or date.today()
    oldest = today - timedelta(days=math.ceil(settings.hours_old / 24))
    report = FetchReport()
    skipped: set[str] = set()

    for term in terms:
        for site in settings.sites:
            if site in skipped:
                continue
            if report.searches:
                sleep(settings.pause_seconds)
            report.searches += 1
            log.info("searching %s for '%s'", site, term)
            try:
                df = scrape(
                    site_name=[site],
                    search_term=term,
                    location=settings.home,
                    distance=settings.search_radius_miles,
                    hours_old=settings.hours_old,
                    results_wanted=settings.results_per_site,
                    country_indeed="usa",
                    fetch_description=True,
                    description_format="markdown",
                    verbose=None,
                )
            except Exception as e:  # one bad site shouldn't end the run
                _problem(report, skipped, site, term, f"{type(e).__name__}: {e}")
                continue
            for message in (df.attrs.get("errors") or {}).values():
                _problem(report, skipped, site, term, str(message))
            for row in df.to_dict("records"):
                job = normalize_row(row, site)
                if job is None:
                    continue
                if job.posted_date and job.posted_date < oldest.isoformat():
                    report.too_old += 1
                    continue
                report.jobs.append(job)
    return report


def _problem(report: FetchReport, skipped: set[str], site: str, term: str, message: str) -> None:
    text = f"{site} ('{term}'): {message}"
    if any(marker in message.lower() for marker in BLOCKED_MARKERS):
        skipped.add(site)
        text += " -> skipping this site for the rest of the run"
    log.warning(text)
    report.problems.append(text)
