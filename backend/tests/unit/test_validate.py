from datetime import date

import pytest

from rowbridge.core.schema import CONTACT, COUNTRY_CODES
from rowbridge.core.validate import Outcome, check_row, check_value

TODAY = date(2026, 12, 27)


@pytest.mark.parametrize(
    ("field", "value", "expected"),
    [
        ("email", " Ana@Example.COM ", Outcome("ana@example.com")),
        ("email", "ana@example", Outcome(error="invalid_email")),
        ("email", "a@example.com; b@example.com", Outcome(error="invalid_email")),
        ("first_name", " ana  maría ", Outcome("ana maría")),
        ("first_name", "N/A", Outcome()),
        ("company", "x" * 256, Outcome(error="too_long")),
        ("company", "a\x00b", Outcome(error="control_characters")),
        ("phone", "+12025550123", Outcome("+12025550123")),
        ("phone", "2025550123", Outcome(error="no_country_code")),
        ("phone", "+1202", Outcome(error="invalid_phone")),
        ("lifecycle_stage", "Lead", Outcome("lead")),
        ("lifecycle_stage", "hot", Outcome(error="unknown_stage")),
        ("country", "in", Outcome("IN")),
        ("country", "XX", Outcome(error="unknown_country")),
        ("country", "India", Outcome(error="unknown_country")),
        ("signup_date", "2025-03-04", Outcome("2025-03-04")),
        ("signup_date", "1990-01-01", Outcome("1990-01-01")),
        ("signup_date", "1989-12-31", Outcome(error="date_out_of_range")),
        ("signup_date", "2026-12-27", Outcome("2026-12-27")),
        ("signup_date", "2026-12-28", Outcome(error="date_out_of_range")),
        ("signup_date", "2025-02-30", Outcome(error="invalid_date")),
        ("signup_date", "03/04/2025", Outcome(error="invalid_date")),
        ("contract_value", "1200", Outcome("1200.00")),
        ("contract_value", "0", Outcome("0.00")),
        ("contract_value", "12.5", Outcome("12.50")),
        ("contract_value", "1.234", Outcome(error="too_many_decimals")),
        ("contract_value", "-1", Outcome(error="negative_number")),
        ("contract_value", "10000000000", Outcome(error="number_too_large")),
        ("contract_value", "9" * 60, Outcome(error="number_too_large")),
        ("contract_value", "1e5", Outcome(error="invalid_number")),
    ],
)
def test_clean_forms(field: str, value: str, expected: Outcome) -> None:
    assert check_value(CONTACT.field(field), value, TODAY) == expected


def test_a_row_reports_missing_required_fields() -> None:
    clean, errors = check_row({"email": "ana@example.com", "phone": "12"}, TODAY)
    assert clean["email"] == "ana@example.com"
    assert set(clean) == set(CONTACT.names)
    assert errors == {"first_name": "required", "phone": "no_country_code"}


def test_every_iso_country_is_known() -> None:
    assert len(COUNTRY_CODES) == 249
    assert {"IN", "US", "GB", "DE"} <= COUNTRY_CODES
