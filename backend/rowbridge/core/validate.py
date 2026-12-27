"""Checks that a value has the clean form of its target field."""

import re
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import NamedTuple

import phonenumbers
from email_validator import EmailNotValidError, validate_email

from rowbridge.core.schema import (
    CONTACT,
    COUNTRY_CODES,
    LIFECYCLE_STAGES,
    Kind,
    TargetField,
    is_blank,
)

MAX_TEXT_LENGTH = 255
EARLIEST_DATE = date(1990, 1, 1)
MAX_MONEY = Decimal("9999999999.99")

_ISO_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_PLAIN_NUMBER = re.compile(r"-?[0-9]+(\.[0-9]+)?")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


class Outcome(NamedTuple):
    """A clean value, a null, or an error code. Never a value together with an error."""

    value: str | None = None
    error: str | None = None


NULL = Outcome()


def fail(code: str) -> Outcome:
    return Outcome(error=code)


def check_value(field: TargetField, value: str | None, today: date) -> Outcome:
    """Turns an operation's result into the field's clean form, or says why it does not fit."""
    if value is None or is_blank(value):
        return NULL
    value = value.strip()
    match field.kind:
        case Kind.EMAIL:
            return _email(value)
        case Kind.TEXT:
            return _text(value)
        case Kind.PHONE:
            return _phone(value)
        case Kind.STAGE:
            stage = value.lower()
            return Outcome(stage) if stage in LIFECYCLE_STAGES else fail("unknown_stage")
        case Kind.COUNTRY:
            code = value.upper()
            return Outcome(code) if code in COUNTRY_CODES else fail("unknown_country")
        case Kind.DATE:
            return _date(value, today)
        case Kind.MONEY:
            return _money(value)


def check_row(
    values: dict[str, str | None], today: date
) -> tuple[dict[str, str | None], dict[str, str]]:
    """Checks a whole row, for example after a person edits it. Returns clean values and errors."""
    clean: dict[str, str | None] = {}
    errors: dict[str, str] = {}
    for field in CONTACT.fields:
        outcome = check_value(field, values.get(field.name), today)
        clean[field.name] = outcome.value
        if outcome.error:
            errors[field.name] = outcome.error
        elif field.required and outcome.value is None:
            errors[field.name] = "required"
    return clean, errors


def _email(value: str) -> Outcome:
    try:
        # Reserved names such as example.com are allowed, because the demo data uses them
        result = validate_email(value, check_deliverability=False, test_environment=True)
    except EmailNotValidError:
        return fail("invalid_email")
    return Outcome(result.normalized.lower())


def _text(value: str) -> Outcome:
    value = re.sub(r"\s+", " ", value)
    if _CONTROL.search(value):
        return fail("control_characters")
    return Outcome(value) if len(value) <= MAX_TEXT_LENGTH else fail("too_long")


def _phone(value: str) -> Outcome:
    if not value.startswith("+"):
        return fail("no_country_code")
    return parse_phone_number(value, None)


def parse_phone_number(value: str, region: str | None) -> Outcome:
    try:
        number = phonenumbers.parse(value, region)
    except phonenumbers.NumberParseException as problem:
        missing_code = problem.error_type == phonenumbers.NumberParseException.INVALID_COUNTRY_CODE
        return fail("no_country_code" if missing_code and region is None else "invalid_phone")
    if number.extension:
        return fail("has_extension")
    if not phonenumbers.is_valid_number(number):
        return fail("invalid_phone")
    return Outcome(phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.E164))


def _date(value: str, today: date) -> Outcome:
    if not _ISO_DATE.fullmatch(value):
        return fail("invalid_date")
    try:
        day = date.fromisoformat(value)
    except ValueError:
        return fail("invalid_date")
    if not EARLIEST_DATE <= day <= today:
        return fail("date_out_of_range")
    return Outcome(day.isoformat())


def _money(value: str) -> Outcome:
    if not _PLAIN_NUMBER.fullmatch(value):
        return fail("invalid_number")
    try:
        amount = Decimal(value)
        rounded = amount.quantize(Decimal("0.01"))
    except InvalidOperation:
        return fail("number_too_large")
    if amount < 0:
        return fail("negative_number")
    if amount > MAX_MONEY:
        return fail("number_too_large")
    # 1.234 is more likely a misread thousands separator than a real price
    return Outcome(str(rounded)) if rounded == amount else fail("too_many_decimals")
