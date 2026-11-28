import tomllib

import pytest

from indeed_sucks.config import Settings, SettingsError, set_drive_override, town_key

TEMPLATE = """home = "Blue Ridge, GA"
max_drive_minutes = 65

# Overrides go last.
[drive_time_overrides]
# "Canton, GA" = 58
"""


def test_town_key_normalizes():
    assert town_key("cleveland, tennessee") == "Cleveland, TN"
    assert town_key("Blue Ridge, GA, USA") == "Blue Ridge, GA"
    assert town_key("Cleveland") is None


def test_overrides_loaded_with_normalized_keys():
    s = Settings.from_dict({"drive_time_overrides": {"canton, georgia": 58}})
    assert s.drive_time_overrides == {"Canton, GA": 58.0}
    with pytest.raises(SettingsError):
        Settings.from_dict({"drive_time_overrides": {"Canton": 58}})
    with pytest.raises(SettingsError):
        Settings.from_dict({"drive_time_overrides": {"Canton, GA": -5}})


def test_drive_set_adds_and_replaces_keeping_comments(tmp_path):
    path = tmp_path / "settings.toml"
    path.write_text(TEMPLATE)
    assert set_drive_override(path, "cleveland, tn", 72) == "Cleveland, TN"
    set_drive_override(path, "Canton, GA", 58)
    set_drive_override(path, "Cleveland, TN", 70)  # replaces, doesn't duplicate
    text = path.read_text()
    assert "# Overrides go last." in text and '# "Canton, GA" = 58' in text
    data = tomllib.loads(text)
    assert data["drive_time_overrides"] == {"Cleveland, TN": 70, "Canton, GA": 58}
    assert data["max_drive_minutes"] == 65
    assert text.count("Cleveland, TN") == 1


def test_drive_set_creates_section_if_missing(tmp_path):
    path = tmp_path / "settings.toml"
    path.write_text('home = "Blue Ridge, GA"\n')
    set_drive_override(path, "Jasper, GA", 45)
    assert tomllib.loads(path.read_text())["drive_time_overrides"] == {"Jasper, GA": 45}


def test_drive_set_rejects_bad_input(tmp_path):
    path = tmp_path / "settings.toml"
    path.write_text(TEMPLATE)
    with pytest.raises(SettingsError):
        set_drive_override(path, "Cleveland", 72)
    with pytest.raises(SettingsError):
        set_drive_override(path, "Cleveland, TN", 0)
    assert path.read_text() == TEMPLATE
