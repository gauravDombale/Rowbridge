"""Phase 3: from upload to destination through the real API, queue and database."""

import csv
import io
import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import func, select, update

from rowbridge.db.tables import DestContact, Import, ImportRow, Question, Recipe, Workspace
from rowbridge.jobs import purge
from tests.hubspot import FakeHubSpot
from tests.integration.conftest import StartSystem, System, Visitor

# Headers and values that need no question
PLAIN = """Email,First Name,Last Name,Phone,Company,Country
Ana@example.com,Ana,Diaz,+1 202 555 0123,Acme,US
bo@example.com,Bo,Li,+44 20 7946 0123,=cmd(),GB
bo@example.com,Bo,Again,,Bolt,GB
broken,Cy,Ray,,Core,US
"""


async def ready_import(visitor: Visitor, data: str = PLAIN) -> dict[str, Any]:
    """Uploads a file and accepts every suggested column, as a person would with no model."""
    response = await visitor.upload(data)
    assert response.status_code == 202, response.text
    view = await visitor.after_work(response.json()["id"])
    for _ in range(2):
        if view["status"] == "waiting":
            view = await visitor.answer(
                view, **{q["target"]: suggested(q) for q in view["questions"]}
            )
    assert view["status"] == "ready", view
    return view


def suggested(question: dict[str, Any]) -> str:
    values = [option["value"] for option in question["options"]]
    if question["kind"] == "still_failing":
        return "keep"
    names = {"email": "Email", "first_name": "First Name", "last_name": "Last Name"}
    wanted = f"column:{names.get(question['target'], question['target_label'])}"
    return wanted if wanted in values else "leave_blank"


async def contacts(system: System) -> int:
    async with system.worker.sessions() as session:
        return await session.scalar(select(func.count()).select_from(DestContact)) or 0


async def test_loading_twice_adds_nothing(system: System, visitor: Visitor) -> None:
    view = await ready_import(visitor)
    assert view["counts"] == {"ready": 2, "duplicate": 1, "needs_fix": 1}

    first = await visitor.load(view["id"])
    assert first["status"] == "loaded"
    assert first["last_load"] == {
        "destination": "postgres", "status": "loaded", "sent": 2, "created": 2, "updated": 0,
        "failed": 0,
    }  # fmt: skip
    second = await visitor.load(view["id"])
    assert (second["last_load"]["created"], second["last_load"]["updated"]) == (0, 2)
    assert second["counts"] == {"loaded": 2, "duplicate": 1, "needs_fix": 1}
    assert await contacts(system) == 2


async def test_another_workspace_gets_404_everywhere(system: System, visitor: Visitor) -> None:
    view = await ready_import(visitor)
    row_id = (await visitor.rows(view["id"]))[0]["id"]
    path = f"/imports/{view['id']}"
    async with system.visitor() as stranger:
        await ready_import(stranger)  # Has a workspace of its own
        client = stranger.client
        responses = [
            await client.get(path),
            await client.get(f"{path}/rows"),
            await client.get(f"{path}/export.csv"),
            await client.post(f"{path}/load", json={"destination": "postgres"}),
            await client.post(
                f"{path}/answers", json={"answers": [{"question_id": row_id, "value": "x"}]}
            ),
            await client.put(f"{path}/mappings", json={"mappings": view["mappings"][:1]}),
            await client.patch(f"{path}/rows/{row_id}", json={"clean": {}}),
            await client.delete(path),
        ]
        # A row of someone else's import, under one's own import
        own = await ready_import(stranger)
        responses.append(
            await client.patch(f"/imports/{own['id']}/rows/{row_id}", json={"clean": {}})
        )
    async with system.visitor() as nobody:
        responses.append(await nobody.client.get(path))
    # The mapping body carries display fields, which the API refuses before it looks anything up
    assert {r.status_code for r in responses} <= {404, 422}
    assert [r.status_code for r in responses].count(422) <= 1
    assert (await visitor.get(view["id"]))["status"] == "ready"


