"""Name matching: a mapping made only from headers and default parsing, with no model.

It is the baseline in the evaluation, the fallback when the model cannot be used, and a second
opinion for the policy.
"""

import re
from collections.abc import Iterable, Sequence
from functools import cache

from rapidfuzz import fuzz

from rowbridge.core.ops import parse_number
from rowbridge.core.profile import ColumnProfile, FileProfile
from rowbridge.core.recipe import (
    Copy,
    FieldMapping,
    MapValues,
    Op,
    ParseDate,
    ParseNumber,
    ParsePhone,
    Recipe,
    SplitName,
    Unmapped,
    ValuePair,
    make_recipe,
    normal_key,
)
from rowbridge.core.schema import CONTACT, COUNTRY_CODES, COUNTRY_NAMES, Kind

MATCH_SCORE = 85
STRONG_SCORE = 90
FULL_NAME = "full_name"

# English wording and abbreviations, German and Spanish. Tuned on the dev cases only
SYNONYMS: dict[str, tuple[str, ...]] = {
    "email": ("email", "e mail", "email address", "mail", "contact email", "work email", "eml",
              "primary email", "e mail addr", "e mail adresse", "correo electrónico", "correo"),
    "first_name": ("first name", "firstname", "given name", "forename", "fname", "f name", "first",
                   "vorname", "nombre"),
    "last_name": ("last name", "lastname", "surname", "family name", "lname", "l name", "last",
                  "nachname", "apellido", "apellidos"),
    FULL_NAME: ("name", "full name", "contact name", "contact", "customer name", "person", "nm",
                "ansprechpartner", "nombre completo"),
    "phone": ("phone", "phone number", "telephone", "tel", "tel no", "mobile", "cell", "ph",
              "mobile number", "direct line", "telefon", "teléfono"),
    "company": ("company", "company name", "organization", "organisation", "account", "org",
                "account name", "employer", "firma", "empresa"),
    "job_title": ("job title", "title", "position", "role", "job", "job role", "pos", "funktion",
                  "cargo"),
    "lifecycle_stage": ("lifecycle stage", "stage", "status", "lead status", "customer status",
                        "pipeline stage", "customer type", "stg", "estado"),
    "country": ("country", "country code", "nation", "country name", "location", "ctry", "land",
                "país"),
    "signup_date": ("signup date", "sign up date", "created", "created at", "joined", "joined on",
                    "registration date", "registered", "date added", "customer since", "reg dt",
                    "angelegt am", "fecha de alta"),
    "contract_value": ("contract value", "value", "deal value", "amount", "deal size", "revenue",
                       "arr", "acv", "annual contract value", "contract amount", "amt",
                       "vertragswert", "importe"),
}  # fmt: skip

STAGE_WORDS: dict[str, tuple[str, ...]] = {
    "lead": ("lead", "new", "new lead", "prospect", "subscriber", "cold", "cold lead"),
    "qualified": ("qualified", "sql", "mql", "qualified lead", "opportunity", "sales qualified"),
    "customer": ("customer", "client", "active", "active customer", "won", "closed won", "paying"),
    "churned": (
        "churned",
        "lost",
        "former",
        "former customer",
        "cancelled",
        "canceled",
        "inactive",
    ),
}
COUNTRY_ALIASES = {
    "usa": "US", "u.s.": "US", "u.s.a.": "US", "america": "US", "united states of america": "US",
    "uk": "GB", "u.k.": "GB", "great britain": "GB", "england": "GB", "scotland": "GB",
    "wales": "GB", "uae": "AE", "holland": "NL", "the netherlands": "NL", "korea": "KR",
}  # fmt: skip


def normal_header(header: str) -> str:
    """`contactEmail_2` becomes `contact email 2`."""
    spaced = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", header)
    return " ".join(re.sub(r"[\W_]+", " ", spaced).lower().split())


def header_score(field: str, header: str) -> float:
    name = normal_header(header)
    return max(fuzz.token_sort_ratio(name, synonym) for synonym in SYNONYMS[field])


def best_column(field: str, headers: Iterable[str]) -> tuple[str, float] | None:
    """The header that fits a field best. Names also look at full-name columns."""
    scores = [(header, header_score(field, header)) for header in headers]
    return max(scores, key=lambda item: item[1], default=None)


