"""Load settings from private/settings.toml."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path

from indeed_sucks.normalize import parse_location

PROJECT_ROOT = Path(__file__).resolve().parents[2]
PRIVATE_DIR = PROJECT_ROOT / "private"
SETTINGS_PATH = PRIVATE_DIR / "settings.toml"
EXAMPLE_SETTINGS_PATH = PROJECT_ROOT / "config" / "settings.example.toml"
DB_PATH = PRIVATE_DIR / "jobs.db"
FACTS_PATH = PRIVATE_DIR / "facts.toml"
STORIES_PATH = PRIVATE_DIR / "stories.md"
EXAMPLE_STORIES_PATH = PROJECT_ROOT / "config" / "stories.example.md"
ANSWER_BANK_PATH = PRIVATE_DIR / "answer_bank.json"
REAL_CASES_PATH = PRIVATE_DIR / "real_cases.json"


class SettingsError(Exception):
    """Settings are missing or invalid."""


@dataclass
class Settings:
    home: str = "Blue Ridge, GA"
    max_drive_minutes: int = 65
    drive_time_correction: float = 1.0
    drive_check_margin_minutes: float = 10
    # "City, ST" -> minutes Bryan checked on Google Maps. Always beats computed times.
    drive_time_overrides: dict[str, float] = field(default_factory=dict)
    include_remote: bool = True
    search_terms: list[str] = field(default_factory=list)
    sites: list[str] = field(default_factory=lambda: ["indeed"])
    search_radius_miles: int = 60
    hours_old: int = 72
    results_per_site: int = 25
    pause_seconds: float = 5
    detail_pause_seconds: float = 10
    backoff_seconds: float = 60
    max_runs_per_day: int = 2
    contact_url: str = ""
    hard_drop_degree: bool = True
    commission_keywords: list[str] = field(default_factory=list)
    commission_ignore_phrases: list[str] = field(default_factory=list)
    contractor_keywords: list[str] = field(default_factory=lambda: ["1099"])
    max_hourly_range_percent: float = 30
    always_drop_title_keywords: list[str] = field(default_factory=list)
    borderline_description_keywords: list[str] = field(default_factory=list)
    excluded_categories: list[str] = field(default_factory=list)
    ollama_url: str = "http://localhost:11434"
    ai_model: str = "qwen2.5:7b"
    ai_context_tokens: int = 6144
    ai_max_description_chars: int = 14000
    ai_timeout_seconds: float = 300
    review_port: int = 8765
    review_days: int = 7
    banned_phrases: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict) -> Settings:
        known = {f.name for f in fields(cls)}
        unknown = sorted(set(data) - known)
        if unknown:
            raise SettingsError(f"Unknown setting(s): {', '.join(unknown)}")
        settings = cls(**data)
        if not 0.5 <= settings.drive_time_correction <= 1.5:
            raise SettingsError("drive_time_correction should be between 0.5 and 1.5")
        overrides = {}
        for town, minutes in settings.drive_time_overrides.items():
            key = town_key(town)
            if key is None:
                raise SettingsError(f"drive_time_overrides: '{town}' should look like 'City, ST'")
            if not isinstance(minutes, (int, float)) or minutes <= 0:
                raise SettingsError(f"drive_time_overrides: '{town}' needs a number of minutes")
            overrides[key] = float(minutes)
        settings.drive_time_overrides = overrides
        return settings


def town_key(town: str) -> str | None:
    """'cleveland, tennessee' -> 'Cleveland, TN'. None if it isn't 'City, ST'."""
    city, state = parse_location(town)
    if not city or not state:
        return None
    return f"{" ".join(w[:1].upper() + w[1:] for w in city.split())}, {state}"


def load_facts(path: Path = FACTS_PATH) -> dict:
    """Answers from private/facts.toml that have been filled in. Blank ("")
    answers are left out: the tool must never guess them."""
    if not path.exists():
        return {}
    with path.open("rb") as f:
        data = tomllib.load(f)
    return {k: v for k, v in data.items() if v != "" and v is not None}


def load_settings(path: Path = SETTINGS_PATH) -> Settings:
    if not path.exists():
        raise SettingsError(
            f"{path} not found. Copy {EXAMPLE_SETTINGS_PATH} there and edit it."
        )
    with path.open("rb") as f:
        return Settings.from_dict(tomllib.load(f))


_SECTION = re.compile(r"^\s*\[drive_time_overrides\]\s*(#.*)?$")
_ENTRY = re.compile(r'^\s*"([^"]+)"\s*=')


def set_drive_override(path: Path, town: str, minutes: float) -> str:
    """Record a Google Maps drive time in the [drive_time_overrides] table of
    the settings file, keeping the rest of the file (and its comments) as is.
    Returns the normalized town name."""
    key = town_key(town)
    if key is None:
        raise SettingsError(f"'{town}' should look like 'City, ST'")
    if minutes <= 0:
        raise SettingsError("minutes must be more than 0")
    original = path.read_text()
    lines = original.splitlines()
    value = f"{minutes:g}"
    entry = f'"{key}" = {value}'

    start = next((i for i, line in enumerate(lines) if _SECTION.match(line)), None)
    if start is None:
        lines += ["", "[drive_time_overrides]", entry]
    else:
        end = next(
            (i for i in range(start + 1, len(lines)) if lines[i].lstrip().startswith("[")), len(lines)
        )
        existing = next(
            (i for i in range(start + 1, end)
             if (m := _ENTRY.match(lines[i])) and town_key(m.group(1)) == key),
            None,
        )  # fmt: skip
        if existing is not None:
            lines[existing] = entry
        else:
            last = max(
                (i for i in range(start, end) if lines[i].strip() and not lines[i].lstrip().startswith("#")),
                default=start,
            )
            lines.insert(last + 1, entry)
    text = "\n".join(lines) + "\n"
    try:
        Settings.from_dict(tomllib.loads(text))
    except (tomllib.TOMLDecodeError, SettingsError) as e:
        raise SettingsError(f"couldn't update {path} safely ({e}); left it unchanged") from e
    path.write_text(text)
    return key
