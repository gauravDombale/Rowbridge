"""Says in plain words what an operation does and what an error code means."""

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
)
from rowbridge.core.schema import COUNTRY_NAMES

_DATE_WORDS = {
    "%d": "DD", "%m": "MM", "%Y": "YYYY", "%y": "YY", "%b": "Mon", "%B": "Month",
    "%H": "hh", "%I": "hh", "%M": "mm", "%S": "ss", "%p": "AM", "%f": "ffffff", "%a": "Day",
    "%A": "Day", "%%": "%",
}  # fmt: skip


def describe_op(op: Op) -> str:
    match op:
        case Unmapped():
            return "Left empty"
        case Copy():
            return "Copied"
        case Concat():
            return "Joined into one value"
        case SplitPart():
            place = "the last part" if op.index == -1 else f"part {op.index + 1}"
            return f'Split at "{op.separator}", taking {place}'
        case SplitName():
            return f"{op.part.capitalize()} name taken from the full name"
        case ParseDate():
            return f"Read as dates written {', '.join(map(describe_format, op.formats))}"
        case ParseNumber():
            return f'Read as numbers, with "{op.decimal}" before the decimals'
        case ParsePhone():
            if op.region_source == "country":
                return "Read as phone numbers of each row's country"
            region = country_name(op.default_region) if op.default_region else None
            return f"Read as phone numbers{f' from {region}' if region else ''}"
        case MapValues():
            return f"{len(op.pairs)} {'value' if len(op.pairs) == 1 else 'values'} translated"
        case PythonCode():
            return "Changed by generated code, run in the sandbox"


def describe_format(date_format: str) -> str:
    for directive, word in _DATE_WORDS.items():
        date_format = date_format.replace(directive, word)
    return date_format


def country_name(code: str) -> str:
    names = COUNTRY_NAMES[code]
    return names.get("en") or next(iter(names.values()))


ERRORS = {
    "required": "This field is needed",
    "invalid_email": "Not an email address",
    "control_characters": "Holds characters that cannot be shown",
    "too_long": "Too long",
    "no_country_code": "The country of this number is not known",
    "invalid_phone": "Not a phone number that can exist",
    "has_extension": "Leave out the extension",
    "invalid_date": "Not a date in the expected form",
    "date_out_of_range": "Before 1990 or in the future",
    "invalid_number": "Not a number in the expected form",
    "number_too_large": "Too large",
    "negative_number": "Below zero",
    "too_many_decimals": "More than two decimals",
    "unknown_stage": "Not one of the four stages",
    "unknown_country": "Not a country code",
    "unknown_value": "No meaning is known for this value",
    "missing_part": "The part to take is missing",
    "unclear_name": "First and last name cannot be told apart",
    "no_last_name": "There is no last name",
    "code_failed": "The generated code failed on this row",
    "code_refused": "The generated code was refused",
    "code_not_allowed": "Generated code is switched off",
    "bad_result": "The generated code gave no usable value",
}


def describe_error(code: str) -> str:
    return ERRORS[code]
