"""The HubSpot connector and its scripts against a stand-in."""

import uuid
from collections.abc import Iterable
from typing import Any

import httpx
import pytest

from rowbridge.connectors.base import ContactRow, LoadResult
from rowbridge.connectors.hubspot import HubSpotConnector
from rowbridge.core.schema import CONTACT
from rowbridge.jobs import make_worker
from scripts import hubspot_reset, hubspot_setup
from tests.conftest import MakeSettings
from tests.hubspot import FakeHubSpot

VERSION = "2026-09"
IMPORT = uuid.UUID(int=7)


@pytest.fixture(autouse=True)
def waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Waiting is noted instead of done."""
    seen: list[float] = []

    async def sleep(seconds: float) -> None:
        seen.append(seconds)

    monkeypatch.setattr("asyncio.sleep", sleep)
    return seen


def contact(number: int = 1, **values: str | None) -> ContactRow:
    blank = dict.fromkeys(CONTACT.names)
    person = {"email": f"p{number}@example.com", "first_name": f"P{number}"}
    return ContactRow(uuid.UUID(int=number), {**blank, **person, **values})


async def load(
    fake: FakeHubSpot, rows: Iterable[ContactRow], mapped: Iterable[str] = CONTACT.names
) -> LoadResult:
    async with fake.client as client:
        return await HubSpotConnector(client, VERSION, IMPORT, list(mapped)).load(list(rows))


async def test_every_field_goes_to_its_property() -> None:
    fake = FakeHubSpot()
    row = contact(
        last_name="Diaz", phone="+12025550123", company="Acme", job_title="CTO", country="US",
        lifecycle_stage="qualified", signup_date="2025-03-04", contract_value="1200.50",
    )  # fmt: skip
    result = await load(fake, [row])
    assert [(r.row_id, r.outcome) for r in result.rows] == [(row.row_id, "created")]
    method, path, body = fake.requests[0]
    assert (method, path) == ("POST", "/crm/objects/2026-09/contacts/batch/upsert")
    assert body["inputs"] == [
        {
            "id": "p1@example.com",
            "idProperty": "email",
            "objectWriteTraceId": str(row.row_id),
            "properties": {
                "email": "p1@example.com",
                "firstname": "P1",
                "lastname": "Diaz",
                "phone": "+12025550123",
                "company": "Acme",
                "jobtitle": "CTO",
                "lifecyclestage": "salesqualifiedlead",
                "country": "US",
                "rb_signup_date": "2025-03-04",
                "rb_contract_value": "1200.50",
                "rb_import_id": str(IMPORT),
            },
        }
    ]


async def test_blank_cells_are_sent_but_missing_columns_are_not() -> None:
    fake = FakeHubSpot()
    await load(fake, [contact()], mapped=["email", "first_name", "company", "lifecycle_stage"])
    properties = fake.requests[0][2]["inputs"][0]["properties"]
    assert properties["company"] == ""
    assert "phone" not in properties
    # Sending an empty stage would erase the one that HubSpot has
    assert "lifecyclestage" not in properties


async def test_loading_twice_creates_nothing_the_second_time() -> None:
    fake = FakeHubSpot()
    rows = [contact(number) for number in range(1, 251)]
    first, second = await load(fake, rows), await load(fake, rows)
    assert (first.count("created"), second.count("created")) == (250, 0)
    assert second.count("updated") == 250
    assert len(fake.contacts) == 250
    assert [len(body["inputs"]) for _, _, body in fake.requests] == [100, 100, 50] * 2


async def test_207_reports_each_refused_contact() -> None:
    fake = FakeHubSpot()
    fake.refuse = lambda item: "Property values were not valid" if "p2@" in item["id"] else None
    result = await load(fake, [contact(1), contact(2), contact(3)])
    assert [row.outcome for row in result.rows] == ["created", "failed", "created"]
    assert (result.rows[1].code, result.rows[1].message) == (
        "not_accepted", "Property values were not valid",
    )  # fmt: skip


async def test_a_contact_that_hubspot_does_not_mention_is_not_called_loaded() -> None:
    fake = FakeHubSpot(httpx.Response(200, json={"status": "COMPLETE", "results": []}))
    (row,) = (await load(fake, [contact()])).rows
    assert row.outcome == "failed"


async def test_one_bad_contact_does_not_stop_its_batch() -> None:
    fake = FakeHubSpot()
    fake.reject = lambda item: "Email address is invalid" if "p37@" in item["id"] else None
    result = await load(fake, [contact(number) for number in range(1, 101)])
    assert result.count("created") == 99
    (failed,) = [row for row in result.rows if row.outcome == "failed"]
    assert (failed.row_id, failed.message) == (uuid.UUID(int=37), "Email address is invalid")
    assert [row.row_id.int for row in result.rows] == list(range(1, 101))


async def test_it_waits_as_long_as_hubspot_asks(waits: list[float]) -> None:
    fake = FakeHubSpot(
        httpx.Response(429, headers={"Retry-After": "7"}),
        httpx.Response(429, headers={"Retry-After": "99999"}),
        httpx.Response(429),
    )
    result = await load(fake, [contact()])
    assert result.count("created") == 1
    assert waits[:2] == [7, 60]
    assert 4 <= waits[2] <= 8


@pytest.mark.parametrize(
    "trouble", [httpx.Response(503), httpx.Response(423), httpx.ConnectError("down")]
)
async def test_five_tries_at_most(waits: list[float], trouble: Any) -> None:
    fake = FakeHubSpot(*[trouble] * 9)
    result = await load(fake, [contact(number) for number in range(1, 151)])
    assert len(fake.requests) == 5
    assert len(waits) == 4
    assert {(row.outcome, row.code) for row in result.rows} == {("failed", "unavailable")}
    assert len(result.rows) == 150


async def test_a_refused_key_is_not_tried_again(waits: list[float]) -> None:
    fake = FakeHubSpot(key="wrong")
    result = await load(fake, [contact(number) for number in range(1, 151)])
    assert (len(fake.requests), waits) == (1, [])
    assert {(row.outcome, row.code) for row in result.rows} == {("failed", "key_refused")}


async def test_a_stage_that_hubspot_kept_is_a_warning() -> None:
    fake = FakeHubSpot()
    await load(fake, [contact(lifecycle_stage="customer")])
    (row,) = (await load(fake, [contact(lifecycle_stage="lead")])).rows
    assert (row.outcome, row.code) == ("updated", "stage_kept")
    assert 'kept the stage "customer"' in (row.message or "")


async def test_a_worker_with_hubspot_needs_a_key(make_settings: MakeSettings) -> None:
    with pytest.raises(ValueError, match="HUBSPOT_SERVICE_KEY"):
        async with make_worker(make_settings(hubspot_enabled=True)):
            pass


class TestScripts:
    @pytest.fixture
    def say(self, monkeypatch: pytest.MonkeyPatch) -> Any:
        def answer(text: str) -> None:
            monkeypatch.setattr("builtins.input", lambda _: text)

        return answer

    async def test_setup_adds_only_what_is_missing(self, say: Any) -> None:
        fake = FakeHubSpot()
        fake.properties.add("rb_import_id")
        say("yes")
        await hubspot_setup.set_up(fake.client, VERSION)
        added = [body["name"] for method, _, body in fake.requests if method == "POST"]
        assert added == ["rb_signup_date", "rb_contract_value"]
        say("no")
        # Nothing is left to do, so it does not even ask
        await hubspot_setup.set_up(fake.client, VERSION)

    async def test_setup_changes_nothing_without_a_yes(self, say: Any) -> None:
        fake = FakeHubSpot()
        say("no")
        with pytest.raises(SystemExit, match="Nothing was changed"):
            await hubspot_setup.set_up(fake.client, VERSION)
        assert [method for method, _, _ in fake.requests] == ["GET"]

    async def test_reset_archives_only_our_contacts(self, say: Any) -> None:
        fake = FakeHubSpot()
        await load(fake, [contact(number) for number in range(1, 251)])
        fake.contacts["own@example.com"] = {"email": "own@example.com"}
        fake.contacts["blank@example.com"] = {"email": "blank@example.com", "rb_import_id": ""}
        say("no")
        with pytest.raises(SystemExit, match="Nothing was changed"):
            await hubspot_reset.reset(fake.client, VERSION)
        assert len(fake.contacts) == 252
        say("yes")
        await hubspot_reset.reset(fake.client, VERSION)
        assert set(fake.contacts) == {"own@example.com", "blank@example.com"}
