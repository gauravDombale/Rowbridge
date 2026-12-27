"""Decides when to ask a person, what to ask, and what an answer changes. The model has no say."""

import hashlib
import re
from collections.abc import Collection, Mapping, Sequence
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel

from rowbridge.core.apply import FieldErrors
from rowbridge.core.describe import country_name
from rowbridge.core.heuristics import (
    FULL_NAME,
    STRONG_SCORE,
    best_column,
    default_op,
    header_score,
    is_numeric_order,
    swap_order,
)
from rowbridge.core.profile import ColumnProfile, FileProfile
from rowbridge.core.recipe import (
    FieldMapping,
    MapValues,
    Op,
    ParseDate,
    ParseNumber,
    ParsePhone,
    PythonCode,
    Recipe,
    SplitName,
    Unmapped,
    ValuePair,
    normal_key,
    op_sources,
)
from rowbridge.core.schema import CONTACT, COUNTRY_NAMES, LIFECYCLE_STAGES, Kind, is_blank
from rowbridge.core.validate import check_value

MAX_ERROR_RATE = 0.02
MAX_QUESTIONS = 5
MAX_ROUNDS = 2
MAX_VALUES_ASKED = 20

LEAVE_BLANK = "leave_blank"
KEEP = "keep"

type QuestionKind = Literal[
    "required_unmapped",
    "choose_column",
    "date_order",
    "phone_country",
    "value_meaning",
    "still_failing",
    "mixed_currency",
    "approve_code",
]
# Kinds that leave it open what the field should hold. The others leave bad rows to be fixed
UNCLEAR = {
    "required_unmapped",
    "choose_column",
    "date_order",
    "phone_country",
    "mixed_currency",
    "approve_code",
}


class Question(BaseModel):
    kind: QuestionKind
    target: str
    payload: dict[str, Any]
    rows_affected: int
    key: str
    """Identifies the question, so it is not asked twice."""


class InvalidAnswer(ValueError):
    """An answer that is not one of the choices. The message is safe to show."""


type Errors = Mapping[str, FieldErrors]
type Answer = str | dict[str, str | None]


def find_questions(
    profile: FileProfile,
    recipe: Recipe,
    errors: Errors,
    answered: Collection[str] = (),
    baseline: Mapping[str, float] | None = None,
    examples: Mapping[str, list[dict[str, str | None]]] | None = None,
) -> list[Question]:
    """At most one open question for each field, most important first.

    `baseline` holds the saved error rates when the recipe is reused. A person already accepted
    that recipe, so then only what differs in this file is asked about.
    """
    found = []
    for mapping in recipe.fields:
        checks = _reused_checks if baseline is not None else _new_checks
        for question in checks(profile, recipe, mapping, errors, baseline or {}, examples or {}):
            if question is not None and question.key not in answered:
                found.append(question)
                break
    required = {field.name for field in CONTACT.fields if field.required}
    return sorted(found, key=lambda q: (q.target not in required, -q.rows_affected))


def _new_checks(
    profile: FileProfile,
    recipe: Recipe,
    mapping: FieldMapping,
    errors: Errors,
    baseline: Mapping[str, float],
    examples: Mapping[str, list[dict[str, str | None]]],
) -> Sequence[Question | None]:
    return [
        _required_unmapped(profile, mapping),
        # A date order or a country that cannot be known also lowers the confidence. Then the
        # precise question helps more than asking for the column
        *(
            []
            if mapping.alternatives
            else [_date_order(profile, mapping), _phone(profile, mapping)]
        ),
        _unsure_column(profile, recipe, mapping),
        _date_order(profile, mapping),
        _phone(profile, mapping),
        _mixed_currency(profile, mapping),
        _approve_code(profile, mapping, examples),
        _value_meaning(profile, mapping, errors),
        _still_failing(profile, mapping, errors, MAX_ERROR_RATE),
    ]


def _reused_checks(
    profile: FileProfile,
    recipe: Recipe,
    mapping: FieldMapping,
    errors: Errors,
    baseline: Mapping[str, float],
    examples: Mapping[str, list[dict[str, str | None]]],
) -> Sequence[Question | None]:
    allowed = baseline.get(mapping.target, 0.0) + MAX_ERROR_RATE
    return [
        _contradicted_order(profile, mapping),
        _value_meaning(profile, mapping, errors),
        _still_failing(profile, mapping, errors, allowed),
    ]


