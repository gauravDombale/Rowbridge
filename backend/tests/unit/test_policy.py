"""One test for each reason to ask, and for what each answer changes."""

from typing import Any

import pytest

from rowbridge.core.apply import FieldErrors
from rowbridge.core.policy import (
    MAX_ERROR_RATE,
    InvalidAnswer,
    Question,
    apply_answer,
    check_answer,
    find_questions,
    give_up,
)
from rowbridge.core.profile import FileProfile, profile_table
from rowbridge.core.recipe import (
    Copy,
    MapValues,
    ParseDate,
    ParseNumber,
    ParsePhone,
    PythonCode,
    Recipe,
    SplitName,
    ValuePair,
    make_recipe,
)
from rowbridge.core.schema import CONTACT
from tests.unit.test_recipe import mapping

COLUMNS: dict[str, list[str]] = {
    "Mail": ["a@example.com", "b@example.com"],
    "Person": ["Ana Diaz", "Bo Li"],
    "Firm": ["Acme", "Bolt"],
    "Bank": ["X", "Y"],
    "When": ["03/04/2025", "2025-01-02"],
    "Line": ["202 555 0123", "+44 20 7946 0123"],
    "State": ["Won", "Hmm"],
    "Fee": ["$5", "€7"],
}


def profile(**changes: list[str]) -> FileProfile:
    columns = {**COLUMNS, **changes}
    rows = [dict(zip(columns, cells, strict=True)) for cells in zip(*columns.values(), strict=True)]
    return profile_table(list(columns), rows)


def recipe(**mappings: Any) -> Recipe:
    """Fields are unmapped with high confidence unless given."""
    defaults: dict[str, Any] = {
        "email": mapping("email", Copy(source="Mail")),
        "first_name": mapping("first_name", SplitName(source="Person", part="first")),
    }
    chosen = {**defaults, **mappings}
    fields = [chosen.get(name) or mapping(name) for name in CONTACT.names]
    return make_recipe(fields, COLUMNS)


def ask(chosen: Recipe, file: FileProfile | None = None, **options: Any) -> list[Question]:
    return find_questions(file or profile(), chosen, options.pop("errors", {}), **options)


def only(questions: list[Question]) -> Question:
    assert len(questions) == 1, questions
    return questions[0]


def values(question: Question) -> list[str]:
    return [option["value"] for option in question.payload["options"]]


def test_a_sure_mapping_asks_nothing() -> None:
    assert ask(recipe()) == []


