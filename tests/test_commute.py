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
MINUTES = {(34.69, -84.48): 34.2, (33.75, -84.39): 112.0}


def handler(url, params):
    if "nominatim" in url:
        hit = PLACES.get(params["q"])
        return FakeResponse([{"lat": str(hit[0]), "lon": str(hit[1]), "display_name": hit[2]}] if hit else [])
    dest = url.split(";")[1]
    lon, lat = (float(x) for x in dest.split(","))
    return FakeResponse({"code": "Ok", "routes": [{"duration": MINUTES[(lat, lon)] * 60}]})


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