# Each reason to ask


def _required_unmapped(profile: FileProfile, mapping: FieldMapping) -> Question | None:
    field = CONTACT.field(mapping.target)
    if not field.required or mapping.sources:
        return None
    preselected = None
    if field.kind is Kind.EMAIL:
        likely = [column.name for column in profile.columns if column.email_share >= 0.8]
        preselected = _column_value(likely[0]) if len(likely) == 1 else None
    return _question(
        "required_unmapped",
        mapping,
        text=f"Which column holds the {field.label.lower()}?",
        detail="Every contact needs one.",
        options=_column_options(profile, mapping),
        preselected=preselected,
        rows=profile.row_count,
    )


def _unsure_column(profile: FileProfile, recipe: Recipe, mapping: FieldMapping) -> Question | None:
    label = CONTACT.field(mapping.target).label.lower()
    named = _strong_name_match(profile, recipe, mapping)
    unsure = mapping.confidence == "low" or (mapping.alternatives and mapping.confidence != "high")
    if not unsure and named is None:
        return None
    current = _column_value(mapping.sources[0]) if len(mapping.sources) == 1 else None
    detail = mapping.evidence or None
    if named is not None:
        detail = f'The header "{named}" suggests another column than its values do.'
    options = _column_options(profile, mapping, first=named)
    if len(mapping.sources) > 1 or isinstance(mapping.op, PythonCode):
        options.insert(0, _option(KEEP, f"Use {' and '.join(mapping.sources)}"))
        current = KEEP
    if not CONTACT.field(mapping.target).required:
        options.append(_option(LEAVE_BLANK, "None of them. Leave it empty"))
    return _question(
        "choose_column",
        mapping,
        text=f"Which column is the {label}?",
        detail=detail,
        options=options,
        # With low confidence there is no evidence to point at one
        preselected=current if mapping.confidence != "low" else None,
        rows=_filled(profile, mapping.sources),
    )


def _strong_name_match(profile: FileProfile, recipe: Recipe, mapping: FieldMapping) -> str | None:
    """A column whose header fits clearly better than the one in use, unless it is taken."""
    match = best_column(mapping.target, profile.names)
    if match is None or match[1] < STRONG_SCORE or match[0] in mapping.sources:
        return None
    name, score = match
    if any(header_score(mapping.target, source) >= score for source in mapping.sources):
        return None
    taken = any(
        name in other.sources and other.confidence == "high"
        for other in recipe.fields
        if other.target != mapping.target
    )
    return None if taken else name


def _date_order(profile: FileProfile, mapping: FieldMapping) -> Question | None:
    if not isinstance(mapping.op, ParseDate):
        return None
    column = profile.column(mapping.op.source)
    if column.date_order != "ambiguous" or not any(map(is_numeric_order, mapping.op.formats)):
        return _contradicted_order(profile, mapping)
    return _order_question(mapping, column, None, "Nothing in the file shows which comes first.")


def _contradicted_order(profile: FileProfile, mapping: FieldMapping) -> Question | None:
    """The mapping reads day first, but the file holds a date that can only be month first."""
    if not isinstance(mapping.op, ParseDate):
        return None
    column = profile.column(mapping.op.source)
    wrong_start = {"day_first": "%m", "month_first": "%d"}.get(column.date_order or "")
    formats = [f for f in mapping.op.formats if is_numeric_order(f)]
    if wrong_start is None or not any(f.startswith(wrong_start) for f in formats):
        return None
    detail = "Some dates in this file only make sense in the order chosen below."
    return _order_question(mapping, column, column.date_order, detail)


