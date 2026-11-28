import tomllib
from pathlib import Path

from indeed_sucks.cli import main

ROOT = Path(__file__).resolve().parent.parent


def test_cli_shows_help(capsys):
    assert main([]) == 0
    out = capsys.readouterr().out
    assert "fetch" in out and "list" in out


def test_settings_example_parses():
    settings = tomllib.loads((ROOT / "config" / "settings.example.toml").read_text())
    assert settings["max_drive_minutes"] == 65
    assert settings["drive_time_correction"] == 0.896
    assert settings["drive_time_overrides"] == {}, "real overrides belong in private/settings.toml"
    assert settings["include_remote"] is True
    assert settings["hard_drop_degree"] is True
    assert set(settings["excluded_categories"]) == {"sales", "insurance"}
    assert "retail associate" in settings["search_terms"]


def test_facts_example_is_blank():
    facts = tomllib.loads((ROOT / "config" / "facts.example.toml").read_text())
    assert facts, "facts example should list the screener questions"
    assert all(value == "" for value in facts.values()), "committed facts must stay blank"