def match_headers(headers: Sequence[str]) -> dict[str, str]:
    """Pairs fields with columns, best score first, each column used once."""
    scored = sorted(
        ((header_score(field, header), field, header) for field in SYNONYMS for header in headers),
        key=lambda item: -item[0],
    )
    pairs: dict[str, str] = {}
    for score, field, header in scored:
        if score >= MATCH_SCORE and field not in pairs and header not in pairs.values():
            pairs[field] = header
    return pairs


def match_by_name(profile: FileProfile) -> Recipe:
    pairs = match_headers(profile.names)
    mappings = []
    for field in CONTACT.fields:
        header = pairs.get(field.name)
        op: Op = Unmapped()
        if header is not None:
            op = default_op(field.name, profile.column(header), profile, pairs)
        elif field.name in {"first_name", "last_name"} and FULL_NAME in pairs:
            header = pairs[FULL_NAME]
            op = SplitName(source=header, part="first" if field.name == "first_name" else "last")
        evidence = f'The header "{header}" matches by name.' if header else "No header matches."
        mappings.append(
            FieldMapping(
                target=field.name, op=op, confidence="low", evidence=evidence, alternatives=[]
            )
        )
    return make_recipe(mappings, profile.names)


def default_op(
    target: str, column: ColumnProfile, profile: FileProfile, pairs: dict[str, str] | None = None
) -> Op:
    """The usual way to read a column for a field, judged from its values."""
    source = column.name
    match CONTACT.field(target).kind:
        case Kind.DATE:
            return ParseDate(source=source, formats=date_formats(column))
        case Kind.MONEY:
            decimal, thousands = number_style(column)
            return ParseNumber(source=source, decimal=decimal, thousands=thousands)
        case Kind.PHONE:
            pairs = match_headers(profile.names) if pairs is None else pairs
            return ParsePhone(
                source=source,
                default_region=None,
                region_source="country" if "country" in pairs else None,
            )
        case Kind.STAGE | Kind.COUNTRY as kind:
            look_up = find_stage if kind is Kind.STAGE else find_country
            values = column.distinct_values or column.samples
            pairs_found = [
                ValuePair(from_=value, to=found)
                for value in dict.fromkeys(normal_key(value) for value in values)
                if (found := look_up(value))
            ]
            return MapValues(source=source, pairs=pairs_found)
        case _:
            return Copy(source=source)


def date_formats(column: ColumnProfile, order: str | None = None) -> list[str]:
    """Formats seen in the column, most common first, with one order for dates like 03/04/2025."""
    order = order or column.date_order
    unwanted = "%d" if order == "month_first" else "%m"
    if order in {None, "ambiguous"}:
        unwanted = "%d"  # Month first, only so that there is one reading. The policy asks
    formats = [
        date_format
        for date_format in sorted(column.date_shares, key=lambda f: -column.date_shares[f])
        if not (is_numeric_order(date_format) and date_format.startswith(unwanted))
    ]
    return formats or ["%Y-%m-%d"]


def is_numeric_order(date_format: str) -> bool:
    """True for formats such as %d/%m/%Y, whose day and month could be swapped."""
    return re.match(r"%[dm][/.-]%[dm][/.-]", date_format) is not None


def swap_order(date_format: str) -> str:
    return date_format.translate(str.maketrans("dm", "md"))


def number_style(column: ColumnProfile) -> tuple[str, str]:
    """The decimal and thousands signs that read most of the column's values."""
    values = column.distinct_values or column.samples
    styles = ((".", ","), (",", "."), (",", " "), (".", " "), (".", "'"))

    def readable(style: tuple[str, str]) -> int:
        results = (parse_number(value, *style).value for value in values)
        return sum(r is not None and len(r.partition(".")[2]) <= 2 for r in results)

    return max(styles, key=readable)


def find_stage(value: str) -> str | None:
    key = normal_header(value)
    return next((stage for stage, words in STAGE_WORDS.items() if key in words), None)


def find_country(value: str) -> str | None:
    key = normal_key(value)
    if key.upper() in COUNTRY_CODES:
        return key.upper()
    return COUNTRY_ALIASES.get(key) or _country_by_name().get(key)


@cache
def _country_by_name() -> dict[str, str]:
    """Every country name the phone data has, without names that two countries share."""
    codes: dict[str, set[str]] = {}
    for code, names in COUNTRY_NAMES.items():
        for name in names.values():
            codes.setdefault(normal_key(name), set()).add(code)
    return {name: next(iter(found)) for name, found in codes.items() if len(found) == 1}
