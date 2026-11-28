import pytest

from indeed_sucks.config import Settings, load_settings, EXAMPLE_SETTINGS_PATH


@pytest.fixture
def settings() -> Settings:
    """The committed example settings, with a made-up contact URL."""
    s = load_settings(EXAMPLE_SETTINGS_PATH)
    s.contact_url = "https://example.com/test"
    return s


class FakeResponse:
    def __init__(self, data, status_code=200):
        self._data, self.status_code = data, status_code

    def json(self):
        return self._data

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests

            raise requests.HTTPError(f"HTTP {self.status_code}")


class FakeSession:
    """Stands in for requests.Session. `handler(url, params)` returns a FakeResponse."""

    def __init__(self, handler):
        self.handler, self.headers, self.calls = handler, {}, []

    def get(self, url, params=None, timeout=None):
        self.calls.append((url, params))
        return self.handler(url, params)
