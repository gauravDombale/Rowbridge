from typing import Any

import pytest
from pydantic import ValidationError

from rowbridge.core.recipe import (
    Concat,
    Copy,
    FieldMapping,
    MapValues,
    Op,
    ParseDate,
    ParseNumber,
    ParsePhone,
    PythonCode,
    SplitPart,
    Unmapped,
    ValuePair,
    fingerprint,
    make_recipe,
)
from rowbridge.core.schema import CONTACT


def mapping(target: str, op: Op | None = None, **changes: Any) -> FieldMapping:
    values: dict[str, Any] = {"confidence": "high", "evidence": "", "alternatives": [], **changes}
    return FieldMapping(target=target, op=op or Unmapped(), **values)


def with_op(target: str, op: Op) -> list[FieldMapping]:
    return [mapping(name, op if name == target else None) for name in CONTACT.names]


def test_fields_come_back_in_schema_order() -> None:
    recipe = make_recipe(reversed(with_op("email", Copy(source="a"))), ["a"])
    assert [field.target for field in recipe.fields] == list(CONTACT.names)
    assert recipe.get("email").sources == ["a"]


@pytest.mark.parametrize(
    "fields",
    [
        [mapping("email")],
        [*with_op("email", Unmapped()), mapping("email")],
        [mapping("nickname" if name == "company" else name) for name in CONTACT.names],
    ],
)
def test_exactly_one_mapping_for_each_field(fields: list[FieldMapping]) -> None:
    with pytest.raises(ValidationError, match="exactly one mapping"):
        make_recipe(fields, [])


@pytest.mark.parametrize(
    ("target", "op", "message"),
    [
        ("email", Copy(source="zzz"), "no such column"),
        ("company", Concat(sources=[], separator=" "), "sources"),
        ("company", Concat(sources=["a"] * 6, separator=" "), "sources"),
        ("company", SplitPart(source="a", separator="", index=0), "separator"),
        ("company", SplitPart(source="a", separator="-", index=99), "index"),
        ("company", ParseDate(source="a", formats=["%Y-%m-%d"]), "only fits a date"),
        ("signup_date", ParseDate(source="a", formats=[]), "date formats"),
        ("signup_date", ParseDate(source="a", formats=["%c"]), "unsupported date format"),
        ("signup_date", ParseDate(source="a", formats=["%d/%m"]), "one day, one month"),
        ("signup_date", ParseDate(source="a", formats=["%d/%m/%y/%Y"]), "one day, one month"),
        ("signup_date", ParseDate(source="a", formats=["%d %b %m %Y"]), "one month"),
        ("company", ParseNumber(source="a", decimal=".", thousands=","), "only fits a number"),
        ("contract_value", ParseNumber(source="a", decimal=".", thousands="."), "thousands"),
        ("contract_value", ParseNumber(source="a", decimal=".", thousands="x"), "thousands"),
        ("email", ParsePhone(source="a", default_region=None, region_source=None), "only fits"),
        ("phone", ParsePhone(source="a", default_region="ZZ", region_source=None), "region"),
        ("country", MapValues(source="a", pairs=[ValuePair(from_="x", to=None)] * 201), "too many"),
        (
            "country",
            MapValues(source="a", pairs=[ValuePair(from_=v, to="IN") for v in ("In", " in")]),
            "mapped twice",
        ),
        ("company", PythonCode(sources=["a"], code="x" * 4001), "too long"),
    ],
)
def test_unusable_operations_are_refused(target: str, op: Op, message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        make_recipe(with_op(target, op), ["a"])


def test_alternatives_that_do_not_exist_are_dropped() -> None:
    fields = with_op("email", Copy(source="a"))
    fields[0].alternatives = ["b", "zzz", "a", "b"]
    assert make_recipe(fields, ["a", "b"]).get("email").alternatives == ["b"]


def test_value_pairs_use_the_word_from_in_json() -> None:
    assert ValuePair(from_="Won", to="customer").model_dump() == {"from": "Won", "to": "customer"}


def test_fingerprint_ignores_order_case_and_spaces() -> None:
    assert fingerprint(["Email ", "Name"]) == fingerprint(["name", "EMAIL"])
    assert fingerprint(["Email", "Name"]) != fingerprint(["Email", "Name", "Phone"])
    assert fingerprint(["a", "b,c"]) != fingerprint(["a,b", "c"])
