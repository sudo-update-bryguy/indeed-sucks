"""Commute check: one-way drive time from home, using free OpenStreetMap services.

- Nominatim turns "City, ST" into coordinates (max 1 request/second, identifying
  User-Agent required: https://operations.osmfoundation.org/policies/nominatim/).
- The public OSRM demo server gives driving time between two points (also max
  1 request/second).

Every lookup is cached in the database, so a town is only ever looked up once.
Network failures are not cached; the job stays borderline and can be re-screened.
"""

from __future__ import annotations

import re
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass

import requests

from indeed_sucks import __version__, db
from indeed_sucks.config import town_key
from indeed_sucks.normalize import US_STATES, parse_location
from indeed_sucks.verdict import BORDERLINE, DROPPED, KEEP, Finding

STATE_NAMES = {code: name.title() for name, code in US_STATES.items()}
NOT_TOWNS = {"county", "state", "country", "region"}


def _plain(name: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9 ]+", " ", name.lower().replace("saint ", "st ")).split())

NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
OSRM_URL = "https://router.project-osrm.org/route/v1/driving/{a_lon},{a_lat};{b_lon},{b_lat}"
MIN_SECONDS_BETWEEN_REQUESTS = 1.1


class LookupFailed(Exception):
    """A map service couldn't be reached or answered badly. Not cached."""


def format_minutes(minutes: float) -> str:
    total = round(minutes)
    hours, mins = divmod(total, 60)
    return f"{hours}h{mins:02d}m" if hours else f"{mins}m"


