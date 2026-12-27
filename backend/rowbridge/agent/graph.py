"""The import as a graph: understand the file, map it, test the mapping, ask, then clean it.

Its state is saved after every step, so an import can wait days for an answer and survives a
restart. The state holds only ids and small JSON. Files, profiles and rows stay in the store.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Literal, TypedDict

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime
from langgraph.types import interrupt
from pydantic import ValidationError

from rowbridge.agent.model import (
    MapperModel,
    MappingRequest,
    ModelRequest,
    ModelUnusable,
    RepairRequest,
    sample_answer,
    usable_recipe,
)
from rowbridge.agent.store import ImportStore
from rowbridge.core.apply import FieldErrors, clean_rows, count_errors, spread_sample
from rowbridge.core.heuristics import match_by_name
from rowbridge.core.policy import (
    MAX_ERROR_RATE,
    MAX_QUESTIONS,
    MAX_ROUNDS,
    Answer,
    Question,
    apply_answer,
    find_questions,
    give_up,
    left_empty,
)
from rowbridge.core.profile import FileProfile, profile_table
from rowbridge.core.recipe import FieldMapping, PythonCode, Recipe, fit_columns, make_recipe
from rowbridge.core.schema import CONTACT
from rowbridge.core.validate import Outcome, check_value, fail
from rowbridge.sandbox_client import CodeRefused, Sandbox
from rowbridge.telemetry import log, step

DRY_RUN_ROWS = 500
MAX_REPAIRS = 2
MODEL_TRIES = 2
MAX_FAILING_KEPT = 20
CODE_EXAMPLES = 5


BUDGET_NOTICE = (
    "The AI budget is used up, for today or for this file, so the columns were matched by their "
    "names only. "
    "Check them with care."
)
SAMPLE_NOTICE = "The AI budget is used up, so this sample uses a saved mapping."
UNUSABLE_NOTICE = (
    "The AI gave no usable answer, so the columns were matched by their names only. "
    "Check them with care."
)


class ErrorSummary(TypedDict):
    tried: int
    codes: dict[str, int]
    failing_values: list[str]


class State(TypedDict, total=False):
    import_id: str
    recipe: list[dict[str, Any]]
    reused: bool
    changed: bool
    """Set when a person changed a reused recipe."""
    baseline: dict[str, float]
    model_failed: bool
    notice: str
    """What a person should know when the model did not make the mapping."""
    repairs: int
    errors: dict[str, ErrorSummary]
    examples: dict[str, list[dict[str, str | None]]]
    round: int
    questions: list[dict[str, Any]]
    answered: list[str]
    answered_fields: list[str]
    next_step: Literal["ask", "apply", "stop"]


@dataclass(frozen=True)
class Deps:
    """What the nodes use. It is passed in on each run and never saved."""

    store: ImportStore
    mapper: MapperModel
    sandbox: Sandbox | None
    allow_python: bool
    today: date


type Run = Runtime[Deps]
type Graph = CompiledStateGraph[State, Deps, State, State]


def load_recipe(state: State) -> Recipe:
    fields = [FieldMapping.model_validate(mapping) for mapping in state["recipe"]]
    return Recipe.model_construct(fields=fields)


def dump_recipe(recipe: Recipe) -> list[dict[str, Any]]:
    return [mapping.model_dump() for mapping in recipe.fields]


async def profile(state: State, runtime: Run) -> State:
    store = runtime.context.store
    with step("node.profile"):
        await store.set_status("profiling")
        table = await store.table()
        await store.save_profile(profile_table(table.headers, table.rows))
    return {"repairs": 0, "round": 0, "answered": [], "answered_fields": []}


async def find_recipe(state: State, runtime: Run) -> State:
    store = runtime.context.store
    with step("node.find_recipe"):
        await store.set_status("mapping")
        saved = await store.find_recipe()
        if saved is None:
            return {"reused": False}
        columns = (await store.profile()).names
        try:
            recipe = make_recipe(fit_columns(saved.mappings, columns), columns)
        except ValueError:
            log.info("recipe_does_not_fit")
            return {"reused": False}
    return {"reused": True, "recipe": dump_recipe(recipe), "baseline": saved.baseline_errors}


async def propose(state: State, runtime: Run) -> State:
    deps = runtime.context
    file_profile = await deps.store.profile()
    with step("node.propose"):
        request = MappingRequest(file_profile, deps.allow_python)
        recipe, reason = await ask_model(deps, request)
        if recipe is not None:
            return {"recipe": dump_recipe(recipe), "model_failed": False}
        log.warning("model_unusable", reason=reason)
        notice = BUDGET_NOTICE if reason == "budget_spent" else UNUSABLE_NOTICE
        recipe = match_by_name(file_profile)
        if reason == "budget_spent" and (saved := sample_answer(file_profile)):
            # The demo files keep working when the day's budget is gone
            recipe, notice = make_recipe(saved, file_profile.names), SAMPLE_NOTICE
    return {"recipe": dump_recipe(recipe), "model_failed": True, "notice": notice}


async def ask_model(
    deps: Deps, request: ModelRequest, tries: int = MODEL_TRIES
) -> tuple[Recipe | None, str]:
    """One reply that fits the file, with a second try for a reply that does not."""
    reason = "budget_spent"
    for _ in range(tries):
        reserved = deps.mapper.highest_cost(request)
        if not await deps.store.reserve(reserved):
            # After a bad reply, that reply is the reason, and not the missing money
            return None, reason
        recipe, spent = None, Decimal(0)
        try:
            with step("model.call", purpose=request.purpose, model=deps.mapper.name):
                if isinstance(request, MappingRequest):
                    result = await deps.mapper.propose(request)
                else:
                    result = await deps.mapper.repair(request)
            usage, spent = result.usage, result.usage.cost
            recipe, reason = usable_recipe(result, request), "ok"
        except ValidationError:
            reason = "does_not_fit_the_file"
        except ModelUnusable as problem:
            usage, spent, reason = problem.usage, problem.usage.cost, problem.reason
        finally:
            await deps.store.settle(reserved, spent)
        await deps.store.record_call(request.purpose, usage, reason)
        if recipe is not None:
            return recipe, reason
        if reason not in {"invalid_output", "does_not_fit_the_file", "schema_enforcement_failed"}:
            break
    return None, reason


async def dry_run(state: State, runtime: Run) -> State:
    """Tries the recipe on rows from the whole file and counts what fails."""
    deps = runtime.context
    with step("node.dry_run"):
        table = await deps.store.table()
        rows = spread_sample(table.rows, DRY_RUN_ROWS)
        recipe = load_recipe(state)
        python = await run_code(deps, recipe, rows)
        results = clean_rows(recipe, rows, deps.today, python)
        errors = count_errors(recipe, rows, results)
    examples = {
        target: code_examples(recipe.get(target), rows, outcomes, deps.today)
        for target, outcomes in python.items()
    }
    return {
        "errors": {
            target: {
                "tried": report.tried,
                "codes": report.codes,
                "failing_values": report.failing_values[:MAX_FAILING_KEPT],
            }
            for target, report in errors.items()
        },
        "examples": examples,
    }


async def run_code(
    deps: Deps, recipe: Recipe, rows: Sequence[Mapping[str, str]]
) -> dict[str, list[Outcome]]:
    """Runs every `python` operation in the sandbox. Refused code fails on every row."""
    results: dict[str, list[Outcome]] = {}
    for mapping in recipe.fields:
        if not isinstance(mapping.op, PythonCode):
            continue
        if deps.sandbox is None:
            results[mapping.target] = [fail("code_not_allowed")] * len(rows)
            continue
        try:
            with step("sandbox.run", rows=len(rows)):
                results[mapping.target] = await deps.sandbox.run(mapping.op, rows)
        except CodeRefused:
            results[mapping.target] = [fail("code_refused")] * len(rows)
    return results


def code_examples(
    mapping: FieldMapping,
    rows: Sequence[Mapping[str, str]],
    outcomes: Sequence[Outcome],
    today: date,
) -> list[dict[str, str | None]]:
    """Before and after, as the person who approves the code sees it."""
    field = CONTACT.field(mapping.target)
    found: dict[str, dict[str, str | None]] = {}
    for row, outcome in zip(rows, outcomes, strict=True):
        before = " | ".join(cell for source in mapping.sources if (cell := row[source].strip()))
        if before and before not in found:
            after = None if outcome.error else check_value(field, outcome.value, today).value
            found[before] = {"before": before, "after": after}
        if len(found) == CODE_EXAMPLES:
            break
    return list(found.values())


def field_errors(state: State) -> dict[str, FieldErrors]:
    return {target: FieldErrors(**summary) for target, summary in state["errors"].items()}


def fields_to_repair(state: State) -> dict[str, FieldErrors]:
    """Fields that fail too often, unless a person already decided how to read them."""
    if state["reused"] or state["model_failed"] or state["repairs"] >= MAX_REPAIRS:
        return {}
    return {
        target: report
        for target, report in field_errors(state).items()
        if report.rate > MAX_ERROR_RATE and target not in state["answered_fields"]
    }


async def repair(state: State, runtime: Run) -> State:
    deps = runtime.context
    failing = fields_to_repair(state)
    current = load_recipe(state)
    with step("node.repair", fields=len(failing)):
        file_profile = await deps.store.profile()
        request = RepairRequest(file_profile, deps.allow_python, current.fields, failing)
        repaired, reason = await ask_model(deps, request)
        if repaired is None:
            log.warning("model_unusable", reason=reason)
            return {"repairs": MAX_REPAIRS}
    # Only the failing fields change, whatever else the model rewrote
    for target in failing:
        current = current.replace(repaired.get(target))
    return {"recipe": dump_recipe(current), "repairs": state["repairs"] + 1}


async def decide(state: State, runtime: Run) -> State:
    """Code, not the model, decides whether a person has to look."""
    store = runtime.context.store
    recipe = load_recipe(state)
    notice = state.get("notice")
    notices: list[dict[str, Any]] = [{"target": None, "message": notice}] if notice else []
    with step("node.decide"):
        questions = find_questions(
            await store.profile(),
            recipe,
            field_errors(state),
            answered=state["answered"],
            baseline=state["baseline"] if state["reused"] else None,
            examples=state["examples"],
        )
        if questions and state["round"] < MAX_ROUNDS:
            asked = questions[:MAX_QUESTIONS]
            await store.save_mappings(recipe, notices, reused=state["reused"])
            ids = await store.ask(state["round"] + 1, asked)
            return {"next_step": "ask", "round": state["round"] + 1, "questions": _dump(asked, ids)}
        earlier = left_empty(recipe) if state["reused"] else []
        recipe, warnings, blocked = give_up(recipe, questions)
        warnings = [*notices, *earlier, *warnings]
        await store.save_mappings(recipe, warnings, reused=state["reused"])
        if blocked:
            await store.set_status("needs_mapping")
            return {"next_step": "stop", "recipe": dump_recipe(recipe)}
    return {"next_step": "apply", "recipe": dump_recipe(recipe)}


def _dump(questions: Sequence[Question], ids: Sequence[str]) -> list[dict[str, Any]]:
    return [
        {"id": question_id, "kind": question.kind, "target": question.target, "key": question.key}
        for question, question_id in zip(questions, ids, strict=True)
    ]


async def ask(state: State, runtime: Run) -> State:
    # The node starts again from its top on resume, so nothing else may happen before this line
    answers = interrupt({"questions": state["questions"]})
    return apply_answers(state, await runtime.context.store.profile(), answers)


def apply_answers(state: State, file_profile: FileProfile, answers: Mapping[str, Answer]) -> State:
    recipe = load_recipe(state)
    # The country comes first, because how phones are read depends on it
    for question in sorted(state["questions"], key=lambda q: q["target"] != "country"):
        answer = answers[question["id"]]
        recipe = apply_answer(recipe, file_profile, question["kind"], question["target"], answer)
    return {
        "recipe": dump_recipe(recipe),
        "changed": True,
        "answered": [*state["answered"], *(q["key"] for q in state["questions"])],
        "answered_fields": [*state["answered_fields"], *(q["target"] for q in state["questions"])],
        "questions": [],
    }


async def apply(state: State, runtime: Run) -> State:
    with step("node.apply"):
        await apply_recipe(runtime.context, load_recipe(state))
    return {}


async def apply_recipe(deps: Deps, recipe: Recipe) -> None:
    """Cleans every row. Also runs after a person edits the mapping of a finished import."""
    await deps.store.set_status("applying")
    table = await deps.store.table()
    python = await run_code(deps, recipe, table.rows)
    results = clean_rows(recipe, table.rows, deps.today, python)
    errors = count_errors(recipe, table.rows, results)
    rates = {target: round(report.rate, 6) for target, report in errors.items()}
    await deps.store.finish(recipe, results, rates)


def build_graph(checkpointer: BaseCheckpointSaver[Any]) -> Graph:
    graph = StateGraph(State, context_schema=Deps)
    for node in (profile, find_recipe, propose, dry_run, repair, decide, ask, apply):
        graph.add_node(node)
    graph.add_edge(START, "profile")
    graph.add_edge("profile", "find_recipe")
    graph.add_conditional_edges(
        "find_recipe", lambda s: "dry_run" if s["reused"] else "propose", ["dry_run", "propose"]
    )
    graph.add_edge("propose", "dry_run")
    graph.add_conditional_edges(
        "dry_run", lambda s: "repair" if fields_to_repair(s) else "decide", ["repair", "decide"]
    )
    graph.add_edge("repair", "dry_run")
    graph.add_conditional_edges(
        "decide", lambda s: s["next_step"], {"ask": "ask", "apply": "apply", "stop": END}
    )
    graph.add_edge("ask", "dry_run")
    graph.add_edge("apply", END)
    return graph.compile(checkpointer=checkpointer)