async def test_a_changed_cookie_is_worthless(system: System, visitor: Visitor) -> None:
    view = await ready_import(visitor)
    cookie = visitor.client.cookies["rowbridge_workspace"]
    workspace_id, _, signature = cookie.partition(".")
    async with system.visitor() as thief:
        for fake in (workspace_id, f"{workspace_id}.{'0' * len(signature)}", "x.y", "é.é"):
            headers = {b"cookie": b"rowbridge_workspace=" + fake.encode()}
            response = await thief.client.get(f"/imports/{view['id']}", headers=headers)
            assert response.status_code == 404


async def test_rows_come_in_pages_and_by_status(visitor: Visitor) -> None:
    lines = "".join(f"p{i}@example.com,P\n" for i in range(7))
    view = await ready_import(visitor, f"Email,First Name\n{lines}broken,X\n")
    path = f"/imports/{view['id']}/rows"
    numbers: list[int] = []
    cursor: int | None = 0
    while cursor is not None:
        params: Any = {"limit": 3, "cursor": cursor, "status": "ready"}
        page = (await visitor.client.get(path, params=params)).json()
        numbers += [row["row_number"] for row in page["rows"]]
        cursor = page["next_cursor"]
    assert numbers == list(range(2, 9))
    assert (await visitor.client.get(path, params={"limit": 101})).status_code == 422


async def test_editing_a_row_checks_it_again(visitor: Visitor) -> None:
    view = await ready_import(visitor)
    path = f"/imports/{view['id']}/rows"
    (broken,) = await visitor.rows(view["id"], status="needs_fix")
    assert broken["errors"] == {"email": "Not an email address"}

    async def edit(row: dict[str, Any], **clean: str | None) -> Any:
        return await visitor.client.patch(f"{path}/{row['id']}", json={"clean": clean})

    refused = await edit(broken, email="still broken")
    assert refused.status_code == 422
    assert refused.json()["error"]["message"] == "Email: Not an email address."
    assert (await edit(broken, nickname="x")).status_code == 422

    fixed = (await edit(broken, email=" CY@example.com ")).json()
    assert (fixed["status"], fixed["clean"]["email"]) == ("ready", "cy@example.com")

    # Taking an email that another row has makes a duplicate, and giving it up frees both
    taken = (await edit(fixed, email="ana@example.com")).json()
    assert (taken["status"], taken["duplicate_of_row"]) == ("duplicate", 2)
    freed = (await edit(taken, email="cy2@example.com")).json()
    assert freed["status"] == "ready"

    # When the first of two repeated rows changes, the second one takes its place
    (first_bo,) = [r for r in await visitor.rows(view["id"]) if r["row_number"] == 3]
    await edit(first_bo, email="bo2@example.com")
    assert (await visitor.get(view["id"]))["counts"] == {"ready": 4}


async def test_export_is_safe_to_open_in_a_spreadsheet(visitor: Visitor) -> None:
    view = await ready_import(visitor)
    response = await visitor.client.get(f"/imports/{view['id']}/export.csv")
    assert response.headers["content-type"].startswith("text/csv")
    ana, bo = csv.DictReader(io.StringIO(response.text))
    assert (ana["email"], ana["phone"]) == ("ana@example.com", "+12025550123")
    assert bo["company"] == "'=cmd()"


async def test_delete_removes_everything_now(system: System, visitor: Visitor) -> None:
    view = await ready_import(visitor)
    assert (await visitor.client.delete(f"/imports/{view['id']}")).status_code == 204
    assert (await visitor.client.get(f"/imports/{view['id']}")).status_code == 404
    await assert_no_data(system, view["id"])


async def assert_no_data(system: System, import_id: str) -> None:
    async with system.worker.sessions() as session:
        for table in (ImportRow, Question):
            query = select(func.count()).where(table.import_id == uuid.UUID(import_id))
            assert await session.scalar(query) == 0
    config: Any = {"configurable": {"thread_id": import_id}}
    assert await system.worker.saver.aget_tuple(config) is None


