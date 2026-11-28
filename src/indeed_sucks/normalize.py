"""The common job shape, plus helpers for locations and duplicate detection."""

from __future__ import annotations

import re
from dataclasses import dataclass
from difflib import SequenceMatcher

US_STATES = {
    "alabama": "AL", "alaska": "AK", "arizona": "AZ", "arkansas": "AR",
    "california": "CA", "colorado": "CO", "connecticut": "CT", "delaware": "DE",
    "district of columbia": "DC", "florida": "FL", "georgia": "GA", "hawaii": "HI",
    "idaho": "ID", "illinois": "IL", "indiana": "IN", "iowa": "IA", "kansas": "KS",
    "kentucky": "KY", "louisiana": "LA", "maine": "ME", "maryland": "MD",
    "massachusetts": "MA", "michigan": "MI", "minnesota": "MN", "mississippi": "MS",
    "missouri": "MO", "montana": "MT", "nebraska": "NE", "nevada": "NV",
    "new hampshire": "NH", "new jersey": "NJ", "new mexico": "NM", "new york": "NY",
    "north carolina": "NC", "north dakota": "ND", "ohio": "OH", "oklahoma": "OK",
    "oregon": "OR", "pennsylvania": "PA", "rhode island": "RI",
    "south carolina": "SC", "south dakota": "SD", "tennessee": "TN", "texas": "TX",
    "utah": "UT", "vermont": "VT", "virginia": "VA", "washington": "WA",
    "west virginia": "WV", "wisconsin": "WI", "wyoming": "WY",
}  # fmt: skip
STATE_CODES = set(US_STATES.values())
COUNTRY_WORDS = {"us", "usa", "united states", "united states of america"}


@dataclass
class Job:
    """One listing in the shape the rest of the tool uses."""

    site: str
    title: str
    company: str | None
    city: str | None
    state: str | None
    is_remote: bool
    pay_min: float | None
    pay_max: float | None
    pay_interval: str | None  # hourly / daily / weekly / monthly / yearly
    pay_source: str | None  # listing / description / estimated (see fetch.py)
    posted_date: str | None  # ISO date
    url: str
    description: str | None
    site_job_id: str | None = None

    @property
    def location_label(self) -> str:
        if self.city and self.state:
            return f"{self.city}, {self.state}"
        return self.city or self.state or ("Remote" if self.is_remote else "?")


def state_code(text: str | None) -> str | None:
    if not text:
        return None
    text = text.strip()
    if text.upper() in STATE_CODES:
        return text.upper()
    return US_STATES.get(text.lower())


def parse_location(text: str | None) -> tuple[str | None, str | None]:
    """'Ellijay, GA, US' -> ('Ellijay', 'GA'). Unknown pieces come back as None."""
    if not text:
        return None, None
    parts = [p.strip() for p in text.split(",") if p.strip()]
    while parts and parts[-1].lower() in COUNTRY_WORDS:
        parts.pop()
    if not parts:
        return None, None
    if len(parts) == 1:
        code = state_code(parts[0])
        if code:
            return None, code
        if parts[0].lower() in {"remote", "anywhere"}:
            return None, None
        return parts[0], None
    city, state = parts[0], state_code(parts[1])
    if city.lower() in {"remote", "anywhere"}:
        city = None
    return city, state


_COMPANY_SUFFIXES = {
    "inc", "incorporated", "llc", "ltd", "limited", "corp", "corporation", "co",
    "company", "lp", "llp", "plc", "the",
}  # fmt: skip
_STORE_NUMBER = re.compile(r"\b(store|location|loc)\s*#?\s*\d+")
_TITLE_NOISE = re.compile(r"\b(full[\s-]?time|part[\s-]?time|ft|pt|fulltime|parttime)\b")


def norm_company(name: str | None) -> str:
    if not name:
        return ""
    words = re.sub(r"[^a-z0-9 ]+", " ", name.lower().replace("&", " and ")).split()
    return " ".join(w for w in words if w not in _COMPANY_SUFFIXES)


def norm_title(title: str) -> str:
    text = _STORE_NUMBER.sub(" ", title.lower())
    text = re.sub(r"[^a-z ]+", " ", text)  # drops digits (store numbers) and punctuation
    text = _TITLE_NOISE.sub(" ", text)
    return " ".join(text.split())


def location_key(job: Job) -> str:
    if job.city:
        return f"{job.city.lower()}|{(job.state or '').lower()}"
    return "remote" if job.is_remote else f"|{(job.state or '').lower()}"


TITLE_SIMILARITY = 0.85


def titles_match(a: str, b: str) -> bool:
    a, b = norm_title(a), norm_title(b)
    if not a or not b:
        return False
    return a == b or SequenceMatcher(None, a, b).ratio() >= TITLE_SIMILARITY


def same_job(a: Job, b: Job) -> bool:
    """Same company + similar title + same city. Jobs with no company never match."""
    company = norm_company(a.company)
    return (
        bool(company)
        and company == norm_company(b.company)
        and location_key(a) == location_key(b)
        and titles_match(a.title, b.title)
    )
