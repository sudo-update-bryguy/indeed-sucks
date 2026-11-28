"""Load settings from private/settings.toml."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
PRIVATE_DIR = PROJECT_ROOT / "private"
SETTINGS_PATH = PRIVATE_DIR / "settings.toml"
EXAMPLE_SETTINGS_PATH = PROJECT_ROOT / "config" / "settings.example.toml"
DB_PATH = PRIVATE_DIR / "jobs.db"


class SettingsError(Exception):
    """Settings are missing or invalid."""


@dataclass
class Settings:
    home: str = "Blue Ridge, GA"
    max_drive_minutes: int = 55
    include_remote: bool = True
    search_terms: list[str] = field(default_factory=list)
    sites: list[str] = field(default_factory=lambda: ["indeed", "linkedin"])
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

    @classmethod
    def from_dict(cls, data: dict) -> Settings:
        known = {f.name for f in fields(cls)}
        unknown = sorted(set(data) - known)
        if unknown:
            raise SettingsError(f"Unknown setting(s): {', '.join(unknown)}")
        return cls(**data)


def load_settings(path: Path = SETTINGS_PATH) -> Settings:
    if not path.exists():
        raise SettingsError(
            f"{path} not found. Copy {EXAMPLE_SETTINGS_PATH} there and edit it."
        )
    with path.open("rb") as f:
        return Settings.from_dict(tomllib.load(f))
