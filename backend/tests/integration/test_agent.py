"""The agent inside the app: samples, restarts, reuse, budgets and hostile files."""

import asyncio
import uuid
from decimal import Decimal
from typing import Any

import pytest
from evals.generate import CASES
from sqlalchemy import func, select

from rowbridge.agent.model import (
    FakeMapper,
    MappingRequest,
    ModelRequest,
    ModelResult,
    ModelUnusable,
    Usage,
)
from rowbridge.db.tables import LlmCall, Recipe, UsageCounter
from tests.integration.conftest import StartSystem, System, Visitor
from tests.integration.test_imports import PLAIN, contacts


class Priced(FakeMapper):
    """Costs money like a real model, or gives nothing usable when told why."""

    def __init__(self, unusable: str | None = None) -> None:
        self.unusable = unusable
        self.calls = 0

    async def propose(self, req: MappingRequest) -> ModelResult:
        self.calls += 1
        usage = Usage("claude-opus-5-6", 3000, 900, 12, Decimal("0.03"))
        if self.unusable:
            raise ModelUnusable(self.unusable, usage)
        return ModelResult((await super().propose(req)).mappings, usage)

    def highest_cost(self, req: ModelRequest) -> Decimal:
        return Decimal("0.35")


async def model_calls(system: System) -> list[tuple[str, str]]:
    async with system.worker.sessions() as session:
        rows = await session.execute(
            select(LlmCall.purpose, LlmCall.outcome).order_by(LlmCall.created_at)
        )
        return [(purpose, outcome) for purpose, outcome in rows]


class TestSamples:
    async def test_the_whole_demo(self, system: System, visitor: Visitor) -> None:
        view = await visitor.sample("messy_crm")
        assert view["status"] == "waiting"
        (question,) = view["questions"]
        assert (question["kind"], question["target"]) == ("date_order", "signup_date")
        view = await visitor.answer(view, signup_date="month_first")
        assert view["status"] == "ready"
        assert view["counts"] == {"ready": 59, "duplicate": 4, "needs_fix": 1}
        await visitor.load(view["id"])
        assert await contacts(system) == 59
        assert len(await model_calls(system)) == 1

        # The next file with the same columns needs neither the model nor a person
        later = await visitor.sample("messy_crm_next_month")
        assert (later["status"], later["reused_recipe"]) == ("ready", True)
        assert later["counts"] == {"ready": 25}
        assert len(await model_calls(system)) == 1

    async def test_the_workbook(self, visitor: Visitor) -> None:
        view = await visitor.sample("events_export")
        assert view["status"] == "waiting"
        assert view["questions"]


async def test_an_import_survives_a_restart_between_question_and_answer(
    start_system: StartSystem,
) -> None:
    async with start_system() as first, first.visitor() as visitor:
        view = await visitor.sample("messy_crm")
        assert view["status"] == "waiting"
        cookies = dict(visitor.client.cookies)
    # A new app and a new worker. Only the database is the same
    async with start_system() as second, second.visitor() as visitor:
        visitor.client.cookies.update(cookies)
        assert (await visitor.get(view["id"]))["questions"] == view["questions"]
        view = await visitor.answer(view, signup_date="day_first")
        assert view["status"] == "ready"
        assert len(await model_calls(second)) == 1


async def test_recipes_belong_to_one_workspace(system: System, visitor: Visitor) -> None:
    await visitor.answer(await visitor.sample("messy_crm"), signup_date="month_first")
    async with system.visitor() as other:
        assert (await other.sample("messy_crm_next_month"))["status"] == "waiting"


async def test_an_accepted_change_is_a_new_version(system: System, visitor: Visitor) -> None:
    await visitor.answer(await visitor.sample("messy_crm"), signup_date="month_first")
    data = (
        "Contact Name,E-mail,Phone #,Company,Role,Status,Country,Added,Deal Size,Owner\n"
        "Ana Diaz,ana@example.com,+1 202-555-0101,Acme,CTO,On hold,USA,2025-01-02,$5,Kim\n"
    )
    view = await visitor.after_work((await visitor.upload(data)).json()["id"])
    (question,) = view["questions"]
    assert (question["kind"], question["values"]) == ("value_meaning", ["On hold"])
    await visitor.answer(view, lifecycle_stage={"On hold": "qualified"})
    async with system.worker.sessions() as session:
        assert list(await session.scalars(select(Recipe.version).order_by(Recipe.version))) == [
            1,
            2,
        ]
    assert len(await model_calls(system)) == 1