async def test_expired_data_is_gone(system: System, visitor: Visitor) -> None:
    old, fresh = await ready_import(visitor), await ready_import(visitor)
    now = datetime.now(UTC)
    async with system.worker.sessions.begin() as session:
        statement = update(Import).where(Import.id == uuid.UUID(old["id"]))
        await session.execute(statement.values(expires_at=now - timedelta(minutes=1)))
    await purge(system.worker, now)

    gone = await visitor.get(old["id"])
    assert (gone["status"], gone["file_name"], gone["profile"]) == ("expired", "expired", None)
    await assert_no_data(system, old["id"])
    async with system.worker.sessions() as session:
        query = select(Import.file_bytes).where(Import.id == uuid.UUID(old["id"]))
        assert await session.scalar(query) is None
    assert (await visitor.get(fresh["id"]))["status"] == "ready"
    blocked = await visitor.client.post(
        f"/imports/{old['id']}/load", json={"destination": "postgres"}
    )
    assert blocked.json()["error"]["code"] == "wrong_state"


async def test_workspaces_unused_for_a_week_disappear(system: System, visitor: Visitor) -> None:
    view = await ready_import(visitor)
    await visitor.load(view["id"])
    now = datetime.now(UTC)
    await purge(system.worker, now + timedelta(days=6))
    assert await contacts(system) == 2
    await purge(system.worker, now + timedelta(days=8))
    assert await contacts(system) == 0
    async with system.worker.sessions() as session:
        for table in (Workspace, Import, Recipe):
            assert await session.scalar(select(func.count()).select_from(table)) == 0


async def test_limits_for_each_workspace_and_address(start_system: StartSystem) -> None:
    async with start_system(imports_per_hour=2, imports_per_day_per_ip=3) as system:
        async with system.visitor() as one, system.visitor() as two:
            assert (await one.upload(PLAIN)).status_code == 202
            assert (await one.upload("%PDF")).status_code == 415
            limited = await one.upload(PLAIN)
            assert limited.status_code == 429
            assert 0 < int(limited.headers["retry-after"]) <= 3600
            # A new cookie does not help for long, because the address is the same
            assert (await two.upload(PLAIN)).status_code == 202
            limited = await two.upload(PLAIN)
            assert limited.json()["error"]["code"] == "rate_limited"
            assert int(limited.headers["retry-after"]) <= 86400


@pytest.mark.parametrize(
    ("data", "status", "code"),
    [
        (b"", 422, "empty_file"),
        (b"\x89PNG....", 415, "unsupported_file"),
        (b"PK\x03\x04broken", 422, "unreadable_file"),
        (b"a\n" * 5002, 422, "too_many_rows"),
        (b",".join([b"h"] * 61) + b"\n" + b",".join([b"v"] * 61), 422, "too_many_columns"),
        (b"x" * (2 * 1024 * 1024 + 1), 413, "file_too_large"),
        (b"x" * (4 * 1024 * 1024), 413, "file_too_large"),
    ],
)
async def test_unusable_files_are_refused_at_once(
    visitor: Visitor, data: bytes, status: int, code: str
) -> None:
    response = await visitor.upload(data)
    error = response.json()["error"]
    assert (response.status_code, error["code"]) == (status, code)
    assert error["request_id"] == response.headers["x-request-id"]


async def test_errors_share_one_shape(visitor: Visitor) -> None:
    client = visitor.client
    for response, code in [
        (await client.get("/imports/not-an-id"), "not_found"),
        (await client.get("/nowhere"), "not_found"),
        (await client.post("/imports", json={"sample": "secret"}), "invalid_answer"),
        (await client.post("/imports", content=b"x"), "invalid_answer"),
        (await client.get("/admin/stats"), "owner_only"),
    ]:
        assert response.json()["error"]["code"] == code


async def test_owner_only(system: System, visitor: Visitor) -> None:
    view = await ready_import(visitor)
    path = f"/imports/{view['id']}/load"
    refused = await visitor.client.post(path, json={"destination": "hubspot"})
    assert (refused.status_code, refused.json()["error"]["code"]) == (403, "owner_only")
    async with system.visitor(authorization="Bearer test-admin") as owner:
        stats = (await owner.client.get("/admin/stats")).json()
        assert stats["days"][0]["imports"] == 1
    async with system.visitor(authorization="Bearer wrong") as other:
        assert (await other.client.get("/admin/stats")).status_code == 403