class TestReasons:
    def test_a_required_field_without_a_column(self) -> None:
        question = only(ask(recipe(email=mapping("email"))))
        assert question.kind == "required_unmapped"
        # Only one column holds addresses, which is evidence enough to suggest it
        assert question.payload["preselected"] == "column:Mail"
        assert "leave_blank" not in values(question)

    def test_low_confidence(self) -> None:
        company = mapping("company", Copy(source="Firm"), confidence="low")
        question = only(ask(recipe(company=company)))
        assert question.kind == "choose_column"
        assert question.payload["preselected"] is None
        assert question.payload["options"][0] == {
            "value": "column:Firm", "label": "Firm", "samples": ["Acme", "Bolt"],
        }  # fmt: skip
        assert values(question)[-1] == "leave_blank"

    @pytest.mark.parametrize(("confidence", "asks"), [("medium", True), ("high", False)])
    def test_alternatives_count_unless_confidence_is_high(
        self, confidence: str, asks: bool
    ) -> None:
        company = mapping(
            "company", Copy(source="Firm"), confidence=confidence, alternatives=["Bank"]
        )
        questions = ask(recipe(company=company))
        assert bool(questions) == asks
        if asks:
            assert values(only(questions))[:2] == ["column:Firm", "column:Bank"]
            assert only(questions).payload["preselected"] == "column:Firm"

    def test_medium_confidence_without_alternatives_is_enough(self) -> None:
        assert (
            ask(recipe(company=mapping("company", Copy(source="Firm"), confidence="medium"))) == []
        )

    def test_a_header_that_clearly_names_another_column(self) -> None:
        file = profile(Company=["B2B", "B2C"])
        question = only(ask(recipe(company=mapping("company", Copy(source="Firm"))), file))
        assert question.kind == "choose_column"
        assert values(question)[:2] == ["column:Firm", "column:Company"]

    def test_an_ambiguous_date_order(self) -> None:
        when = mapping("signup_date", ParseDate(source="When", formats=["%d/%m/%Y"]))
        question = only(ask(recipe(signup_date=when)))
        assert question.kind == "date_order"
        assert question.payload["text"] == "Is 03/04/2025 3 April or March 4?"
        assert question.payload["preselected"] is None

    def test_low_confidence_in_a_date_asks_about_the_order_and_not_the_column(self) -> None:
        op = ParseDate(source="When", formats=["%d/%m/%Y"])
        when = mapping("signup_date", op, confidence="low")
        assert only(ask(recipe(signup_date=when))).kind == "date_order"

    def test_dates_that_prove_the_mapping_wrong(self) -> None:
        file = profile(When=["03/04/2025", "03/25/2025"])
        when = mapping("signup_date", ParseDate(source="When", formats=["%d/%m/%Y"]))
        question = only(ask(recipe(signup_date=when), file))
        assert (question.kind, question.payload["preselected"]) == ("date_order", "month_first")

    def test_dates_in_a_known_order(self) -> None:
        file = profile(When=["03/04/2025", "25/03/2025"])
        when = mapping("signup_date", ParseDate(source="When", formats=["%d/%m/%Y"]))
        assert ask(recipe(signup_date=when), file) == []

    def test_phones_without_a_country(self) -> None:
        op = ParsePhone(source="Line", default_region="US", region_source=None)
        question = only(ask(recipe(phone=mapping("phone", op))))
        assert (question.kind, question.payload["preselected"]) == ("phone_country", "region:US")
        assert question.payload["samples"] == ["202 555 0123"]

    def test_phones_that_need_no_question(self) -> None:
        op = ParsePhone(source="Line", default_region=None, region_source="country")
        assert ask(recipe(phone=mapping("phone", op))) == []
        op = ParsePhone(source="Line", default_region=None, region_source=None)
        file = profile(Line=["+1 202 555 0123", "0044 20 7946 0123"])
        assert ask(recipe(phone=mapping("phone", op)), file) == []

    def test_a_value_without_a_meaning(self) -> None:
        op = MapValues(source="State", pairs=[ValuePair(from_="won", to="customer")])
        question = only(ask(recipe(lifecycle_stage=mapping("lifecycle_stage", op))))
        assert (question.kind, question.payload["values"]) == ("value_meaning", ["Hmm"])
        assert values(question) == ["lead", "qualified", "customer", "churned"]

    @pytest.mark.parametrize(("failed", "asks"), [(2, False), (3, True)])
    def test_values_that_still_fail(self, failed: int, asks: bool) -> None:
        assert MAX_ERROR_RATE == 0.02
        errors = {"company": FieldErrors(100, {"too_long": failed}, ["zzz"])}
        company = mapping("company", Copy(source="Firm"))
        questions = ask(recipe(company=company), errors=errors)
        assert bool(questions) == asks
        if asks:
            assert only(questions).kind == "still_failing"
            assert only(questions).payload["samples"] == ["zzz"]
            assert values(only(questions))[0] == "keep"

    def test_two_currencies(self) -> None:
        op = ParseNumber(source="Fee", decimal=".", thousands=",")
        question = only(ask(recipe(contract_value=mapping("contract_value", op))))
        assert (question.kind, values(question)) == ("mixed_currency", ["plain", "leave_blank"])

    def test_generated_code(self) -> None:
        op = PythonCode(sources=["Firm"], code="def transform(values): ...")
        examples = {"company": [{"before": "Acme", "after": "ACME"}]}
        question = only(ask(recipe(company=mapping("company", op)), examples=examples))
        assert question.kind == "approve_code"
        assert question.payload["code"] == op.code
        assert question.payload["examples"] == examples["company"]
        # The approval is for this code, not for any code
        changed = PythonCode(sources=["Firm"], code="def transform(values): return None")
        again = ask(recipe(company=mapping("company", changed)), answered=[question.key])
        assert only(again).kind == "approve_code"


def test_required_fields_come_first_then_the_most_rows() -> None:
    chosen = recipe(
        company=mapping("company", Copy(source="Firm"), confidence="low"),
        job_title=mapping("job_title", Copy(source="Bank"), confidence="low"),
        first_name=mapping("first_name", Copy(source="Person"), confidence="low"),
    )
    file = profile(Firm=["Acme", ""])
    assert [q.target for q in ask(chosen, file)] == ["first_name", "job_title", "company"]


def test_an_answered_question_does_not_come_back() -> None:
    chosen = recipe(company=mapping("company", Copy(source="Firm"), confidence="low"))
    question = only(ask(chosen))
    assert ask(chosen, answered=[question.key]) == []


class TestReuse:
    """A person accepted the recipe already, so only what is new gets a question."""

    def test_doubts_from_the_first_time_are_settled(self) -> None:
        chosen = recipe(
            company=mapping("company", Copy(source="Firm"), confidence="low"),
            signup_date=mapping("signup_date", ParseDate(source="When", formats=["%d/%m/%Y"])),
            job_title=mapping("job_title", PythonCode(sources=["Bank"], code="...")),
        )
        assert ask(chosen, baseline={}) == []

    def test_errors_are_compared_with_the_saved_rate(self) -> None:
        errors = {"company": FieldErrors(100, {"too_long": 6}, [])}
        chosen = recipe(company=mapping("company", Copy(source="Firm")))
        assert ask(chosen, errors=errors, baseline={"company": 0.05}) == []
        question = only(ask(chosen, errors=errors, baseline={"company": 0.03}))
        assert (question.kind, question.target) == ("still_failing", "company")

    def test_new_values_and_contradicting_dates(self) -> None:
        file = profile(When=["03/04/2025", "03/25/2025"])
        chosen = recipe(
            lifecycle_stage=mapping("lifecycle_stage", MapValues(source="State", pairs=[])),
            signup_date=mapping("signup_date", ParseDate(source="When", formats=["%d/%m/%Y"])),
        )
        kinds = {q.target: q.kind for q in ask(chosen, file, baseline={})}
        assert kinds == {"lifecycle_stage": "value_meaning", "signup_date": "date_order"}


