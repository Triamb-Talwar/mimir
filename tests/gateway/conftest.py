import pytest

from gateway import policy


@pytest.fixture(autouse=True)
def daytime(monkeypatch):
    """Tests run at any hour; his quiet hours (night) silenced alerts and broke 8 tests
    after midnight (2026-12-21). Tests about quiet hours set it themselves."""
    monkeypatch.setattr(policy, "is_quiet", lambda hour=None: False)
