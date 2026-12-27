"""The systems under comparison. All but name matching need a model, live or recorded.

Generated code stays switched off here, so the same results come out on any machine, with or
without Docker.
"""

import asyncio
import time
import uuid
from collections.abc import Callable, Coroutine, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from evals.score import Expected, Output, Row
from rowbridge.agent.graph import (
    Deps,
    State,
    ask_model,
    build_graph,
    field_errors,
    load_recipe,
)
from rowbridge.agent.model import MapperModel, MappingRequest, ModelUnusable, Usage
from rowbridge.agent.store import SavedRecipe
from rowbridge.core.apply import CleanRow, clean_rows
from rowbridge.core.heuristics import match_by_name
from rowbridge.core.policy import KEEP, LEAVE_BLANK, Answer, Question, find_questions
from rowbridge.core.profile import FileProfile, profile_table
from rowbridge.core.recipe import FieldMapping, Recipe, Unmapped
from rowbridge.core.schema import CONTACT
from rowbridge.core.status import ImportStatus
from rowbridge.readers import Limits, Table, read_table

LIMITS = Limits(max_bytes=2 * 1024 * 1024, max_rows=5000, max_columns=60)
# Generated dates never pass this day, so results do not depend on when they are made
TODAY = date(2026, 12, 1)


@dataclass(frozen=True)
class CaseFiles:
    data: bytes
    expected: Expected


class MissingRecording(Exception):
    """Without this stop, a missing reply would count as the model's own failure."""


class ApiOutage(Exception):
    """The API failed, which must not count as a failure of the model either."""


class LimitReached(Exception):
    """The cost limit of a live run does not allow the next call."""


@dataclass
class Purse:
    """What a live run may still spend, over all its cases."""

    limit: Decimal = Decimal(0)
    spent: Decimal = Decimal(0)

    def reserve(self, amount: Decimal) -> None:
        if self.spent + amount > self.limit:
            raise LimitReached(f"The next call could pass the limit. ${self.spent:.2f} was spent.")
        self.spent += amount

    def settle(self, reserved: Decimal, spent: Decimal) -> None:
        # Recorded replies reserve nothing, and carry a cost that was paid in an earlier run
        if reserved:
            self.spent += spent - reserved


@dataclass
class MemoryStore:
    """One import in memory, with the same methods as the database's store."""

    data: bytes
    purse: Purse = field(default_factory=Purse)
    saved: SavedRecipe | None = None
    status: ImportStatus = "queued"
    recipe: Recipe | None = None
    results: list[CleanRow] = field(default_factory=list)
    warnings: list[dict[str, Any]] = field(default_factory=list)
    asked: dict[str, Question] = field(default_factory=dict)
    calls: list[tuple[str, Usage, str]] = field(default_factory=list)
    _profile: FileProfile | None = None

    async def table(self) -> Table:
        return read_table(self.data, LIMITS)

    async def profile(self) -> FileProfile:
        assert self._profile is not None
        return self._profile

    async def save_profile(self, profile: FileProfile) -> None:
        self._profile = profile

    async def set_status(self, status: ImportStatus) -> None:
        self.status = status

    async def find_recipe(self) -> SavedRecipe | None:
        return self.saved

    async def save_mappings(
        self, recipe: Recipe, warnings: Sequence[dict[str, Any]], *, reused: bool
    ) -> None:
        self.recipe, self.warnings = recipe, list(warnings)

    async def ask(self, round_number: int, questions: Sequence[Question]) -> list[str]:
        self.status = "waiting"
        new = {f"{round_number}-{number}": q for number, q in enumerate(questions, start=1)}
        self.asked.update(new)
        return list(new)

    async def answers(self) -> dict[str, Answer]:
        return {}

    async def finish(
        self, recipe: Recipe, results: Sequence[CleanRow], error_rates: Mapping[str, float]
    ) -> None:
        self.status, self.recipe, self.results = "ready", recipe, list(results)
        self.saved = SavedRecipe(recipe.fields, dict(error_rates))

    async def reserve(self, amount: Decimal) -> bool:
        self.purse.reserve(amount)
        return True

    async def settle(self, reserved: Decimal, spent: Decimal) -> None:
        self.purse.settle(reserved, spent)

    async def record_call(self, purpose: str, usage: Usage, outcome: str) -> None:
        if outcome == "not_recorded":
            raise MissingRecording("A reply is not recorded for this prompt, model and effort.")
        if ModelUnusable(outcome, usage).is_outage:
            raise ApiOutage(f"The API could not answer ({outcome}).")
        self.calls.append((purpose, usage, outcome))


type Answerer = Callable[[Question], Answer]


async def run_graph(store: MemoryStore, mapper: MapperModel, answer: Answerer | None) -> State:
    """Runs one import to its end, or up to its first question when nobody answers."""
    graph = build_graph(InMemorySaver())
    thread: Any = {"configurable": {"thread_id": str(uuid.uuid4())}}
    deps = Deps(store=store, mapper=mapper, sandbox=None, allow_python=False, today=TODAY)
    step: Any = {"import_id": "evaluation"}
    while True:
        await graph.ainvoke(step, thread, context=deps)
        snapshot = await graph.aget_state(thread)
        state: State = snapshot.values  # type: ignore[assignment]
        if not snapshot.next or answer is None:
            return state
        step = Command(resume={q["id"]: answer(store.asked[q["id"]]) for q in state["questions"]})


def name_matching(case: CaseFiles) -> Output:
    """Baseline 1: headers and default parsing. It asks nothing and warns about nothing."""
    started = time.perf_counter()
    table = read_table(case.data, LIMITS)
    recipe = match_by_name(profile_table(table.headers, table.rows))
    return _output(table, recipe, _clean(recipe, table), seconds=time.perf_counter() - started)