class TestAnswers:
    def change(self, chosen: Recipe, target: str, value: Any, kind: str = "x") -> Any:
        changed = apply_answer(chosen, profile(), kind, target, value).get(target)
        assert (changed.confidence, changed.alternatives) == ("high", [])
        return changed.op

    def test_a_different_column_is_read_the_usual_way(self) -> None:
        chosen = recipe(company=mapping("company", Copy(source="Firm")))
        assert self.change(chosen, "company", "column:Bank") == Copy(source="Bank")

    def test_the_same_column_keeps_its_operation(self) -> None:
        op = ParseDate(source="When", formats=["%d/%m/%Y"])
        chosen = recipe(signup_date=mapping("signup_date", op, confidence="low"))
        assert self.change(chosen, "signup_date", "column:When") == op

    def test_a_column_of_full_names_is_split(self) -> None:
        chosen = recipe()
        op = self.change(chosen, "last_name", "column:Person")
        assert op == SplitName(source="Person", part="last")

    def test_leaving_a_field_empty(self) -> None:
        chosen = recipe(company=mapping("company", Copy(source="Firm")))
        assert self.change(chosen, "company", "leave_blank").kind == "unmapped"

    def test_the_date_order_swaps_only_numeric_formats(self) -> None:
        op = ParseDate(source="When", formats=["%m/%d/%Y", "%d/%m/%Y", "%Y-%m-%d", "%b %d, %Y"])
        chosen = recipe(signup_date=mapping("signup_date", op))
        changed = self.change(chosen, "signup_date", "day_first")
        assert changed.formats == ["%d/%m/%Y", "%Y-%m-%d", "%b %d, %Y"]

    def test_the_phone_country(self) -> None:
        op = ParsePhone(source="Line", default_region=None, region_source=None)
        chosen = recipe(phone=mapping("phone", op))
        assert self.change(chosen, "phone", "region:IN").default_region == "IN"
        assert self.change(chosen, "phone", "keep").default_region is None

    def test_meanings_are_added_to_the_known_ones(self) -> None:
        op = MapValues(source="State", pairs=[ValuePair(from_="won", to="customer")])
        chosen = recipe(lifecycle_stage=mapping("lifecycle_stage", op))
        changed = self.change(chosen, "lifecycle_stage", {"Hmm": None, "New": "lead"})
        assert [(p.from_, p.to) for p in changed.pairs] == [
            ("won", "customer"), ("Hmm", None), ("New", "lead"),
        ]  # fmt: skip


class TestAnswerChecks:
    def test_only_offered_choices(self) -> None:
        question = only(ask(recipe(email=mapping("email"))))
        check_answer(question.kind, "email", question.payload, "column:Mail")
        wrong: list[Any] = ["column:Nope", "leave_blank", {"a": "b"}, ""]
        for value in wrong:
            with pytest.raises(InvalidAnswer):
                check_answer(question.kind, "email", question.payload, value)

    def test_every_value_needs_a_fitting_meaning(self) -> None:
        payload = {"values": ["Hmm", "New"], "options": []}
        check_answer("value_meaning", "lifecycle_stage", payload, {"Hmm": None, "New": "lead"})
        wrong: list[Any] = ["lead", {"Hmm": "lead"}, {"Hmm": "hot", "New": "lead"}]
        for value in wrong:
            with pytest.raises(InvalidAnswer):
                check_answer("value_meaning", "lifecycle_stage", payload, value)


def test_giving_up_empties_optional_fields_and_stops_on_required_ones() -> None:
    chosen = recipe(
        email=mapping("email"),
        company=mapping("company", Copy(source="Firm"), confidence="low"),
    )
    emptied, warnings, blocked = give_up(chosen, ask(chosen))
    assert blocked
    assert emptied.get("company").op.kind == "unmapped"
    assert [w["target"] for w in warnings] == ["email", "company"]
    # Rows that fail can be fixed one by one, so they are no reason to empty a field
    errors = {"company": FieldErrors(10, {"too_long": 9}, [])}
    chosen = recipe(company=mapping("company", Copy(source="Firm")))
    assert give_up(chosen, ask(chosen, errors=errors)) == (chosen, [], False)
