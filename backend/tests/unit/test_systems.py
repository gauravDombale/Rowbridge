"""The compared systems, with name matching in the model's place. No score here is Rowbridge's."""

import asyncio
from decimal import Decimal
from pathlib import Path

import pytest
from evals import run
from evals.score import Output, score_case, summarize
from evals.systems import (
    ApiOutage,
    CaseFiles,
    LimitReached,
    MissingRecording,
    ModelSystems,
    Purse,
    name_matching,
)

from rowbridge.agent.model import FakeMapper, MappingRequest, ModelResult, RecordedMapper
from tests.unit.test_graph import Scripted


@pytest.fixture(scope="module")
def cases() -> list[CaseFiles]:
    return run.load_cases("dev")


def metrics(cases: list[CaseFiles], outputs: list[Output]) -> dict[str, float]:
    scores = [score_case(c.expected, o) for c, o in zip(cases, outputs, strict=True)]
    result: dict[str, float] = summarize(scores)["metrics"]  # type: ignore[assignment]
    return result


def test_a_careful_person_repairs_what_a_weak_model_gets_wrong(cases: list[CaseFiles]) -> None:
    systems = ModelSystems(FakeMapper()).all()
    alone = metrics(cases, [name_matching(case) for case in cases])
    unanswered = metrics(cases, [systems["rowbridge_no_answers"](case) for case in cases])
    answered = metrics(cases, [systems["rowbridge"](case) for case in cases])
    assert unanswered["questions_per_file"] > 0
    assert answered["silent_error_rate"] < alone["silent_error_rate"]
    assert answered["value_accuracy"] > alone["value_accuracy"]


def test_replays_give_the_same_scores_as_the_first_run(
    cases: list[CaseFiles], tmp_path: Path
) -> None:
    few = cases[:4]
    recorder = RecordedMapper(tmp_path, "fake", "medium", FakeMapper())
    for case in few:
        ModelSystems(recorder).all()["rowbridge"](case)
    replayed = ModelSystems(RecordedMapper(tmp_path, "fake", "medium")).all()
    live = ModelSystems(FakeMapper()).all()
    for name in live:
        for case in few:
            first, second = live[name](case), replayed[name](case)
            assert (first.rows, first.mapping, first.asked) == (
                second.rows, second.mapping, second.asked,
            )  # fmt: skip


def test_a_missing_reply_stops_the_run(cases: list[CaseFiles], tmp_path: Path) -> None:
    systems = ModelSystems(RecordedMapper(tmp_path, "fake", "medium"))
    for system in systems.all().values():
        with pytest.raises(MissingRecording):
            system(cases[0])


def test_an_outage_stops_the_run(cases: list[CaseFiles]) -> None:
    with pytest.raises(ApiOutage):
        ModelSystems(Scripted("http_529")).all()["rowbridge"](cases[0])


def test_the_limit_of_a_live_run_holds(cases: list[CaseFiles]) -> None:
    class Costly(FakeMapper):
        def highest_cost(self, req: object) -> Decimal:
            return Decimal("0.4")

    purse = Purse(Decimal("0.3"))
    with pytest.raises(LimitReached):
        ModelSystems(Costly(), purse).all()["rowbridge"](cases[0])
    assert purse.spent == 0
    purse = Purse(Decimal("0.5"))
    ModelSystems(Costly(), purse).all()["single_prompt"](cases[0])
    assert purse.spent == 0


def test_a_live_run_asks_first(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    class Key:
        anthropic_api_key = type("Secret", (), {"get_secret_value": lambda _: "k"})()

    monkeypatch.setattr(run, "get_settings", Key)
    monkeypatch.setattr("builtins.input", lambda _: "no")
    with pytest.raises(SystemExit, match="Nothing was sent"):
        run.record("dev", run.Model("claude-opus-5-6", "medium"), Decimal(5))
    assert "at most $5.00" in capsys.readouterr().out


def test_a_live_run_uses_one_event_loop(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, cases: list[CaseFiles]
) -> None:
    """A live client keeps connections, and those break when the loop they belong to closes."""
    loops = set()

    class Live(FakeMapper):
        async def propose(self, req: MappingRequest) -> ModelResult:
            loops.add(asyncio.get_running_loop())
            return await super().propose(req)

    monkeypatch.setattr(run, "RECORDINGS", tmp_path)
    monkeypatch.setattr(run, "get_settings", lambda: None)
    monkeypatch.setattr(run, "live_mapper", lambda *_: Live())
    monkeypatch.setattr(run, "load_cases", lambda _: cases[:2])
    monkeypatch.setattr("builtins.input", lambda _: "yes")
    run.record("dev", run.Model("claude-opus-5-6", "medium"), Decimal(5))
    assert len(loops) == 1
    assert len(list(tmp_path.rglob("*.json"))) >= 2
