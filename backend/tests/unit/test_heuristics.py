from datetime import date

import pytest

from rowbridge.core.apply import clean_rows
from rowbridge.core.heuristics import (
    best_column,
    date_formats,
    find_country,
    find_stage,
    match_by_name,
    normal_header,
    number_style,
    swap_order,
)
from rowbridge.core.profile import profile_column, profile_table


def test_a_plain_file_needs_no_model() -> None:
    headers = ["Email Address", "Full Name", "Phone", "Company", "Status", "Country", "Created At",
               "Deal Value", "Notes"]  # fmt: skip
    rows = [
        dict(zip(headers, cells, strict=True))
        for cells in [
            ["Ana@example.com", "Ana Diaz", "(202) 555-0123", "Acme", "Won", "United States",
             "2025-03-14", "$1,200.50", "x"],
            ["bo@example.com", "Bo Li", "020 7946 0123", "Bolt", "new", "UK", "2025-04-01", "$7",
             ""],
        ]
    ]  # fmt: skip
    recipe = match_by_name(profile_table(headers, rows))
    first, second = clean_rows(recipe, rows, date(2026, 12, 27))
    assert (first.errors, second.errors) == ({}, {})
    assert first.clean == {
        "email": "ana@example.com",
        "first_name": "Ana",
        "last_name": "Diaz",
        "phone": "+12025550123",
        "company": "Acme",
        "job_title": None,
        "lifecycle_stage": "customer",
        "country": "US",
        "signup_date": "2025-03-14",
        "contract_value": "1200.50",
    }
    assert second.clean["phone"] == "+442079460123"
    assert all(mapping.confidence == "low" for mapping in recipe.fields)


def test_unknown_headers_stay_unmapped() -> None:
    recipe = match_by_name(profile_table(["Zqx"], [{"Zqx": "1"}]))
    assert all(mapping.op.kind == "unmapped" for mapping in recipe.fields)


def test_header_forms() -> None:
    assert normal_header("contactEmail_2") == "contact email 2"
    assert best_column("email", ["Phone", "E-Mail"]) == ("E-Mail", 100)
    assert best_column("email", []) is None


@pytest.mark.parametrize(
    ("value", "code"),
    [("in", "IN"), ("India", "IN"), ("Deutschland", "DE"), ("U.K.", "GB"), ("Narnia", None)],
)
def test_countries(value: str, code: str | None) -> None:
    assert find_country(value) == code


def test_stages() -> None:
    assert find_stage("Closed-Won") == "customer"
    assert find_stage("hmm") is None


def test_date_formats_keep_one_order() -> None:
    column = profile_column("d", 1, ["03/04/2025", "03/05/2025", "2025-01-02"])
    assert date_formats(column, "day_first") == ["%d/%m/%Y", "%Y-%m-%d"]
    assert date_formats(column, "month_first") == ["%m/%d/%Y", "%Y-%m-%d"]
    assert date_formats(profile_column("d", 1, ["soon"])) == ["%Y-%m-%d"]
    assert swap_order("%d/%m/%Y") == "%m/%d/%Y"


@pytest.mark.parametrize(
    ("values", "style"),
    [
        (["1,234.50", "3"], (".", ",")),
        (["1.234,50", "3"], (",", ".")),
        (["1.234", "2.500"], (",", ".")),
        (["1 234,50"], (",", " ")),
        (["1'234.50"], (".", "'")),
    ],
)
def test_number_styles(values: list[str], style: tuple[str, str]) -> None:
    assert number_style(profile_column("n", 1, values)) == style
