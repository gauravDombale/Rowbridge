"""Every operation gets a normal, a blank and a bad value. Property tests cover the rest."""

import re
from datetime import date
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from rowbridge.core.ops import run_op
from rowbridge.core.recipe import (
    Concat,
    Copy,
    MapValues,
    Op,
    ParseDate,
    ParseNumber,
    ParsePhone,
    PythonCode,
    SplitName,
    SplitPart,
    Unmapped,
    ValuePair,
)
from rowbridge.core.schema import BLANK_WORDS, CONTACT
from rowbridge.core.validate import Outcome, check_value

TODAY = date(2026, 12, 27)

US_NUMBER = ParseNumber(source="a", decimal=".", thousands=",")
EU_NUMBER = ParseNumber(source="a", decimal=",", thousands=".")
STAGES = MapValues(
    source="a", pairs=[ValuePair(from_="Won ", to="customer"), ValuePair(from_="?", to=None)]
)


def phone(default: str | None = None, from_country: bool = False) -> ParsePhone:
    return ParsePhone(
        source="a", default_region=default, region_source="country" if from_country else None
    )


@pytest.mark.parametrize(
    ("op", "cell", "expected"),
    [
        (Copy(source="a"), "  Ana ", "Ana"),
        (SplitPart(source="a", separator="/", index=0), "Acme / Sales", "Acme"),
        (SplitPart(source="a", separator="/", index=-1), "Acme / Sales", "Sales"),
        (SplitName(source="a", part="first"), "Ana Diaz", "Ana"),
        (SplitName(source="a", part="last"), "Ana Diaz", "Diaz"),
        (SplitName(source="a", part="first"), "Diaz, Ana", "Ana"),
        (SplitName(source="a", part="last"), "Diaz, Ana", "Diaz"),
        (SplitName(source="a", part="first"), "Dr. Ana Maria Diaz", "Ana Maria"),
        (SplitName(source="a", part="last"), "Ludwig van der Berg", "van der Berg"),
        (SplitName(source="a", part="first"), "Van Morrison", "Van"),
        (SplitName(source="a", part="first"), "Cher", "Cher"),
        (ParseDate(source="a", formats=["%d/%m/%Y"]), "03/04/2025", "2025-04-03"),
        (ParseDate(source="a", formats=["%m/%d/%Y"]), "03/04/2025", "2025-03-04"),
        (ParseDate(source="a", formats=["%Y-%m-%d", "%b %d, %Y"]), "Mar 4,  2025", "2025-03-04"),
        (US_NUMBER, "$1,234.50", "1234.50"),
        (US_NUMBER, "12,34,567", "1234567"),
        (US_NUMBER, "USD 1,200", "1200"),
        (US_NUMBER, "-5", "-5"),
        (EU_NUMBER, "1.234,50 €", "1234.50"),
        (ParseNumber(source="a", decimal=",", thousands=" "), "1\u202f234,5", "1234.5"),
        (phone(), "+1 (202) 555-0123", "+12025550123"),
        (phone(), "0044 20 7946 0123", "+442079460123"),
        (phone("US"), "202.555.0123", "+12025550123"),
        (phone("US"), "+44 20 7946 0123", "+442079460123"),
        (STAGES, " won", "customer"),
        (STAGES, "?", None),
    ],
)
def test_normal_values(op: Op, cell: str, expected: str | None) -> None:
    assert run_op(op, {"a": cell}) == Outcome(expected)


@pytest.mark.parametrize(
    ("op", "cell", "code"),
    [
        (SplitPart(source="a", separator="/", index=1), "Acme", "missing_part"),
        (SplitName(source="a", part="last"), "Cher", "no_last_name"),
        (SplitName(source="a", part="first"), "Diaz, Ana, Dr", "unclear_name"),
        (SplitName(source="a", part="first"), "Diaz,", "unclear_name"),
        (SplitName(source="a", part="first"), "Dr.", "unclear_name"),
        (ParseDate(source="a", formats=["%d/%m/%Y"]), "31/02/2025", "invalid_date"),
        (ParseDate(source="a", formats=["%d/%m/%Y"]), "soon", "invalid_date"),
        (US_NUMBER, "1.234,50", "invalid_number"),
        (US_NUMBER, "1,23", "invalid_number"),
        (US_NUMBER, "12k", "invalid_number"),
        (US_NUMBER, "(500)", "invalid_number"),
        (EU_NUMBER, "1.23", "invalid_number"),
        (phone(), "202 555 0123", "no_country_code"),
        (phone("US"), "555", "invalid_phone"),
        (phone("US"), "202-555-0123 ext. 9", "has_extension"),
        (phone("US"), "call me", "invalid_phone"),
        (STAGES, "maybe", "unknown_value"),
    ],
)
def test_bad_values_are_errors(op: Op, cell: str, code: str) -> None:
    assert run_op(op, {"a": cell}) == Outcome(error=code)


