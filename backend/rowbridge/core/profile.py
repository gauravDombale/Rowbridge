"""Describes each column of a file in a few numbers and samples, for the agent and the policy."""

import re
from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Literal

from pydantic import BaseModel

from rowbridge.core.ops import try_date
from rowbridge.core.schema import is_blank

MAX_SAMPLES = 12
MAX_SAMPLE_CHARS = 80
MAX_DISTINCT_LISTED = 50

DATE_FORMATS = (
    "%Y-%m-%d",
    "%Y/%m/%d",
    "%Y%m%d",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%dT%H:%M:%SZ",
    "%d/%m/%Y",
    "%m/%d/%Y",
    "%d-%m-%Y",
    "%m-%d-%Y",
    "%d.%m.%Y",
    "%m.%d.%Y",
    "%d/%m/%y",
    "%m/%d/%y",
    "%d %b %Y",
    "%d %B %Y",
    "%d-%b-%Y",
    "%d-%b-%y",
    "%b %d, %Y",
    "%B %d, %Y",
    "%b %d %Y",
)

type DateOrder = Literal["day_first", "month_first", "ambiguous"]

_EMAIL = re.compile(r"[^@\s,;]+@[^@\s,;]+\.[^@\s,;]+")
_PHONE = re.compile(r"\+?[0-9 ()./-]{7,20}")
_NUMBER = re.compile(r"-?[0-9]([0-9., '\u00a0\u202f\u2019]*[0-9])?")
_NUMERIC_DATE = re.compile(r"([0-9]{1,2})([/.-])([0-9]{1,2})\2([0-9]{4}|[0-9]{2})")
_CURRENCY = re.compile(r"[$€£¥₹₩₽₺₫₪฿]|\b(?:USD|EUR|GBP|INR|JPY|AUD|CAD|CHF|CNY)\b", re.IGNORECASE)
_SIGN_OF_CODE = {"USD": "$", "EUR": "€", "GBP": "£", "INR": "₹", "JPY": "¥"}


class ColumnProfile(BaseModel):
    name: str
    position: int
    blank_share: float
    distinct_count: int
    samples: list[str]
    distinct_values: list[str] | None
    email_share: float
    phone_share: float
    number_share: float
    date_shares: dict[str, float]
    date_order: DateOrder | None
    currency_signs: list[str]


class FileProfile(BaseModel):
    row_count: int
    columns: list[ColumnProfile]

    def column(self, name: str) -> ColumnProfile:
        return next(column for column in self.columns if column.name == name)

    @property
    def names(self) -> list[str]:
        return [column.name for column in self.columns]


def profile_table(headers: Sequence[str], rows: Sequence[Mapping[str, str]]) -> FileProfile:
    columns = [
        profile_column(header, position, [row[header] for row in rows])
        for position, header in enumerate(headers, start=1)
    ]
    return FileProfile(row_count=len(rows), columns=columns)


def profile_column(name: str, position: int, cells: Sequence[str]) -> ColumnProfile:
    values = [cell.strip() for cell in cells if not is_blank(cell)]
    distinct = list(dict.fromkeys(values))

    def share(count: int) -> float:
        return round(count / len(values), 4) if values else 0.0

    dates = Counter(f for value in values for f in matching_formats(value))
    signs = {_currency_sign(match) for value in values for match in _CURRENCY.findall(value)}
    return ColumnProfile(
        name=name,
        position=position,
        blank_share=round(1 - len(values) / len(cells), 4) if cells else 0.0,
        distinct_count=len(distinct),
        samples=varied_samples(distinct),
        distinct_values=[_cut(value) for value in distinct]
        if len(distinct) <= MAX_DISTINCT_LISTED
        else None,
        email_share=share(sum(_EMAIL.fullmatch(value) is not None for value in values)),
        phone_share=share(sum(_looks_like_phone(value) for value in values)),
        number_share=share(sum(_looks_like_number(value) for value in values)),
        date_shares={f: share(dates[f]) for f in DATE_FORMATS if dates[f]},
        date_order=find_date_order(values),
        currency_signs=sorted(signs),
    )


def varied_samples(distinct: Sequence[str], limit: int = MAX_SAMPLES) -> list[str]:
    """Picks values of different shapes first, such as `999-9999` and `+99 99`."""
    by_shape: dict[str, list[str]] = {}
    for value in distinct:
        by_shape.setdefault(_shape(value), []).append(value)
    groups = list(by_shape.values())
    picked: list[str] = []
    for turn in range(limit):
        for group in groups:
            if turn < len(group) and len(picked) < limit:
                picked.append(_cut(group[turn]))
    return picked


def find_date_order(values: Sequence[str]) -> DateOrder | None:
    """Which part comes first in dates like 03/04/2025. None when there are no such dates.

    Values that prove both orders leave the rest unclear, so that is ambiguous too.
    """
    day_first = month_first = unclear = False
    for value in values:
        if not (match := _NUMERIC_DATE.fullmatch(value.split(" ")[0])):
            continue
        first, second = int(match[1]), int(match[3])
        if first > 12 >= second > 0:
            day_first = True
        elif second > 12 >= first > 0:
            month_first = True
        elif first != second:
            unclear = True
    if day_first and month_first:
        return "ambiguous"
    if day_first or month_first:
        return "day_first" if day_first else "month_first"
    return "ambiguous" if unclear else None


def _currency_sign(match: str) -> str:
    return _SIGN_OF_CODE.get(match.upper(), match.upper())


def _looks_like_phone(value: str) -> bool:
    digits = sum(c.isdigit() for c in value)
    return 7 <= digits <= 15 and _PHONE.fullmatch(value) is not None and not matching_formats(value)


def matching_formats(value: str) -> list[str]:
    """The known date formats that read a value. The patterns are only there for speed."""
    if len(value) > 24 or not any(c.isdigit() for c in value):
        return []
    return [f for f, pattern in _DATE_PATTERNS if pattern.fullmatch(value) and try_date(value, f)]


def _date_pattern(date_format: str) -> re.Pattern[str]:
    parts = {"%Y": "[0-9]{4}", "%b": "[A-Za-z]{3}", "%B": "[A-Za-z]{3,9}"}
    pattern = re.sub(r"%.", lambda m: parts.get(m[0], "[0-9]{1,2}"), date_format)
    return re.compile(pattern.replace(".", r"\."))


_DATE_PATTERNS = [(date_format, _date_pattern(date_format)) for date_format in DATE_FORMATS]


def _looks_like_number(value: str) -> bool:
    return _NUMBER.fullmatch(_CURRENCY.sub("", value).strip()) is not None


def _shape(value: str) -> str:
    return re.sub(r"([9Aa])\1+", r"\1", re.sub(r"[^\W\d_]", "a", re.sub(r"\d", "9", value)))[:40]


def _cut(value: str) -> str:
    return value[:MAX_SAMPLE_CHARS]
