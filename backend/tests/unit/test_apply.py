from datetime import date

import pytest

from rowbridge.core.apply import clean_rows, count_errors, spread_sample
from rowbridge.core.recipe import (
    Copy,
    MapValues,
    ParsePhone,
    PythonCode,
    Recipe,
    ValuePair,
    make_recipe,
)
from rowbridge.core.schema import CONTACT
from rowbridge.core.validate import Outcome
from tests.unit.test_recipe import mapping

TODAY = date(2026, 12, 27)
COLUMNS = ["mail", "name", "tel", "land"]


def recipe(**ops: object) -> Recipe:
    defaults: dict[str, object] = {"email": Copy(source="mail"), "first_name": Copy(source="name")}
    chosen = {**defaults, **ops}
    fields = [mapping(name, chosen.get(name)) for name in CONTACT.names]  # type: ignore[arg-type]
    return make_recipe(fields, COLUMNS)


def row(mail: str, name: str = "Ana", tel: str = "", land: str = "") -> dict[str, str]:
    return {"mail": mail, "name": name, "tel": tel, "land": land}


def test_later_rows_with_the_same_email_are_duplicates() -> None:
    rows = [row("a@example.com"), row("b@example.com"), row("A@Example.com"), row("a@example.com")]
    results = clean_rows(recipe(), rows, TODAY)
    assert [r.status for r in results] == ["ready", "ready", "duplicate", "duplicate"]
    assert [r.duplicate_of for r in results] == [None, None, 0, 0]


def test_a_missing_required_value_needs_a_fix() -> None:
    (result,) = clean_rows(recipe(), [row("a@example.com", name="n/a")], TODAY)
    assert (result.status, result.errors) == ("needs_fix", {"first_name": "required"})


def test_phone_uses_the_country_cleaned_from_the_same_row() -> None:
    chosen = recipe(
        phone=ParsePhone(source="tel", default_region=None, region_source="country"),
        country=MapValues(source="land", pairs=[ValuePair(from_="England", to="GB")]),
    )
    (result,) = clean_rows(chosen, [row("a@example.com", "Ana", "020 7946 0123", "england")], TODAY)
    assert result.clean["phone"] == "+442079460123"


def test_sandbox_results_are_checked_like_any_other_value() -> None:
    chosen = recipe(company=PythonCode(sources=["name"], code="..."))
    python = {"company": [Outcome("x" * 300), Outcome(error="ValueError")]}
    results = clean_rows(chosen, [row("a@example.com"), row("b@example.com")], TODAY, python)
    assert [r.errors["company"] for r in results] == ["too_long", "ValueError"]


def test_error_counts_leave_out_blank_cells() -> None:
    rows = [row("broken"), row(""), row("a@example.com"), row("broken")]
    report = count_errors(recipe(), rows, clean_rows(recipe(), rows, TODAY))
    assert report["email"].tried == 3
    assert report["email"].codes == {"invalid_email": 2}
    assert report["email"].failing_values == ["broken"]
    assert report["email"].rate == pytest.approx(2 / 3)
    assert "phone" not in report


def test_a_sample_reaches_from_the_first_row_to_the_last() -> None:
    sample = spread_sample(range(5000), 500)
    assert (len(set(sample)), sample[0], sample[-1]) == (500, 0, 4999)
    assert spread_sample([1, 2], 500) == [1, 2]
