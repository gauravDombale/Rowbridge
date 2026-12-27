"""The recipe operations. Each is a pure function that returns a value, a null or an error code.

A value that does not fit is always an error. It is never guessed and never dropped.
"""

import re
import unicodedata
from collections.abc import Mapping
from datetime import date, datetime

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
    normal_key,
)
from rowbridge.core.schema import is_blank
from rowbridge.core.validate import NULL, Outcome, fail, parse_phone_number

TITLES = {"mr", "mrs", "ms", "miss", "mx", "dr", "prof", "sir", "herr", "frau", "sr", "sra"}
# Words that belong to the surname that follows them, as in "Ludwig van Beethoven"
SURNAME_PARTICLES = {
    "af", "al", "bin", "da", "das", "de", "del", "della", "den", "der", "di", "do", "dos", "du",
    "el", "ibn", "la", "le", "van", "von", "zu",
}  # fmt: skip
CURRENCY_CODES = (
    "USD", "EUR", "GBP", "INR", "JPY", "AUD", "CAD", "CHF", "CNY", "NZD", "SGD", "AED", "BRL",
    "MXN", "SEK", "NOK", "DKK", "PLN", "ZAR", "RS",
)  # fmt: skip
_CURRENCY_CODE = re.compile(rf"(?<![A-Z])({'|'.join(CURRENCY_CODES)})(?![A-Z])\.?", re.IGNORECASE)


def run_op(op: Op, row: Mapping[str, str], country: str | None = None) -> Outcome:
    """Runs one operation on one row. `country` is the row's own cleaned country, if it has one."""
    match op:
        case Unmapped():
            return NULL
        case Copy():
            return copy(row[op.source])
        case Concat():
            return concat([row[source] for source in op.sources], op.separator)
        case SplitPart():
            return split_part(row[op.source], op.separator, op.index)
        case SplitName():
            return split_name(row[op.source], op.part)
        case ParseDate():
            return parse_date(row[op.source], op.formats)
        case ParseNumber():
            return parse_number(row[op.source], op.decimal, op.thousands)
        case ParsePhone():
            region = (country if op.region_source == "country" else None) or op.default_region
            return parse_phone(row[op.source], region)
        case MapValues():
            pairs = {normal_key(pair.from_): pair.to for pair in op.pairs}
            return map_values(row[op.source], pairs)
        case PythonCode():
            raise TypeError("python runs in the sandbox, never here")


def copy(value: str) -> Outcome:
    return NULL if is_blank(value) else Outcome(value.strip())


def concat(values: list[str], separator: str) -> Outcome:
    parts = [value.strip() for value in values if not is_blank(value)]
    return Outcome(separator.join(parts)) if parts else NULL


def split_part(value: str, separator: str, index: int) -> Outcome:
    if is_blank(value):
        return NULL
    parts = [part.strip() for part in value.strip().split(separator)]
    try:
        return copy(parts[index])
    except IndexError:
        return fail("missing_part")


def split_name(value: str, part: str) -> Outcome:
    """Splits `Ana Diaz` or `Diaz, Ana`. The surname is the last word plus particles before it."""
    if is_blank(value):
        return NULL
    if value.count(",") > 1:
        return fail("unclear_name")
    if "," in value:
        last, first = (side.strip() for side in value.split(","))
        words = _without_titles(first.split())
        if not last or not words:
            return fail("unclear_name")
        return Outcome(" ".join(words) if part == "first" else " ".join(last.split()))

    words = _without_titles(value.split())
    if not words:
        return fail("unclear_name")
    if len(words) == 1:
        return Outcome(words[0]) if part == "first" else fail("no_last_name")
    start = len(words) - 1
    while start > 1 and words[start - 1].lower() in SURNAME_PARTICLES:
        start -= 1
    return Outcome(" ".join(words[:start] if part == "first" else words[start:]))


def _without_titles(words: list[str]) -> list[str]:
    while words and words[0].rstrip(".").lower() in TITLES:
        words = words[1:]
    return words


def parse_date(value: str, formats: list[str]) -> Outcome:
    if is_blank(value):
        return NULL
    text = " ".join(value.split())
    for date_format in formats:
        if (day := try_date(text, date_format)) is not None:
            return Outcome(day.isoformat())
    return fail("invalid_date")


def try_date(value: str, date_format: str) -> date | None:
    # strptime accepts "25" for %Y in some versions, and digits from any alphabet
    if not value.isascii() and any(c.isdigit() and not c.isascii() for c in value):
        return None
    try:
        day = datetime.strptime(value, date_format).date()
    except ValueError, OverflowError, re.error:
        return None
    return day if day.year >= 1000 else None


def parse_number(value: str, decimal: str, thousands: str) -> Outcome:
    """Reads a number written with the given separators. Grouping has to be regular.

    Groups of two are allowed before the last three digits, as in the Indian 12,34,567.00.
    """
    if is_blank(value):
        return NULL
    text = "".join(c for c in value if unicodedata.category(c) != "Sc")
    text = _CURRENCY_CODE.sub("", text).strip()
    text = re.sub(r"[\u00a0\u202f\u2009]", " ", text).replace("\u2019", "'").replace("\u2212", "-")
    sign = ""
    if text.startswith("-"):
        sign, text = "-", text[1:].strip()
    whole, point, fraction = text.partition(decimal)
    if point and not re.fullmatch(r"[0-9]+", fraction):
        return fail("invalid_number")
    if thousands and thousands in whole:
        if not re.fullmatch(rf"[0-9]{{1,3}}({re.escape(thousands)}[0-9]{{2,3}})*"
                            rf"{re.escape(thousands)}[0-9]{{3}}", whole):  # fmt: skip
            return fail("invalid_number")
        whole = whole.replace(thousands, "")
    if not re.fullmatch(r"[0-9]+", whole):
        return fail("invalid_number")
    return Outcome(f"{sign}{whole}{'.' if point else ''}{fraction}")


def parse_phone(value: str, region: str | None) -> Outcome:
    if is_blank(value):
        return NULL
    text = value.strip()
    if text.startswith("00"):
        text = "+" + text[2:]
    return parse_phone_number(text, region)


def map_values(value: str, pairs: Mapping[str, str | None]) -> Outcome:
    if is_blank(value):
        return NULL
    key = normal_key(value)
    return Outcome(pairs[key]) if key in pairs else fail("unknown_value")
