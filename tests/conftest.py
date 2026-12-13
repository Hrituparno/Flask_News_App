import pytest

from services import gdelt


@pytest.fixture(autouse=True)
def no_live_gdelt(monkeypatch):
    """Tests never call the real GDELT API; tests that need it supply their own data."""
    gdelt._cache.clear()
    monkeypatch.setattr(gdelt, "search", lambda keyword, timeout=12.0: [])
    monkeypatch.setattr(gdelt, "cached", lambda keyword: None)
