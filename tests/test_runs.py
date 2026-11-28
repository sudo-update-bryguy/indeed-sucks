from datetime import date

import pandas as pd

from indeed_sucks import cli, db
from indeed_sucks.fetch import FetchReport, fetch_jobs
from indeed_sucks.normalize import Job

TODAY = date(2026, 11, 28)


def frame(rows):
    df = pd.DataFrame(rows)
    df.attrs = {"errors": {}, "warnings": {}}
    return df


def row(n):
    return dict(id=f"in-{n}", job_url=f"https://e.com/{n}", title="Cashier", company="Acme",
                location="Ellijay, GA, US", date_posted="2026-11-27", description="$16/hr")  # fmt: skip


def test_ctrl_c_keeps_what_was_fetched(settings):
    settings.sites = ["indeed"]
    calls, saved = [], []

    def scrape(**kw):
        calls.append(kw["search_term"])
        if len(calls) == 2:
            raise KeyboardInterrupt
        return frame([row(len(calls))])

    report = fetch_jobs(settings, ["a", "b", "c"], scrape=scrape, sleep=lambda s: None, today=TODAY,
                        on_search=lambda jobs, done: saved.append((len(jobs), done)))  # fmt: skip
    assert report.canceled
    assert calls == ["a", "b"]  # c never searched
    assert (report.planned, report.completed, len(report.jobs)) == (3, 1, 1)
    assert saved == [(1, 1)]  # saved right after the first search


def test_ctrl_c_during_pause_is_caught(settings):
    settings.sites = ["indeed"]

    def sleep(seconds):
        raise KeyboardInterrupt

    report = fetch_jobs(settings, ["a", "b"], scrape=lambda **kw: frame([row(1)]), sleep=sleep, today=TODAY)
    assert report.canceled and report.completed == 1 and not report.search_running


def run(conn, planned, completed, finished=True, canceled=False):
    run_id = db.start_run(conn, ["t"], ["indeed"], planned)
    db.record_progress(conn, run_id, completed)
    if finished:
        db.finish_run(conn, run_id, {}, [], completed=completed, canceled=canceled)
    conn.commit()
    return run_id


def test_which_runs_count(tmp_path):
    conn = db.connect(tmp_path / "jobs.db")
    assert db.run_counts(conn, run(conn, 36, 36))  # finished
    assert db.run_counts(conn, run(conn, 36, 4))  # finished early (sites blocked) still counts
    assert not db.run_counts(conn, run(conn, 36, 1, canceled=True))  # Ctrl+C after one search
    assert not db.run_counts(conn, run(conn, 36, 18, canceled=True))  # exactly half isn't "most"
    assert db.run_counts(conn, run(conn, 36, 19, canceled=True))  # most of it ran
    assert not db.run_counts(conn, run(conn, 36, 3, finished=False))  # crashed early
    assert db.run_counts(conn, run(conn, 36, 30, finished=False))  # crashed late
    assert db.runs_on(conn, date.today()) == 4


def test_old_run_rows_still_work(tmp_path):
    import sqlite3

    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.executescript("""
        CREATE TABLE fetch_runs (id INTEGER PRIMARY KEY, started_at TEXT NOT NULL, finished_at TEXT,
            terms TEXT NOT NULL, sites TEXT NOT NULL, new_jobs INTEGER, duplicates INTEGER,
            already_seen INTEGER, problems TEXT);
        INSERT INTO fetch_runs (started_at, finished_at, terms, sites) VALUES ('2026-11-28T13:04:53', '2026-11-28T13:05:14', '[]', '[]');
        INSERT INTO fetch_runs (started_at, terms, sites) VALUES ('2026-11-28T13:55:09', '[]', '[]');
    """)
    old.commit()
    old.close()
    conn = db.connect(path)
    assert db.runs_on(conn, TODAY) == 1  # the finished one counts, the abandoned one doesn't


def test_fetch_command_on_ctrl_c(settings, tmp_path, monkeypatch, capsys):
    settings.sites = ["indeed"]
    settings.search_terms = ["a", "b", "c", "d"]
    monkeypatch.setattr(cli, "DB_PATH", tmp_path / "jobs.db")
    monkeypatch.setattr(cli, "load_settings", lambda: settings)
    job = Job(site="indeed", title="Cashier", company="Acme", city="Ellijay", state="GA", is_remote=False,
              pay_min=None, pay_max=None, pay_interval=None, pay_source=None, posted_date="2026-11-27",
              url="https://e.com/1", description="hi", site_job_id="in-1")  # fmt: skip

    def fake_fetch(settings, terms, on_search):
        on_search([job], 1)
        return FetchReport(jobs=[job], planned=4, completed=1, canceled=True, searches=2)

    monkeypatch.setattr(cli, "fetch_jobs", fake_fetch)
    assert cli.main(["fetch"]) == 130
    out = capsys.readouterr().out
    assert "fetch canceled" in out and "doesn't count toward today's limit" in out
    assert "Traceback" not in out

    conn = db.connect(tmp_path / "jobs.db")
    assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 1  # saved
    assert db.unscreened(conn)  # left for `screen`
    assert db.runs_on(conn, date.today()) == 0


def test_search_returning_nothing_is_a_problem_not_a_crash(settings):
    settings.sites = ["indeed"]
    report = fetch_jobs(settings, ["a"], scrape=lambda **kw: None, sleep=lambda s: None, today=TODAY)
    assert report.completed == 1 and report.jobs == []
    assert any("no results table" in p for p in report.problems)