ALL_OPS: list[Op] = [
    Unmapped(),
    Copy(source="a"),
    Concat(sources=["a", "b"], separator=" "),
    SplitPart(source="a", separator=" ", index=-1),
    SplitName(source="a", part="first"),
    SplitName(source="a", part="last"),
    ParseDate(source="a", formats=["%d/%m/%Y", "%b %d, %Y", "%Y%m%d"]),
    US_NUMBER,
    EU_NUMBER,
    phone(),
    phone("IN"),
    phone(from_country=True),
    STAGES,
]


@pytest.mark.parametrize("op", ALL_OPS, ids=lambda op: op.kind)
@pytest.mark.parametrize("blank", [*sorted(BLANK_WORDS), " N/A ", "  "])
def test_blank_becomes_null(op: Op, blank: str) -> None:
    assert run_op(op, {"a": blank, "b": blank}) == Outcome()


def test_unmapped_is_always_null() -> None:
    assert run_op(Unmapped(), {"a": "x"}) == Outcome()


def test_concat_joins_only_the_filled_parts() -> None:
    op = Concat(sources=["a", "b", "c"], separator=" ")
    assert run_op(op, {"a": "Ana ", "b": "-", "c": "Diaz"}) == Outcome("Ana Diaz")


def test_the_rows_country_wins_over_the_default_region() -> None:
    op = ParsePhone(source="a", default_region="US", region_source="country")
    row = {"a": "020 7946 0123"}
    assert run_op(op, row, country="GB") == Outcome("+442079460123")
    assert run_op(op, row, country=None) == Outcome(error="invalid_phone")


def test_python_never_runs_here() -> None:
    with pytest.raises(TypeError, match="sandbox"):
        run_op(PythonCode(sources=["a"], code="def transform(v): return None"), {"a": "x"})


# Random text, plus text that looks nearly right, which finds more
near_values = st.one_of(
    st.text(max_size=60),
    st.from_regex(r"[+\-$€0-9 .,'/()]{0,20}", fullmatch=True),
    st.from_regex(r"[A-Za-z]{0,9}[, .]{0,2}[0-9]{0,4}", fullmatch=True),
)
directives = st.lists(
    st.sampled_from(["%d", "%m", "%Y", "%y", "%b", "%B", "/", "-", " ", ".", ","])
)


@given(cell=near_values, other=near_values, op=st.sampled_from(ALL_OPS))
def test_no_operation_raises_on_random_text(cell: str, other: str, op: Op) -> None:
    outcome = run_op(op, {"a": cell, "b": other})
    assert outcome.value is None or outcome.error is None


@given(cell=near_values, parts=directives)
def test_no_date_format_raises(cell: str, parts: list[str]) -> None:
    run_op(ParseDate(source="a", formats=["".join(parts)]), {"a": cell})


@given(cell=near_values, separator=st.text(min_size=1, max_size=3), index=st.integers(-10, 10))
def test_split_part_never_raises(cell: str, separator: str, index: int) -> None:
    run_op(SplitPart(source="a", separator=separator, index=index), {"a": cell})


@given(cell=near_values, field=st.sampled_from(CONTACT.fields))
def test_checks_never_raise_and_are_stable(cell: str, field: Any) -> None:
    outcome = check_value(field, cell, TODAY)
    assert outcome.value is None or outcome.error is None
    # Checking a clean value again changes nothing
    if outcome.value is not None:
        assert check_value(field, outcome.value, TODAY) == outcome


@given(amount=st.decimals(0, 9_999_999, places=2))
def test_formatted_numbers_come_back_exactly(amount: Any) -> None:
    text = f"{amount:,.2f}"
    assert run_op(US_NUMBER, {"a": text}).value == str(amount)
    european = text.translate(str.maketrans(",.", ".,"))
    assert run_op(EU_NUMBER, {"a": european}).value == str(amount)


@given(day=st.dates(date(1990, 1, 1), TODAY))
def test_formatted_dates_come_back_exactly(day: date) -> None:
    for date_format in ["%d/%m/%Y", "%Y-%m-%d", "%d %B %Y", "%b %d, %Y", "%d.%m.%Y"]:
        op = ParseDate(source="a", formats=[date_format])
        assert run_op(op, {"a": day.strftime(date_format)}).value == day.isoformat()


def test_iso_dates_only_contain_plain_digits() -> None:
    op = ParseDate(source="a", formats=["%Y-%m-%d"])
    assert run_op(op, {"a": "٢٠٢٥-٠٣-٠٤"}).error == "invalid_date"
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", run_op(op, {"a": "2025-3-4"}).value or "")
