from datetime import date

import pytest

from indeed_sucks import cli, db


@pytest.fixture
def steps(settings, tmp_path, monkeypatch):
    """Replace fetch/screen/review with recorders; returns (calls, results)."""
    monkeypatch.setattr(cli, "DB_PATH", tmp_path / "jobs.db")
    monkeypatch.setattr(cli, "load_settings", lambda: settings)
    calls, results = [], {"fetch": 0, "screen": 0, "review": 0}

    def recorder(name):
        def run(args):
            calls.append((name, vars(args)))
            return results[name]
        return run

    for name in results:
        monkeypatch.setattr(cli, f"cmd_{name}", recorder(name))
    return calls, results


def names(calls):
    return [name for name, _ in calls]


def test_runs_all_three_in_order(steps):
    calls, _ = steps
    assert cli.main(["daily", "--no-browser", "--port", "9001"]) == 0
    assert names(calls) == ["fetch", "screen", "review"]
    assert calls[0][1] == {"term": None}  # every search term from settings
    assert calls[1][1] == {"again": False, "no_ai": False}
    assert calls[2][1] == {"port": 9001, "no_browser": True}


def test_skips_fetch_when_todays_limit_is_used(steps, settings, tmp_path, capsys):
    calls, _ = steps
    conn = db.connect(tmp_path / "jobs.db")
    for _ in range(settings.max_runs_per_day):
        run_id = db.start_run(conn, ["t"], ["indeed"], 1)
        db.finish_run(conn, run_id, {}, [], completed=1)
    assert db.runs_on(conn, date.today()) == settings.max_runs_per_day
    assert cli.main(["daily", "--no-browser"]) == 0
    assert names(calls) == ["screen", "review"]
    assert "Skipping fetch: today's limit is used" in capsys.readouterr().out


def test_canceled_fetch_stops_everything(steps, capsys):
    calls, results = steps
    results["fetch"] = 130
    assert cli.main(["daily", "--no-browser"]) == 130
    assert names(calls) == ["fetch"]
    assert "fetch was canceled" in capsys.readouterr().out


def test_failed_fetch_stops(steps):
    calls, results = steps
    results["fetch"] = 1
    assert cli.main(["daily", "--no-browser"]) == 1
    assert names(calls) == ["fetch"]


def test_review_opens_even_if_ai_screening_fails(steps, capsys):
    calls, results = steps
    results["screen"] = 1  # e.g. Ollama not running
    assert cli.main(["daily", "--no-browser"]) == 0
    assert names(calls) == ["fetch", "screen", "review"]
    assert "opening the review page anyway" in capsys.readouterr().out
