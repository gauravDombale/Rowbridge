"""Settings for tests. They never read the developer's `.env` file."""

from collections.abc import Callable
from typing import Any

import pytest

from rowbridge.settings import Settings

type MakeSettings = Callable[..., Settings]

TEST_VALUES = {
    "database_url": "postgresql://user:pass@localhost:1/none",
    "session_secret": "test-session",
    "admin_token": "test-admin",
    "ip_hash_salt": "test-salt",
    "runner_token": "test-runner",
}


@pytest.fixture
def make_settings(monkeypatch: pytest.MonkeyPatch) -> MakeSettings:
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)

    def make(**changes: Any) -> Settings:
        return Settings(_env_file=None, **{**TEST_VALUES, **changes})

    return make