def _order_question(
    mapping: FieldMapping, column: ColumnProfile, preselected: str | None, detail: str
) -> Question:
    example = _ambiguous_example(column) or "03/04/2025"
    first, second = (int(part) for part in re.split(r"[/.-]", example)[:2])
    months = [date(2000, month, 1).strftime("%B") for month in range(1, 13)]
    return _question(
        "date_order",
        mapping,
        text=f"Is {example} {first} {months[second - 1]} or {months[first - 1]} {second}?",
        detail=detail,
        options=[
            _option("day_first", f"{first} {months[second - 1]} (day first)"),
            _option("month_first", f"{months[first - 1]} {second} (month first)"),
        ],
        preselected=preselected,
        rows=column.distinct_count,
        samples=column.samples[:5],
    )


def _ambiguous_example(column: ColumnProfile) -> str | None:
    for value in column.distinct_values or column.samples:
        match = re.match(r"([0-9]{1,2})([/.-])([0-9]{1,2})\2[0-9]{2,4}", value)
        if match and match[1] != match[3] and max(int(match[1]), int(match[3])) <= 12:
            if min(int(match[1]), int(match[3])) > 0:
                return match[0]
    return None


def _phone(profile: FileProfile, mapping: FieldMapping) -> Question | None:
    op = mapping.op
    if not isinstance(op, ParsePhone) or op.region_source is not None:
        return None
    column = profile.column(op.source)
    local = [value for value in column.samples if not value.startswith(("+", "00"))]
    if not local:
        return None
    common = ["US", "IN", "GB", "DE", "FR", "ES", "CA", "AU"]
    first = [op.default_region] if op.default_region else []
    codes = dict.fromkeys([*first, *common, *sorted(COUNTRY_NAMES, key=country_name)])
    return _question(
        "phone_country",
        mapping,
        text="Which country are these phone numbers from?",
        detail="They have no country code, and no column says where each contact is.",
        options=[
            *(_option(f"region:{code}", country_name(code)) for code in codes),
            _option(KEEP, "Different countries. I will fix those rows"),
        ],
        preselected=f"region:{op.default_region}" if op.default_region else None,
        rows=_filled(profile, [op.source]),
        samples=local[:5],
    )


def _mixed_currency(profile: FileProfile, mapping: FieldMapping) -> Question | None:
    if not isinstance(mapping.op, ParseNumber):
        return None
    column = profile.column(mapping.op.source)
    if len(column.currency_signs) < 2:
        return None
    signs = " and ".join(column.currency_signs)
    return _question(
        "mixed_currency",
        mapping,
        text=f"These amounts use {signs}. Keep the plain numbers, or leave the field empty?",
        detail="Rowbridge does not convert currencies, so plain numbers would mix them.",
        options=[
            _option("plain", "Keep the plain numbers"),
            _option(LEAVE_BLANK, "Leave the field empty"),
        ],
        rows=_filled(profile, [mapping.op.source]),
        samples=column.samples[:5],
    )


def _approve_code(
    profile: FileProfile,
    mapping: FieldMapping,
    examples: Mapping[str, list[dict[str, str | None]]],
) -> Question | None:
    if not isinstance(mapping.op, PythonCode):
        return None
    digest = hashlib.sha256(mapping.op.code.encode()).hexdigest()[:12]
    return _question(
        "approve_code",
        mapping,
        text=f"Approve this code for the {CONTACT.field(mapping.target).label.lower()}?",
        detail="It was written for this file, and only ever runs in a sandbox with no network.",
        options=[
            _option("approve", "Approve the code"),
            _option(LEAVE_BLANK, "Leave the field empty"),
        ],
        rows=_filled(profile, mapping.op.sources),
        key_suffix=digest,
        code=mapping.op.code,
        examples=examples.get(mapping.target, [])[:5],
    )


def _value_meaning(profile: FileProfile, mapping: FieldMapping, errors: Errors) -> Question | None:
    if not isinstance(mapping.op, MapValues):
        return None
    known = {normal_key(pair.from_) for pair in mapping.op.pairs}
    report = errors.get(mapping.target)
    column = profile.column(mapping.op.source)
    seen = column.distinct_values or (report.failing_values if report else [])
    by_key = {normal_key(v): v for v in seen if not is_blank(v) and normal_key(v) not in known}
    values = list(by_key.values())[:MAX_VALUES_ASKED]
    if not values:
        return None
    field = CONTACT.field(mapping.target)
    if field.kind is Kind.STAGE:
        options = [_option(stage, stage.capitalize()) for stage in LIFECYCLE_STAGES]
    elif field.kind is Kind.COUNTRY:
        codes = sorted(COUNTRY_NAMES, key=country_name)
        options = [_option(code, country_name(code)) for code in codes]
    else:
        options = []
    count = "this value" if len(values) == 1 else "these values"
    return _question(
        "value_meaning",
        mapping,
        text=f"What does {count} mean for the {field.label.lower()}?",
        detail=None,
        options=options,
        rows=len(values),
        samples=values[:5],
        values=values,
        key_suffix=hashlib.sha256("\n".join(sorted(by_key)).encode()).hexdigest()[:12],
    )