async def test_file_names_are_cleaned(visitor: Visitor) -> None:
    response = await visitor.upload(PLAIN, "..\\..\\etc/my contacts.csv")
    assert response.json()["file_name"] == "my contacts.csv"


async def test_logs_hold_no_customer_data(
    system: System, visitor: Visitor, capsys: pytest.CaptureFixture[str]
) -> None:
    await ready_import(visitor)
    output = capsys.readouterr().out
    lines = [json.loads(line) for line in output.splitlines() if line.startswith("{")]
    assert {"request", "job.run_import", "node.apply"} <= {line["event"] for line in lines}
    assert all("import_id" in line for line in lines if line["event"].startswith("node."))
    for secret in ("ana@example.com", "Acme", "contacts.csv", "127.0.0.1", "test-admin"):
        assert secret not in output


async def test_a_person_changes_the_column_of_a_field(visitor: Visitor) -> None:
    view = await ready_import(visitor)
    path = f"/imports/{view['id']}/mappings"

    async def change(*mappings: dict[str, Any]) -> Any:
        return await visitor.client.put(path, json={"mappings": list(mappings)})

    response = await change({"target": "last_name", "column": "First Name"})
    assert response.status_code == 202, response.text
    assert response.json()["status"] == "applying"
    changed = await visitor.after_work(view["id"])
    mapping = next(m for m in changed["mappings"] if m["target"] == "last_name")
    assert (mapping["source_columns"], mapping["evidence"]) == (
        ["First Name"],
        "Chosen by a person.",
    )
    assert (await visitor.rows(view["id"]))[0]["clean"]["last_name"] == "Ana"

    await change({"target": "last_name", "column": None})
    await visitor.after_work(view["id"])
    assert (await visitor.rows(view["id"]))[0]["clean"]["last_name"] is None

    code = {"kind": "python", "sources": ["Email"], "code": "def transform(values): return 'x'"}
    for wrong in (
        {"target": "last_name", "column": "Nope"},
        {"target": "nope", "column": "Email"},
        {"target": "email", "column": None},
        {**mapping, "op": code},
        {**mapping, "op": {"kind": "copy", "source": "Nope"}},
    ):
        response = await change(wrong)
        assert (response.status_code, response.json()["error"]["code"]) == (422, "invalid_answer")
    assert (await visitor.get(view["id"]))["status"] == "ready"


async def test_the_owner_loads_into_hubspot(start_system: StartSystem) -> None:
    fake = FakeHubSpot()
    fake.refuse = lambda item: "Not a valid contact" if item["id"].startswith("bo@") else None
    on = {"hubspot_enabled": True, "hubspot_service_key": "test-key"}
    async with start_system(hubspot=fake.client, **on) as system, system.visitor() as visitor:
        view = await ready_import(visitor)
        assert view["hubspot_enabled"] is True
        path = f"/imports/{view['id']}/load"
        for headers in ({}, {"Authorization": "Bearer wrong"}):
            refused = await visitor.client.post(
                path, json={"destination": "hubspot"}, headers=headers
            )
            assert (refused.status_code, refused.json()["error"]["code"]) == (403, "owner_only")
        assert fake.requests == []

        view = await visitor.load(view["id"], "hubspot", token="test-admin")
        assert view["status"] == "partly_loaded"
        assert (view["last_load"]["created"], view["last_load"]["failed"]) == (1, 1)
        (row,) = await visitor.rows(view["id"], status="load_failed")
        assert row["load_note"] == "Not a valid contact"
        assert list(fake.contacts) == ["ana@example.com"]

        fake.refuse = lambda _: None
        view = await visitor.load(view["id"], "hubspot", token="test-admin")
        assert (view["status"], view["last_load"]["created"]) == ("loaded", 1)
        assert view["last_load"]["updated"] == 1
        assert len(fake.contacts) == 2