class OsmClient:
    """Talks to Nominatim and OSRM politely: one request at a time, at most one
    per 1.1 seconds per service, with a User-Agent that says who we are."""

    def __init__(
        self,
        contact_url: str,
        session: requests.Session | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not contact_url:
            raise ValueError(
                "contact_url is empty in private/settings.toml. Nominatim and OSRM "
                "require an identifying User-Agent; set it to your GitHub URL."
            )
        self.session = session or requests.Session()
        self.session.headers["User-Agent"] = f"indeed-sucks/{__version__} (+{contact_url})"
        self.sleep, self.clock = sleep, clock
        self._last: dict[str, float] = {}

    def _get(self, service: str, url: str, params: dict | None = None) -> dict | list:
        last = self._last.get(service)
        if last is not None:
            wait = MIN_SECONDS_BETWEEN_REQUESTS - (self.clock() - last)
            if wait > 0:
                self.sleep(wait)
        try:
            resp = self.session.get(url, params=params, timeout=20)
        except requests.RequestException as e:
            raise LookupFailed(f"{service}: {e}") from e
        finally:
            self._last[service] = self.clock()
        if resp.status_code != 200:
            raise LookupFailed(f"{service}: HTTP {resp.status_code}")
        try:
            return resp.json()
        except ValueError as e:
            raise LookupFailed(f"{service}: bad JSON") from e

    def geocode(self, city: str, state: str) -> tuple[float, float, str] | None:
        state_name = STATE_NAMES.get(state.upper(), state)
        results = self._get(
            "nominatim",
            NOMINATIM_URL,
            {
                "q": f"{city}, {state_name}",
                "countrycodes": "us",
                "featureType": "settlement",
                "format": "jsonv2",
                "limit": 5,
            },
        )
        # Take the first result that IS the town: in the right state, named
        # exactly the town, and not a county ("Jasper, GA" must not become
        # Jasper County, 150 miles south of Pickens County's Jasper).
        for hit in results or []:
            name = hit.get("display_name", "")
            first = name.split(",")[0]
            if (
                state_name.lower() in name.lower()
                and _plain(first) == _plain(city)
                and hit.get("addresstype") not in NOT_TOWNS
            ):
                return float(hit["lat"]), float(hit["lon"]), name
        return None

    def route(self, a: tuple[float, float], b: tuple[float, float]) -> tuple[float, float] | None:
        """(minutes, miles) by car from a to b, or None if there's no route."""
        url = OSRM_URL.format(a_lat=a[0], a_lon=a[1], b_lat=b[0], b_lon=b[1])
        data = self._get("osrm", url, {"overview": "false"})
        if data.get("code") == "NoRoute" or not data.get("routes"):
            return None
        if data.get("code") != "Ok":
            raise LookupFailed(f"osrm: {data.get('code')}")
        top = data["routes"][0]
        return top["duration"] / 60, top["distance"] / 1609.344


class Commute:
    """Drive times from home, cached in the database.

    The cache holds raw OSRM minutes; `correction` (drive_time_correction) is
    applied on the way out, so changing it never needs new lookups."""

    def __init__(
        self,
        conn: sqlite3.Connection,
        client: OsmClient | None,
        home: str,
        correction: float = 1.0,
        overrides: dict[str, float] | None = None,
    ) -> None:
        self.conn, self.client, self.home, self.correction = conn, client, home, correction
        self.overrides = overrides or {}  # keys already normalized by config.town_key

    def checked_minutes(self, city: str, state: str) -> float | None:
        """A drive time Bryan checked on Google Maps, if there is one."""
        return self.overrides.get(town_key(f"{city}, {state}") or "")

    def _coords(self, city: str, state: str) -> tuple[float, float] | None:
        place = f"{city}, {state}"
        row = db.get_place(self.conn, place)
        if row is None:
            hit = self.client.geocode(city, state)
            lat, lon, name = hit if hit else (None, None, None)
            db.put_place(self.conn, place, lat, lon, name)
            row = db.get_place(self.conn, place)
        return None if row["lat"] is None else (row["lat"], row["lon"])

    def route_to(self, city: str, state: str) -> tuple[float | None, float | None, str | None]:
        """(minutes, miles, None) on success, else (None, None, why)."""
        place = f"{city}, {state}"
        cached = db.get_drive(self.conn, self.home, place)
        if cached is not None and (cached["minutes"] is None or cached["miles"] is not None):
            if cached["minutes"] is None:
                return None, None, "no driving route found"
            return cached["minutes"] * self.correction, cached["miles"], None
        home_city, home_state = parse_location(self.home)
        home = self._coords(home_city or "", home_state or "")
        if home is None:
            raise LookupFailed(f"couldn't find home ({self.home}) on the map")
        dest = self._coords(city, state)
        if dest is None:
            return None, None, f"couldn't find '{place}' on the map"
        hit = self.client.route(home, dest)
        minutes, miles = hit if hit else (None, None)
        db.put_drive(self.conn, self.home, place, minutes, miles)
        if minutes is None:
            return None, None, "no driving route found"
        return minutes * self.correction, miles, None

    def drive_time(self, city: str, state: str) -> DriveTime:
        """Checked time if there is one (no lookup needed), else computed."""
        checked = self.checked_minutes(city, state)
        if checked is not None:
            return DriveTime(checked, CHECKED)
        minutes, _, problem = self.route_to(city, state)
        return DriveTime(minutes, COMPUTED, problem)


CHECKED, COMPUTED = "checked", "computed"


@dataclass(frozen=True)
class DriveTime:
    minutes: float | None
    source: str  # checked (Google Maps override) / computed (OSRM x correction)
    problem: str | None = None


def check_commute(
    city: str | None,
    state: str | None,
    is_remote: bool,
    *,
    commute: Commute | None,
    max_drive_minutes: float,
    include_remote: bool,
    check_margin: float = 0,
) -> tuple[Finding, float | None]:
    if is_remote:
        if include_remote:
            return Finding(KEEP, "remote"), None
        return Finding(DROPPED, "remote job (include_remote is off)"), None
    if not city or not state:
        listed = ", ".join(p for p in (city, state) if p) or "nothing"
        return Finding(BORDERLINE, f"check location (only '{listed}' listed)"), None
    if commute is None:
        return Finding(BORDERLINE, "check location (map lookup is off)"), None
    try:
        dt = commute.drive_time(city, state)
    except LookupFailed as e:
        return Finding(BORDERLINE, f"check location (map lookup failed: {e})"), None
    if dt.minutes is None:
        return Finding(BORDERLINE, f"check location ({dt.problem})"), None
    minutes, shown, limit = dt.minutes, format_minutes(dt.minutes), f"{max_drive_minutes:g}m"
    if dt.source == CHECKED:
        if minutes > max_drive_minutes:
            return Finding(DROPPED, f"drive time {shown} (checked) > {limit}"), minutes
        return Finding(KEEP, f"drive time {shown} (checked)"), minutes
    if abs(minutes - max_drive_minutes) <= check_margin:
        town = town_key(f"{city}, {state}") or f"{city}, {state}"
        return Finding(BORDERLINE, f"check drive time to {town} (computed ~{shown}, limit {limit})"), minutes
    if minutes > max_drive_minutes:
        return Finding(DROPPED, f"drive time {shown} > {limit}"), minutes
    return Finding(KEEP, f"drive time {shown}"), minutes