def _still_failing(
    profile: FileProfile, mapping: FieldMapping, errors: Errors, allowed: float
) -> Question | None:
    report = errors.get(mapping.target)
    if report is None or report.rate <= allowed:
        return None
    label = CONTACT.field(mapping.target).label.lower()
    failed = sum(report.codes.values())
    options = [
        _option(KEEP, "Keep this column. I will fix those rows"),
        *_column_options(profile, mapping, include_current=False),
    ]
    if not CONTACT.field(mapping.target).required:
        options.append(_option(LEAVE_BLANK, "Leave the field empty"))
    return _question(
        "still_failing",
        mapping,
        text=f"{report.rate:.0%} of the {label} values do not fit. Keep this column?",
        detail=f'They come from "{" and ".join(mapping.sources)}".',
        options=options,
        rows=failed,
        samples=report.failing_values[:5],
    )


# Building blocks


def _question(
    kind: QuestionKind,
    mapping: FieldMapping,
    *,
    text: str,
    detail: str | None,
    options: list[dict[str, Any]],
    rows: int,
    preselected: str | None = None,
    samples: Sequence[str] = (),
    values: Sequence[str] = (),
    code: str | None = None,
    examples: Sequence[dict[str, str | None]] = (),
    key_suffix: str = "",
) -> Question:
    payload = {
        "text": text,
        "detail": detail,
        "options": options,
        "preselected": preselected,
        "samples": list(samples),
        "values": list(values),
        "code": code,
        "examples": list(examples),
    }
    key = f"{mapping.target}:{kind}:{key_suffix}"
    return Question(kind=kind, target=mapping.target, payload=payload, rows_affected=rows, key=key)


def _option(value: str, label: str, samples: Sequence[str] = ()) -> dict[str, Any]:
    return {"value": value, "label": label, "samples": list(samples)}


def _column_value(name: str) -> str:
    return f"column:{name}"


def _column_options(
    profile: FileProfile,
    mapping: FieldMapping,
    *,
    first: str | None = None,
    include_current: bool = True,
) -> list[dict[str, Any]]:
    """Every column with sample values, the likely ones first."""
    current = mapping.sources if len(mapping.sources) == 1 else []
    by_name = sorted(profile.names, key=lambda name: -header_score(mapping.target, name))
    likely = [*current, *([first] if first else []), *mapping.alternatives, *by_name]
    return [
        _option(_column_value(name), name, profile.column(name).samples[:3])
        for name in dict.fromkeys(likely)
        if include_current or name not in mapping.sources
    ]


def _filled(profile: FileProfile, sources: Sequence[str]) -> int:
    if not sources:
        return 0
    return max(round(profile.row_count * (1 - profile.column(s).blank_share)) for s in sources)


# Answers


def check_answer(kind: str, target: str, payload: Mapping[str, Any], value: Answer) -> None:
    """Refuses anything but the choices that were offered."""
    if kind != "value_meaning":
        if value not in [option["value"] for option in payload["options"]]:
            raise InvalidAnswer("Pick one of the choices.")
        return
    if not isinstance(value, dict) or set(value) != set(payload["values"]):
        raise InvalidAnswer("Give a meaning for each value.")
    field = CONTACT.field(target)
    for meaning in value.values():
        if meaning is not None and check_value(field, meaning, date.today()).value != meaning:
            raise InvalidAnswer(f'"{meaning}" does not fit {field.label.lower()}.')


