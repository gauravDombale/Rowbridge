from httpx import ASGITransport, AsyncClient

from rowbridge.api.app import create_app
from rowbridge.api.health import check_database
from tests.conftest import MakeSettings


async def test_healthz_does_not_need_the_database(make_settings: MakeSettings) -> None:
    app = create_app(make_settings())
    async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as client:
        response = await client.get("/api/v1/healthz")
    assert (response.status_code, response.json()) == (200, {"status": "ok"})


async def test_readyz_says_ready_when_the_database_is_up(make_settings: MakeSettings) -> None:
    app = create_app(make_settings())
    app.dependency_overrides[check_database] = lambda: True
    async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as client:
        response = await client.get("/api/v1/readyz")
    assert (response.status_code, response.json()) == (200, {"status": "ready", "database": "up"})


async def test_readyz_is_503_when_the_database_is_down(make_settings: MakeSettings) -> None:
    # Nothing listens on port 1, so this goes through the real check
    app = create_app(make_settings(database_url="postgresql://user:pass@127.0.0.1:1/none"))
    async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as client:
        response = await client.get("/api/v1/readyz")
    assert response.status_code == 503
    assert response.json() == {"status": "not_ready", "database": "down"}
