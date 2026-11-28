import pandas as pd
import pytest

from indeed_sucks.fetch import FetchError, fetch_jobs, label_indeed_estimates, normalize_row


def frame(rows, errors=None):
    df = pd.DataFrame(rows)
    df.attrs = {"errors": errors or {}, "warnings": {}}
    return df


def row(**kw):
    base = dict(
        id="in-1", site="indeed", job_url="https://example.com/1", title="Cashier",
        company="Acme", location="Ellijay, GA, US", date_posted="2026-11-27",
        salary_source="direct_data", interval="hourly", min_amount=16.0, max_amount=18.0,
        is_remote=False, description="Pay: $16 - $18/hr",
    )  # fmt: skip
    base.update(kw)
    return base


def test_normalize_row_shape():
    job = normalize_row(row(), "indeed")
    assert (job.city, job.state, job.pay_min, job.pay_max, job.pay_interval, job.pay_source) == (
        "Ellijay", "GA", 16.0, 18.0, "hourly", "listing",
    )
    assert normalize_row(row(salary_source="estimated"), "glassdoor").pay_source == "estimated"


def test_google_remote_flag_not_taken_from_description():
    job = normalize_row(row(is_remote=True, description="We monitor remote sites"), "google")
    assert job.is_remote is False
    assert normalize_row(row(title="Help Desk (Remote)"), "google").is_remote is True


def test_errors_logged_and_rate_limited_site_backed_off_then_skipped(settings):
    settings.sites = ["indeed", "linkedin"]
    calls, sleeps = [], []

    def scrape(**kw):
        site = kw["site_name"][0]
        calls.append((site, kw["search_term"]))
        if site == "linkedin":
            return frame([], {"linkedin": "response status code 429 (blocked: use a proxy)"})
        if kw["search_term"] == "boom":
            raise RuntimeError("site changed its layout")
        return frame([row(id=f"in-{kw['search_term']}", job_url=f"https://e.com/{kw['search_term']}")])

    report = fetch_jobs(settings, ["a", "boom", "b"], scrape=scrape, sleep=sleeps.append, today=pd.Timestamp("2026-11-28").date())
    # LinkedIn: 429, wait, one more try, 429 again -> not asked again this run.
    assert calls == [("indeed", "a"), ("linkedin", "a"), ("linkedin", "a"), ("indeed", "boom"), ("indeed", "b")]
    p, b = settings.pause_seconds, settings.backoff_seconds
    assert sleeps == [p, b, p, p, p]  # a pause before every search, plus the one back-off
    assert len(report.jobs) == 2
    assert any("waiting" in x for x in report.problems)
    assert any("429" in x and "skipping" in x for x in report.problems)
    assert any("site changed its layout" in x for x in report.problems)


def test_429_then_success_on_retry(settings):
    settings.sites = ["linkedin"]
    answers = [frame([], {"linkedin": "response status code 429"}), frame([row(id="li-1", site="linkedin")])]
    report = fetch_jobs(settings, ["a"], scrape=lambda **kw: answers.pop(0), sleep=lambda s: None,
                        today=pd.Timestamp("2026-11-28").date())  # fmt: skip
    assert len(report.jobs) == 1
    assert report.searches == 2


def test_only_one_back_off_per_site_per_run(settings):
    settings.sites = ["linkedin"]
    answers = [
        frame([], {"linkedin": "response status code 429"}),
        frame([row(id="li-1")]),
        frame([], {"linkedin": "response status code 429"}),
    ]
    sleeps = []
    report = fetch_jobs(settings, ["a", "b", "c"], scrape=lambda **kw: answers.pop(0), sleep=sleeps.append,
                        today=pd.Timestamp("2026-11-28").date())  # fmt: skip
    assert report.searches == 3  # term c never searched
    assert sleeps.count(settings.backoff_seconds) == 1


def test_job_page_blocks_skip_the_site(settings):
    settings.sites = ["linkedin"]
    df = frame([row(id="li-1", description=None)])
    df.attrs["warnings"] = {"linkedin": ["job 123: response status code 429 (blocked: use a proxy)", "job 456: redirected to /authwall"]}
    calls = []

    def scrape(**kw):
        calls.append(kw["search_term"])
        return df

    report = fetch_jobs(settings, ["a", "b"], scrape=scrape, sleep=lambda s: None, today=pd.Timestamp("2026-11-28").date())
    assert calls == ["a"]
    assert any("2 job page(s) didn't load" in x and "skipping" in x for x in report.problems)


def test_linkedin_job_pages_are_paced(monkeypatch):
    from jobspy.linkedin import LinkedIn

    from indeed_sucks.fetch import pace_linkedin_details

    loaded = []
    monkeypatch.setattr(LinkedIn, "_fetch_details", lambda self, job_id: loaded.append(job_id) or {})
    sleeps = []
    pace_linkedin_details(3, sleep=sleeps.append)
    pace_linkedin_details(3, sleep=sleeps.append)  # applying twice doesn't double the pause
    LinkedIn()._fetch_details("1")
    LinkedIn()._fetch_details("2")
    assert loaded == ["1", "2"]
    assert sleeps == [3, 3]


def test_search_is_gentle_and_centered_on_home(settings):
    seen = {}

    def scrape(**kw):
        seen.update(kw)
        return frame([])

    settings.sites = ["indeed"]
    fetch_jobs(settings, ["help desk"], scrape=scrape, sleep=lambda s: None)
    assert seen["location"] == "Blue Ridge, GA"
    assert seen["distance"] == 60
    assert seen["hours_old"] == 72
    assert seen["results_wanted"] <= 25
    assert seen["fetch_description"] is True
    assert "proxies" not in seen


def test_old_listings_skipped(settings):
    settings.sites = ["indeed"]
    report = fetch_jobs(
        settings, ["x"], scrape=lambda **kw: frame([row(date_posted="2026-11-01")]),
        sleep=lambda s: None, today=pd.Timestamp("2026-11-28").date(),
    )  # fmt: skip
    assert report.jobs == [] and report.too_old == 1


@pytest.mark.parametrize("site", ["glassdoor", "zip_recruiter"])
def test_fingerprint_faking_sites_refused(settings, site):
    settings.sites = ["indeed", site]
    with pytest.raises(FetchError, match="CLAUDE.md"):
        fetch_jobs(settings, ["x"], scrape=lambda **kw: frame([]), sleep=lambda s: None)


def indeed_raw(compensation):
    return {
        "key": "abc", "title": "Cashier", "sourceEmployerName": "Acme",
        "dateOnIndeed": 1764300000000, "description": {"html": "<p>Hi</p>"},
        "employer": None, "location": {"countryCode": "US", "admin1Code": "GA", "city": "Ellijay"},
        "recruit": {"viewJobUrl": None}, "attributes": [], "compensation": compensation,
    }  # fmt: skip


def test_indeed_estimates_are_labeled():
    from jobspy.indeed import Indeed
    from jobspy.model import ScraperInput

    label_indeed_estimates()
    scraper = Indeed()
    scraper.scraper_input = ScraperInput(site_name=["indeed"])
    scraper.base_url = "https://www.indeed.com"
    salary = {"unitOfWork": "HOUR", "range": {"min": 14, "max": 20}}

    estimated = scraper._process_job(indeed_raw({"baseSalary": None, "currencyCode": None,
                                                 "estimated": {"currencyCode": "USD", "baseSalary": salary}}))
    employer = scraper._process_job(indeed_raw({"baseSalary": salary, "currencyCode": "USD", "estimated": None}))
    assert estimated.model_dump()["salary_source"] == "estimated"
    assert employer.model_dump()["salary_source"] == "direct_data"