@dataclass(frozen=True)
class ModelSystems:
    """The three systems that use the model."""

    mapper: MapperModel
    purse: Purse = field(default_factory=Purse)

    def all(self) -> dict[str, Callable[[CaseFiles], Output]]:
        return {
            "single_prompt": lambda case: _finish(self.single_prompt(case)),
            "rowbridge_no_answers": lambda case: _finish(self.no_answers(case)),
            "rowbridge": lambda case: _finish(self.with_answers(case)),
        }

    async def single_prompt(self, case: CaseFiles) -> Output:
        """One model call whose reply is used as it is. No dry run, repair or questions."""
        started = time.perf_counter()
        store = MemoryStore(case.data, self.purse)
        table = await store.table()
        profile = profile_table(table.headers, table.rows)
        deps = Deps(store=store, mapper=self.mapper, sandbox=None, allow_python=False, today=TODAY)
        recipe, _ = await ask_model(deps, MappingRequest(profile, allow_python=False), tries=1)
        recipe = recipe or _nothing_mapped()
        results = _clean(recipe, table)
        return _output(table, recipe, results, store, seconds=time.perf_counter() - started)

    async def no_answers(self, case: CaseFiles) -> Output:
        """Every field with an open question counts as not filled."""
        started = time.perf_counter()
        store = MemoryStore(case.data, self.purse)
        state = await run_graph(store, self.mapper, answer=None)
        table, recipe, open_fields = await store.table(), load_recipe(state), set[str]()
        if state["next_step"] == "ask":
            questions = find_questions(await store.profile(), recipe, field_errors(state))
            open_fields = {question.target for question in questions}
            for target in open_fields:
                recipe = recipe.replace(_empty(target))
        results = _clean(recipe, table)
        seconds = time.perf_counter() - started
        return _output(table, recipe, results, store, open_fields, seconds)

    async def with_answers(self, case: CaseFiles) -> Output:
        """A script answers from the answer files, as a careful person would."""
        started = time.perf_counter()
        store = MemoryStore(case.data, self.purse)
        table = await store.table()
        person = CarefulPerson(case.expected, table, store)
        await run_graph(store, self.mapper, person.answer)
        assert store.recipe is not None
        # An import that stops because a required field stays unclear has no rows
        results = store.results or None
        return _output(table, store.recipe, results, store, seconds=time.perf_counter() - started)


def _finish(run: Coroutine[Any, Any, Output]) -> Output:
    return asyncio.run(run)


def _clean(recipe: Recipe, table: Table) -> list[CleanRow]:
    return clean_rows(recipe, table.rows, TODAY)


def _empty(target: str) -> FieldMapping:
    return FieldMapping(
        target=target, op=Unmapped(), confidence="low", evidence="", alternatives=[]
    )


def _nothing_mapped() -> Recipe:
    return Recipe(fields=[_empty(name) for name in CONTACT.names])


def _output(
    table: Table,
    recipe: Recipe,
    results: Sequence[CleanRow] | None,
    store: MemoryStore | None = None,
    open_fields: set[str] | None = None,
    seconds: float = 0.0,
) -> Output:
    asked = [question.target for question in store.asked.values()] if store else []
    warned = {warning["target"] for warning in store.warnings} if store else set()
    calls = [usage for _, usage, _ in store.calls] if store else []
    return Output(
        mapping={mapping.target: mapping.sources for mapping in recipe.fields},
        rows={}
        if results is None
        else {
            number: Row(result.status, result.clean)
            for number, result in zip(table.row_numbers, results, strict=True)
        },
        flagged={*asked, *warned, *(open_fields or set())},
        asked=asked,
        cost_usd=float(sum((usage.cost for usage in calls), Decimal(0))),
        # Replies come from files here, so the time the model took is added back
        seconds=seconds + sum(usage.milliseconds for usage in calls) / 1000,
    )


@dataclass(frozen=True)
class CarefulPerson:
    """Knows the right answers and picks among the choices offered, never anything else."""

    expected: Expected
    table: Table
    store: MemoryStore

    def answer(self, question: Question) -> Answer:
        target, payload = question.target, question.payload
        choices = [option["value"] for option in payload["options"]]
        truth = self.expected.ambiguous.get(target)
        match question.kind:
            case "date_order":
                return truth or payload["preselected"] or choices[0]
            case "phone_country":
                wanted = f"region:{truth}"
                return wanted if wanted in choices else KEEP
            case "mixed_currency":
                return "plain" if self.expected.mapping[target] else LEAVE_BLANK
            case "value_meaning":
                return {value: self._meaning(target, value) for value in payload["values"]}
            case "still_failing" if self._uses_right_columns(target):
                return KEEP
            case "approve_code":
                return "approve" if self._uses_right_columns(target) else LEAVE_BLANK
            case _:
                return self._column(target, choices)

    def _sources(self, target: str) -> list[str]:
        assert self.store.recipe is not None
        return self.store.recipe.get(target).sources

    def _uses_right_columns(self, target: str) -> bool:
        return set(self._sources(target)) == set(self.expected.mapping[target])

    def _column(self, target: str, choices: list[str]) -> str:
        right = self.expected.mapping[target]
        if KEEP in choices and self._uses_right_columns(target):
            return KEEP
        for wanted in [*(f"column:{name}" for name in right), LEAVE_BLANK]:
            if wanted in choices:
                return wanted
        return choices[0]

    def _meaning(self, target: str, value: str) -> str | None:
        """The clean value that the answer file gives to rows holding this text."""
        (source,) = self._sources(target)
        for number, row in zip(self.table.row_numbers, self.table.rows, strict=True):
            right = self.expected.rows.get(number)
            if right and row[source].strip() == value.strip() and right.clean[target]:
                return right.clean[target]
        return None
