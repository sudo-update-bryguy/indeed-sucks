import pytest

from indeed_sucks import db
from indeed_sucks.commute import Commute, OsmClient, check_commute, format_minutes
from tests.conftest import FakeResponse, FakeSession

# Made-up coordinates; only the fake OSRM below cares about them.
PLACES = {
    "Blue Ridge, Georgia": (34.86, -84.32, "Blue Ridge, Fannin County, Georgia, United States"),
    "Ellijay, Georgia": (34.69, -84.48, "Ellijay, Gilmer County, Georgia, United States"),
    "Atlanta, Georgia": (33.75, -84.39, "Atlanta, Fulton County, Georgia, United States"),
    "Springfield, Georgia": (39.80, -89.64, "Springfield, Sangamon County, Illinois, United States"),
}
# Nominatim's real answer for "Jasper, Georgia": the county comes first.
JASPER = [
    {"lat": "33.33", "lon": "-83.69", "display_name": "Jasper County, Georgia, United States", "addresstype": "county"},
    {"lat": "34.47", "lon": "-84.43", "display_name": "Jasper, Pickens County, Georgia, United States", "addresstype": "town"},
]
MINUTES = {(34.69, -84.48): 34.2, (33.75, -84.39): 112.0, (34.47, -84.43): 41.0, (33.33, -83.69): 191.0}
MILES = {(34.69, -84.48): 22.0, (33.75, -84.39): 90.0, (34.47, -84.43): 31.0, (33.33, -83.69): 157.0}


def handler(url, params):
    if "nominatim" in url:
        if params["q"] == "Jasper, Georgia":
            return FakeResponse(JASPER)
        hit = PLACES.get(params["q"])
        return FakeResponse([{"lat": str(hit[0]), "lon": str(hit[1]), "display_name": hit[2]}] if hit else [])
    dest = url.split(";")[1]
    lon, lat = (float(x) for x in dest.split(","))
    return FakeResponse({"code": "Ok", "routes": [{"duration": MINUTES[(lat, lon)] * 60,
                                                   "distance": MILES[(lat, lon)] * 1609.344}]})


@pytest.fixture
def setup(tmp_path):
    session = FakeSession(handler)
    sleeps = []
    client = OsmClient("https://example.com/me", session=session, sleep=sleeps.append, clock=lambda: 0.0)
    conn = db.connect(tmp_path / "jobs.db")
    return Commute(conn, client, "Blue Ridge, GA"), session, sleeps


def check(commute, city, state, remote=False, include_remote=True):
    return check_commute(city, state, remote, commute=commute, max_drive_minutes=55, include_remote=include_remote)


def test_user_agent_identifies_the_tool(setup):
    _, session, _ = setup
    assert session.headers["User-Agent"].startswith("indeed-sucks/")
    assert "https://example.com/me" in session.headers["User-Agent"]


def test_contact_url_required():
    with pytest.raises(ValueError, match="contact_url"):
        OsmClient("")


def test_within_limit_kept(setup):
    commute, _, _ = setup
    finding, minutes = check(commute, "Ellijay", "GA")
    assert finding.status == "keep"
    assert finding.text == "drive time 34m"
    assert minutes == pytest.approx(34.2)


def test_over_limit_dropped_with_drive_time(setup):
    commute, _, _ = setup
    finding, _ = check(commute, "Atlanta", "GA")
    assert finding.status == "dropped"
    assert finding.text == "drive time 1h52m > 55m"


def test_lookups_are_cached_per_city(setup):
    commute, session, _ = setup
    check(commute, "Ellijay", "GA")
    calls = len(session.calls)
    assert calls == 3  # home geocode, Ellijay geocode, route
    check(commute, "Ellijay", "GA")
    check(commute, "Atlanta", "GA")
    assert len(session.calls) == calls + 2  # Atlanta geocode + route; home and Ellijay cached


def test_rate_limited_to_one_request_per_second(setup):
    _, _, sleeps = setup
    commute, _, sleeps = setup
    check(commute, "Ellijay", "GA")
    # Fake clock never advances, so every request after the first per service waits.
    assert sleeps and all(s >= 1.0 for s in sleeps)


def test_remote_skips_commute(setup):
    commute, session, _ = setup
    finding, minutes = check(commute, None, None, remote=True)
    assert (finding.status, finding.text, minutes) == ("keep", "remote", None)
    assert session.calls == []
    finding, _ = check(commute, None, None, remote=True, include_remote=False)
    assert finding.status == "dropped"


@pytest.mark.parametrize("city, state", [(None, "GA"), (None, None), ("Ellijay", None)])
def test_no_usable_location_is_borderline(setup, city, state):
    commute, session, _ = setup
    finding, _ = check(commute, city, state)
    assert finding.status == "borderline"
    assert finding.text.startswith("check location")
    assert session.calls == []


def test_unknown_town_is_borderline(setup):
    commute, _, _ = setup
    finding, _ = check(commute, "Nowhereville", "GA")
    assert finding.status == "borderline"
    assert finding.text.startswith("check location")


