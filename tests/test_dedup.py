from dataclasses import replace

from indeed_sucks import db
from indeed_sucks.normalize import Job, parse_location, same_job


def make_job(**kw) -> Job:
    base = dict(
        site="indeed", title="Retail Sales Associate", company="Acme Hardware, Inc.",
        city="Ellijay", state="GA", is_remote=False, pay_min=None, pay_max=None,
        pay_interval=None, pay_source=None, posted_date="2026-11-27",
        url="https://example.com/indeed/1", description="Help customers.", site_job_id="in-1",
    )  # fmt: skip
    base.update(kw)
    return Job(**base)


def test_same_job_across_sites():
    a = make_job()
    b = make_job(site="linkedin", company="ACME HARDWARE", title="Retail Sales Associate - Part Time",
                 url="https://example.com/li/9", site_job_id="li-9")  # fmt: skip
    assert same_job(a, b)


def test_store_number_ignored():
    assert same_job(make_job(title="Sales Associate"), make_job(title="Sales Associate - Store #1234"))


def test_different_title_city_or_company_not_merged():
    a = make_job(title="Store Manager")
    assert not same_job(a, make_job(title="Assistant Store Manager"))
    assert not same_job(a, make_job(title="Store Manager", city="Blairsville"))
    assert not same_job(a, make_job(title="Store Manager", company="Other Co"))


def test_missing_company_never_merged():
    assert not same_job(make_job(company=None), make_job(company=None))


def test_parse_location():
    assert parse_location("Ellijay, GA, US") == ("Ellijay", "GA")
    assert parse_location("Murphy, North Carolina, USA") == ("Murphy", "NC")
    assert parse_location("GA, US") == (None, "GA")
    assert parse_location("United States") == (None, None)
    assert parse_location(None) == (None, None)


def test_db_dedup_seen_and_gap_filling(tmp_path):
    conn = db.connect(tmp_path / "jobs.db")
    first = make_job()
    assert db.add_job(conn, first) == "new"
    assert db.add_job(conn, first) == "seen"  # same site + id again
    dup = make_job(site="google", company="Acme Hardware", url="https://example.com/g/5",
                   site_job_id="go-5", pay_min=16, pay_max=16, pay_interval="hourly",
                   pay_source="listing", description="Help customers. Longer description.")  # fmt: skip
    assert db.add_job(conn, dup) == "duplicate"
    assert db.add_job(conn, dup) == "seen"
    assert db.add_job(conn, replace(first, title="Store Manager", url="u2", site_job_id="in-2")) == "new"

    rows = conn.execute("SELECT * FROM jobs ORDER BY id").fetchall()
    assert len(rows) == 2
    assert db.sites_for(conn, rows[0]["id"]) == ["indeed", "google"]
    assert rows[0]["pay_min"] == 16  # filled in from the Google copy
    assert "Longer" in rows[0]["description"]


def test_screened_jobs_are_not_changed_by_later_duplicates(tmp_path):
    conn = db.connect(tmp_path / "jobs.db")
    db.add_job(conn, make_job())
    db.save_verdict(conn, 1, "keep", "keep: x", [], 30, "-")
    dup = make_job(site="google", url="g", site_job_id="go-1", pay_min=99, pay_max=99, pay_interval="hourly", pay_source="listing")
    assert db.add_job(conn, dup) == "duplicate"
    assert conn.execute("SELECT pay_min FROM jobs").fetchone()[0] is None
    assert db.unscreened(conn) == []
