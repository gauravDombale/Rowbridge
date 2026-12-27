"""Runs a whole recipe over rows: every operation, every check, then duplicates."""

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Literal

from rowbridge.core.ops import run_op
from rowbridge.core.recipe import PythonCode, Recipe
from rowbridge.core.schema import CONTACT, is_blank
from rowbridge.core.validate import Outcome, check_value

type RowStatus = Literal["ready", "needs_fix", "duplicate"]
# Results of the `python` operation, made beforehand in the sandbox: one per row, by field
type PythonResults = Mapping[str, Sequence[Outcome]]

# The country comes first, because phone numbers may depend on it
_ORDER = sorted(CONTACT.fields, key=lambda field: field.name != "country")


@dataclass
class CleanRow:
    clean: dict[str, str | None]
    errors: dict[str, str] = field(default_factory=dict)
    status: RowStatus = "ready"
    duplicate_of: int | None = None
    """Position in the list of the row this one repeats."""


def clean_row(
    recipe: Recipe, row: Mapping[str, str], today: date, python: Mapping[str, Outcome]
) -> CleanRow:
    clean: dict[str, str | None] = {}
    errors: dict[str, str] = {}
    for target in _ORDER:
        op = recipe.get(target.name).op
        if isinstance(op, PythonCode):
            outcome = python[target.name]
        else:
            outcome = run_op(op, row, clean.get("country"))
        if outcome.error is None:
            outcome = check_value(target, outcome.value, today)
        clean[target.name] = outcome.value
        if outcome.error:
            errors[target.name] = outcome.error
        elif target.required and outcome.value is None:
            errors[target.name] = "required"
    ordered = {name: clean[name] for name in CONTACT.names}
    return CleanRow(ordered, errors, "needs_fix" if errors else "ready")


def clean_rows(
    recipe: Recipe,
    rows: Sequence[Mapping[str, str]],
    today: date,
    python: PythonResults | None = None,
) -> list[CleanRow]:
    results = [
        clean_row(recipe, row, today, {name: values[i] for name, values in (python or {}).items()})
        for i, row in enumerate(rows)
    ]
    mark_duplicates(results)
    return results


def mark_duplicates(rows: Sequence[CleanRow]) -> None:
    """Keeps the first row for each email. Later ones become duplicates that point to it."""
    first: dict[str, int] = {}
    for position, row in enumerate(rows):
        email = row.clean["email"]
        if email is None:
            continue
        if email in first:
            row.status, row.duplicate_of = "duplicate", first[email]
        else:
            first[email] = position


@dataclass(frozen=True)
class FieldErrors:
    """How one field did in a run: non-blank source values, failures by code and failing values."""

    tried: int
    codes: dict[str, int]
    failing_values: list[str]

    @property
    def rate(self) -> float:
        return sum(self.codes.values()) / self.tried if self.tried else 0.0


def count_errors(
    recipe: Recipe, rows: Sequence[Mapping[str, str]], results: Sequence[CleanRow]
) -> dict[str, FieldErrors]:
    """Errors for each mapped field. A blank cell is not an error of the mapping."""
    report = {}
    for mapping in recipe.fields:
        sources = mapping.sources
        if not sources:
            continue
        tried = 0
        codes: Counter[str] = Counter()
        failing: dict[str, None] = {}
        for row, result in zip(rows, results, strict=True):
            if all(is_blank(row[source]) for source in sources):
                continue
            tried += 1
            code = result.errors.get(mapping.target)
            if code:
                codes[code] += 1
                failing[" | ".join(row[source].strip() for source in sources)] = None
        report[mapping.target] = FieldErrors(tried, dict(codes), list(failing))
    return report


def spread_sample[T](rows: Sequence[T], limit: int) -> list[T]:
    """Up to `limit` rows, evenly spread from the first to the last."""
    if len(rows) <= limit:
        return list(rows)
    return [rows[i * (len(rows) - 1) // (limit - 1)] for i in range(limit)]
