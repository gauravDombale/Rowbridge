"""The evaluation has to be right before any number it prints means something."""

import json
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from evals import generate, report, run
from evals.score import Expected, Output, Row, intervals, score_case, summarize
from evals.systems import LIMITS, CaseFiles
from evals.words import DEV, TEST

from rowbridge.core.schema import CONTACT
from rowbridge.readers import read_table


def files_in(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.fixture(scope="module")
def dev_cases() -> list[CaseFiles]:
    return run.load_cases("dev")


def right_answer(expected: Expected) -> Output:
    return Output(mapping=deepcopy(expected.mapping), rows=deepcopy(expected.rows))


class TestGenerator:
    @pytest.mark.parametrize("split", ["dev", "test"])
    def test_the_same_seed_gives_the_same_files(self, split: str, tmp_path: Path) -> None:
        generate.write_split(split, tmp_path)
        assert files_in(tmp_path / split) == files_in(generate.CASES / split)

    def test_splits_have_the_right_size_and_every_damage(self) -> None:
        for split, count in [("dev", 20), ("test", 30)]:
            cases = run.load_cases(split)
            found = {damage for case in cases for damage in case.expected.damages}
            assert len(cases) == count
            assert found == {*generate.HEADER_DAMAGE, *generate.OTHER_DAMAGE}

    def test_dev_and_test_share_no_header_wording(self) -> None:
        def wording(words: Any) -> set[str]:
            lists = [*words.renamed.values(), *words.abbreviated.values()]
            return {header.lower() for headers in lists for header in headers}

        assert not wording(DEV) & wording(TEST)
        assert not set(DEV.foreign) & set(TEST.foreign)

    def test_answers_name_real_columns(self, dev_cases: list[CaseFiles]) -> None:
        for case in dev_cases:
            table = read_table(case.data, LIMITS)
            columns = {name for names in case.expected.mapping.values() for name in names}
            assert columns <= set(table.headers)
            assert table.row_numbers == list(case.expected.rows)


class TestScorer:
    def test_right_answers_score_perfectly(self, dev_cases: list[CaseFiles]) -> None:
        scores = [score_case(case.expected, right_answer(case.expected)) for case in dev_cases]
        summary: Any = summarize(scores)
        metrics = summary["metrics"]
        assert metrics["silent_error_rate"] == 0
        assert metrics["column_accuracy"] == metrics["value_accuracy"] == metrics["rows_ready"] == 1
        assert summary["worst_cases"] == []
        assert summary["intervals"]["value_accuracy"] == [1, 1]

    @pytest.fixture
    def expected(self) -> Expected:
        clean: dict[str, str | None] = dict.fromkeys(CONTACT.names)
        clean |= {"email": "a@example.com", "first_name": "Ana", "company": "Acme"}
        mapping: dict[str, list[str]] = {name: [] for name in CONTACT.names}
        mapping |= {"email": ["Mail"], "first_name": ["Name"], "company": ["Firm"]}
        rows = {2: Row("ready", clean), 3: Row("ready", clean | {"email": "b@example.com"})}
        return Expected("x", ["renamed_headers"], mapping, rows, {"company": "?"})

    def planted(self, expected: Expected, **values: str | None) -> Output:
        answer = right_answer(expected)
        answer.rows[2] = replace(answer.rows[2], clean=answer.rows[2].clean | values)
        return answer

    def test_a_wrong_value_in_a_ready_row_is_silent(self, expected: Expected) -> None:
        score = score_case(expected, self.planted(expected, company="Bolt"))
        assert (score.silent_errors, score.ready_values) == (1, 6)
        assert (score.right_values, score.expected_values) == (5, 6)

    def test_a_missing_value_is_silent_too(self, expected: Expected) -> None:
        assert score_case(expected, self.planted(expected, company=None)).silent_errors == 1

    def test_a_value_from_nowhere_is_silent_too(self, expected: Expected) -> None:
        score = score_case(expected, self.planted(expected, phone="+12025550123"))
        assert (score.silent_errors, score.ready_values) == (1, 7)

    def test_a_flagged_field_is_wrong_but_not_silent(self, expected: Expected) -> None:
        answer = replace(self.planted(expected, company="Bolt"), flagged={"company"})
        score = score_case(expected, answer)
        assert (score.silent_errors, score.right_values) == (0, 5)

    def test_a_row_held_back_for_fixing_is_not_silent(self, expected: Expected) -> None:
        answer = self.planted(expected, company="Bolt")
        answer.rows[2] = replace(answer.rows[2], status="needs_fix")
        score = score_case(expected, answer)
        assert (score.silent_errors, score.ready_rows, score.valid_rows) == (0, 1, 2)

    def test_a_lost_row_lowers_value_accuracy(self, expected: Expected) -> None:
        answer = right_answer(expected)
        del answer.rows[3]
        score = score_case(expected, answer)
        assert (score.right_values, score.expected_values, score.ready_rows) == (3, 6, 1)

    def test_an_invented_row_is_silent(self, expected: Expected) -> None:
        answer = right_answer(expected)
        answer.rows[9] = answer.rows[2]
        assert score_case(expected, answer).silent_errors == 3

    def test_a_wrong_column_is_named_as_the_cause(self, expected: Expected) -> None:
        answer = self.planted(expected, company="Bolt")
        answer.mapping["company"] = ["Bank"]
        score = score_case(expected, answer)
        assert score.right_columns == 9
        assert list(score.causes) == ['company: used "Bank", right was "Firm"']

    def test_questions_are_counted_and_judged(self, expected: Expected) -> None:
        answer = replace(right_answer(expected), asked=["company", "phone"])
        summary: Any = summarize([score_case(expected, answer)])
        assert summary["metrics"]["questions_per_file"] == 2
        assert summary["metrics"]["questions_needed_share"] == 0.5

    def test_intervals_resample_whole_files_and_repeat(self, expected: Expected) -> None:
        good = score_case(expected, right_answer(expected))
        bad = score_case(expected, self.planted(expected, company="Bolt"))
        first = intervals([good, good, bad])
        assert first == intervals([good, good, bad])
        low, high = first["silent_error_rate"] or (0, 0)
        assert low == 0 < high


MODEL = run.Model("claude-opus-5-6", "medium")


def without_a_model() -> dict[str, Any]:
    """The saved baseline, as it looks when only name matching has run."""
    baseline: dict[str, Any] = json.loads(run.BASELINE.read_text())
    systems = {"name_matching": baseline["systems"]["name_matching"]}
    return {**baseline, "model": None, "effort": None, "systems": systems}


class TestResults:
    def test_the_replayed_model_is_no_worse_than_the_saved_baseline(self) -> None:
        baseline = json.loads(run.BASELINE.read_text())
        chosen = run.Model(baseline["model"], baseline["effort"])
        assert run.problems_against_baseline(run.run("dev", chosen), baseline) == []

    def test_a_model_that_was_never_recorded_fails_the_check(self) -> None:
        baseline = json.loads(run.BASELINE.read_text())
        problems = run.problems_against_baseline(run.run("dev", MODEL), baseline)
        assert "rowbridge is in the baseline but did not run." in problems

    def test_a_worse_result_fails_the_check(self) -> None:
        baseline = json.loads(run.BASELINE.read_text())
        worse = deepcopy(baseline)
        worse["systems"]["name_matching"]["metrics"]["silent_error_rate"] += 0.006
        worse["systems"]["name_matching"]["metrics"]["value_accuracy"] -= 0.011
        assert len(run.problems_against_baseline(worse, baseline)) == 2
        assert run.problems_against_baseline({**baseline, "systems": {}}, baseline)
        assert run.problems_against_baseline({**baseline, "case_hash": "x"}, baseline)

    def test_the_table_never_shows_a_number_for_a_system_that_did_not_run(self) -> None:
        table = report.readme_table(without_a_model())
        assert "| Rowbridge, questions answered | Not run yet |" in table

    def test_only_the_marked_part_of_the_readme_changes(self) -> None:
        text = f"a\n{report.START}\nold\n{report.END}\nb"
        assert report.put_table(text, "new") == f"a\n{report.START}\nnew\n{report.END}\nb"
        with pytest.raises(ValueError, match="no place"):
            report.put_table("a", "new")

    def test_models_are_compared_from_their_newest_dev_runs(self) -> None:
        baseline = without_a_model()
        assert "No model has run" in report.comparison([baseline])
        systems = dict.fromkeys(report.SYSTEM_LABELS, baseline["systems"]["name_matching"])
        ran = {**baseline, "effort": "medium", "systems": systems}
        table = report.comparison(
            [
                {**ran, "model": "claude-haiku-5-5"},
                {**ran, "model": "claude-opus-5-6"},
                {**ran, "model": "claude-opus-5-6", "split": "test"},
            ]
        )
        assert table.count("medium effort") == 2
        assert "Name matching, no AI: silent error rate 5.76%" in table