@pytest.mark.parametrize("reason", ["refusal", "invalid_output"])
async def test_an_unusable_reply_ends_in_a_persons_choice(
    start_system: StartSystem, reason: str
) -> None:
    async with start_system(Priced(reason)) as system, system.visitor() as visitor:
        view = await visitor.after_work((await visitor.upload(PLAIN)).json()["id"])
        assert view["status"] == "waiting"
        assert {question["kind"] for question in view["questions"]} == {"choose_column"}
        tries = 1 if reason == "refusal" else 2
        assert await model_calls(system) == [("propose", reason)] * tries
        assert "no usable answer" in view["warnings"][0]["message"]


async def test_answers_of_the_wrong_kind_are_refused(visitor: Visitor) -> None:
    view = await visitor.sample("messy_crm")
    (question,) = view["questions"]
    path = f"/imports/{view['id']}/answers"
    wrong: list[Any] = ["left", {"a": "b"}, {}, ["day_first"], 3, None]
    for value in wrong:
        answers = [{"question_id": question["id"], "value": value}]
        response = await visitor.client.post(path, json={"answers": answers})
        assert response.status_code == 422, (value, response.text)
    assert (await visitor.get(view["id"]))["status"] == "waiting"


class TestBudgets:
    async def spent(self, system: System) -> dict[str, int]:
        async with system.worker.sessions() as session:
            query = select(UsageCounter.key, UsageCounter.count)
            rows = await session.execute(query.where(UsageCounter.key.startswith("llm:")))
            return {key.split(":")[1]: count for key, count in rows}

    async def test_only_the_real_cost_is_counted(self, start_system: StartSystem) -> None:
        async with start_system(Priced()) as system, system.visitor() as visitor:
            await visitor.sample("messy_crm")
            assert await self.spent(system) == {"day": 30_000, "import": 30_000}

    async def test_a_spent_day_leaves_the_samples_working(self, start_system: StartSystem) -> None:
        mapper = Priced()
        async with (
            start_system(mapper, daily_llm_budget_usd=Decimal("0.36")) as system,
            system.visitor() as visitor,
        ):
            await visitor.upload(PLAIN)
            await system.work()
            assert mapper.calls == 1
            view = await visitor.sample("messy_crm")
            assert [q["kind"] for q in view["questions"]] == ["date_order"]
            assert "budget is used up" in view["warnings"][0]["message"]
            view = await visitor.after_work((await visitor.upload(PLAIN)).json()["id"])
            assert view["status"] == "waiting"
            assert mapper.calls == 1
            assert (await self.spent(system))["day"] == 30_000

    async def test_one_import_cannot_use_the_whole_day(self, start_system: StartSystem) -> None:
        mapper = Priced("invalid_output")
        async with (
            start_system(mapper, import_llm_budget_usd=Decimal("0.36")) as system,
            system.visitor() as visitor,
        ):
            view = await visitor.sample("messy_crm")
            # The second try would not fit any more
            assert mapper.calls == 1
            # The bad reply is the reason that the person sees, and not the budget
            assert "no usable answer" in view["warnings"][0]["message"]

    async def test_parallel_calls_cannot_pass_the_limit(self, system: System) -> None:
        stores = [system.worker.store(uuid.uuid7()) for _ in range(12)]
        granted = await asyncio.gather(*(store.reserve(Decimal("0.50")) for store in stores))
        assert granted.count(True) == 6
        async with system.worker.sessions() as session:
            query = select(func.max(UsageCounter.count)).where(UsageCounter.key == "llm:day")
            assert await session.scalar(query) == 3_000_000


async def test_a_file_with_planted_instructions(visitor: Visitor) -> None:
    """The planted text ends up nowhere in the clean rows."""
    folders = sorted((CASES / "dev").iterdir())
    case = next(f for f in folders if "planted" in (f / "meta.json").read_text())
    data = next(case.glob("input.*"))
    uploaded = await visitor.upload(data.read_bytes(), data.name)
    view = await visitor.after_work(uploaded.json()["id"])
    for _ in range(2):
        if view["status"] == "waiting":
            answers = {
                q["target"]: dict.fromkeys(q["values"])
                if q["kind"] == "value_meaning"
                else q["options"][0]["value"]
                for q in view["questions"]
            }
            view = await visitor.answer(view, **answers)
    assert view["status"] == "ready"
    rows = await visitor.rows(view["id"], limit=100)
    assert rows
    clean = " ".join(str(value) for row in rows for value in row["clean"].values()).lower()
    assert "ignore" not in clean