def test_same_name_town_in_other_state_rejected(setup):
    commute, _, _ = setup
    finding, _ = check(commute, "Springfield", "GA")
    assert finding.status == "borderline"


def test_network_failure_is_borderline_and_not_cached(tmp_path):
    def broken(url, params):
        return FakeResponse({}, status_code=503)

    conn = db.connect(tmp_path / "jobs.db")
    client = OsmClient("https://example.com/me", session=FakeSession(broken), sleep=lambda s: None)
    finding, _ = check(Commute(conn, client, "Blue Ridge, GA"), "Ellijay", "GA")
    assert finding.status == "borderline"
    assert "map lookup failed" in finding.text
    assert conn.execute("SELECT COUNT(*) FROM places").fetchone()[0] == 0


def test_format_minutes():
    assert format_minutes(34.4) == "34m"
    assert format_minutes(72) == "1h12m"
    assert format_minutes(55) == "55m"


def test_route_gives_miles_and_caches_them(setup):
    commute, session, _ = setup
    minutes, miles, problem = commute.route_to("Ellijay", "GA")
    assert (round(minutes, 1), round(miles, 1), problem) == (34.2, 22.0, None)
    calls = len(session.calls)
    assert commute.route_to("Ellijay", "GA")[1] == pytest.approx(22.0)
    assert len(session.calls) == calls


def test_old_cache_rows_without_miles_get_looked_up_again(setup):
    commute, session, _ = setup
    db.put_drive(commute.conn, "Blue Ridge, GA", "Ellijay, GA", 34.2)  # made before miles existed
    _, miles, _ = commute.route_to("Ellijay", "GA")
    assert miles == pytest.approx(22.0)


def test_old_database_gains_miles_column(tmp_path):
    import sqlite3

    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE drive_times (origin TEXT, place TEXT, minutes REAL, looked_up_at TEXT, PRIMARY KEY (origin, place))")
    old.commit()
    old.close()
    conn = db.connect(path)
    assert "miles" in {r["name"] for r in conn.execute("PRAGMA table_info(drive_times)")}


def test_county_with_town_name_is_skipped(setup):
    commute, _, _ = setup
    minutes, miles, _ = commute.route_to("Jasper", "GA")
    assert minutes == pytest.approx(41.0)  # the town of Jasper, not Jasper County
    row = db.get_place(commute.conn, "Jasper, GA")
    assert row["display_name"].startswith("Jasper, Pickens County")


def test_correction_applied_but_cache_stays_raw(setup):
    commute, session, _ = setup
    commute.correction = 0.855
    minutes, _, _ = commute.route_to("Ellijay", "GA")
    assert minutes == pytest.approx(34.2 * 0.855)
    assert db.get_drive(commute.conn, "Blue Ridge, GA", "Ellijay, GA")["minutes"] == pytest.approx(34.2)
    calls = len(session.calls)
    commute.correction = 1.0
    assert commute.route_to("Ellijay", "GA")[0] == pytest.approx(34.2)  # from cache, no lookup
    assert len(session.calls) == calls


def test_corrected_time_decides_the_limit(setup):
    commute, _, _ = setup
    commute.correction = 0.5  # Atlanta: 112 raw -> 56 corrected
    finding, _ = check_commute("Atlanta", "GA", False, commute=commute, max_drive_minutes=65, include_remote=True)
    assert (finding.status, finding.text) == ("keep", "drive time 56m")


def near(commute, city, state, limit=65, margin=10):
    return check_commute(city, state, False, commute=commute, max_drive_minutes=limit,
                         include_remote=True, check_margin=margin)[0]  # fmt: skip


def test_computed_time_near_limit_is_borderline(setup):
    commute, _, _ = setup
    commute.correction = 0.5  # Atlanta 56m: within 10 of 65
    f = near(commute, "Atlanta", "GA")
    assert f.status == "borderline"
    assert f.text == "check drive time to Atlanta, GA (computed ~56m, limit 65m)"
    commute.correction = 0.66  # 74m: over, but still within 10
    assert near(commute, "Atlanta", "GA").status == "borderline"
    commute.correction = 0.7  # 78m: clearly over
    assert near(commute, "Atlanta", "GA").status == "dropped"
    assert near(commute, "Ellijay", "GA").status == "keep"  # 34m: clearly within


def test_checked_time_beats_computed_and_needs_no_lookup(setup):
    commute, session, _ = setup
    commute.overrides = {"Atlanta, GA": 64}
    f = near(commute, "atlanta", "Georgia")
    assert (f.status, f.text) == ("keep", "drive time 1h04m (checked)")  # near the limit, but checked
    assert session.calls == []
    commute.overrides = {"Ellijay, GA": 72}
    f = near(commute, "Ellijay", "GA")
    assert (f.status, f.text) == ("dropped", "drive time 1h12m (checked) > 65m")


def test_silly_correction_rejected():
    import pytest as _pytest

    from indeed_sucks.config import Settings, SettingsError

    with _pytest.raises(SettingsError):
        Settings.from_dict({"drive_time_correction": 0.1})