def apply_answer(
    recipe: Recipe, profile: FileProfile, kind: str, target: str, value: Answer
) -> Recipe:
    """Turns an answer into a change of the recipe, with code and without the model."""
    mapping = recipe.get(target)
    op: Op = mapping.op
    if value == LEAVE_BLANK:
        op = Unmapped()
    elif isinstance(value, str) and value.startswith("column:"):
        name = value.removeprefix("column:")
        if mapping.sources != [name]:
            op = op_for_choice(target, name, profile, recipe)
    elif isinstance(op, ParseDate) and value in {"day_first", "month_first"}:
        op = ParseDate(source=op.source, formats=_ordered(op.formats, str(value)))
    elif isinstance(op, ParsePhone) and isinstance(value, str) and value.startswith("region:"):
        region = value.removeprefix("region:")
        op = ParsePhone(source=op.source, default_region=region, region_source=op.region_source)
    elif isinstance(op, MapValues) and isinstance(value, dict):
        added = [ValuePair(from_=text, to=meaning) for text, meaning in value.items()]
        op = MapValues(source=op.source, pairs=[*op.pairs, *added])
    evidence = "Chosen by a person."
    if op_sources(op) == mapping.sources:
        evidence = f"{mapping.evidence} Confirmed by a person.".strip()
    return recipe.replace(
        FieldMapping(
            target=target,
            op=op,
            confidence="high",
            evidence=evidence,
            alternatives=[],
        )
    )


def _ordered(formats: Sequence[str], order: str) -> list[str]:
    start = "%d" if order == "day_first" else "%m"
    return list(
        dict.fromkeys(
            swap_order(f) if is_numeric_order(f) and not f.startswith(start) else f for f in formats
        )
    )


def op_for_choice(target: str, column: str, profile: FileProfile, recipe: Recipe) -> Op:
    """How to read a column that a person picked."""
    chosen = profile.column(column)
    if target in {"first_name", "last_name"} and _holds_full_names(chosen):
        return SplitName(source=column, part="first" if target == "first_name" else "last")
    op = default_op(target, chosen, profile)
    if isinstance(op, ParsePhone):
        has_country = bool(recipe.get("country").sources)
        op = ParsePhone(
            source=column, default_region=None, region_source="country" if has_country else None
        )
    return op


def _holds_full_names(column: ColumnProfile) -> bool:
    values = column.distinct_values or column.samples
    several_words = sum(len(value.replace(",", " ").split()) > 1 for value in values)
    is_named_so = header_score(FULL_NAME, column.name) >= STRONG_SCORE
    return bool(values) and several_words / len(values) >= (0.5 if is_named_so else 0.8)


def left_empty(recipe: Recipe) -> list[dict[str, Any]]:
    """Warnings for fields that `give_up` emptied when a reused recipe was first made."""
    return [
        {"target": m.target, "message": _emptied_message(m.target)}
        for m in recipe.fields
        if not m.sources and m.confidence == "low"
    ]


def _emptied_message(target: str) -> str:
    return f"{CONTACT.field(target).label} was left empty, because it stayed unclear."


def give_up(
    recipe: Recipe, questions: Sequence[Question]
) -> tuple[Recipe, list[dict[str, Any]], bool]:
    """After the last round: empties unclear optional fields, with a warning that says so.

    The last value is true when a required field is still unclear, so the import cannot go on.
    """
    warnings = []
    blocked = False
    for question in questions:
        field = CONTACT.field(question.target)
        if question.kind not in UNCLEAR:
            continue
        if field.required:
            blocked = True
            if question.kind == "approve_code":
                # Nobody approved it, so it must not run when another field is edited
                recipe = recipe.replace(_emptied(recipe, field.name))
            message = f"{field.label} is still unclear. Choose its column to go on."
        else:
            recipe = recipe.replace(_emptied(recipe, field.name))
            message = _emptied_message(field.name)
        warnings.append({"target": field.name, "message": message})
    return recipe, warnings, blocked


def _emptied(recipe: Recipe, target: str) -> FieldMapping:
    return FieldMapping(
        target=target,
        op=Unmapped(),
        confidence="low",
        evidence="Still unclear after two rounds of questions.",
        alternatives=recipe.get(target).sources,
    )
