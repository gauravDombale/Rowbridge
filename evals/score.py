"""Scores a system's output against the right answers. Pure functions, no files and no model."""

import random
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from rowbridge.core.schema import CONTACT

RESAMPLES = 1000
WORST_CASES = 10

type Clean = dict[str, str | None]


@dataclass(frozen=True)
class Row:
    status: str
    clean: Clean


@dataclass(frozen=True)
class Expected:
    """The answer files of one case."""

    name: str
    damages: list[str]
    mapping: dict[str, list[str]]
    rows: dict[int, Row]
    ambiguous: dict[str, str]


@dataclass(frozen=True)
class Output:
    """What a system did with one case."""

    mapping: dict[str, list[str]]
    rows: dict[int, Row]
    flagged: set[str] = field(default_factory=set)
    """Fields on which the person got a question or a warning."""
    asked: list[str] = field(default_factory=list)
    """The field of each question."""
    cost_usd: float = 0.0
    seconds: float = 0.0


@dataclass
class CaseScore:
    name: str
    damages: list[str]
    silent_errors: int = 0
    ready_values: int = 0
    right_columns: int = 0
    columns: int = 0
    right_values: int = 0
    expected_values: int = 0
    ready_rows: int = 0
    valid_rows: int = 0
    questions: int = 0
    needed_questions: int = 0
    cost_usd: float = 0.0
    seconds: float = 0.0
    causes: Counter[str] = field(default_factory=Counter)


def score_case(expected: Expected, output: Output) -> CaseScore:
    score = CaseScore(expected.name, expected.damages)
    for name in CONTACT.names:
        score.columns += 1
        if set(output.mapping.get(name, [])) == set(expected.mapping[name]):
            score.right_columns += 1

    nothing = Row("missing", dict.fromkeys(CONTACT.names))
    for number, right in expected.rows.items():
        got = output.rows.get(number, nothing)
        if right.status == "ready":
            score.valid_rows += 1
            score.ready_rows += got.status == "ready"
        for name in CONTACT.names:
            wanted, found = right.clean[name], got.clean[name]
            if wanted is not None:
                score.expected_values += 1
                score.right_values += found == wanted
            if wanted != found:
                score.causes[_cause(name, expected, output)] += 1
            _count_silent(score, got.status, name, wanted, found, output.flagged)

    # Rows that are not in the file at all, such as a header taken for a contact
    for number in output.rows.keys() - expected.rows.keys():
        extra = output.rows[number]
        for name in CONTACT.names:
            _count_silent(score, extra.status, name, None, extra.clean[name], output.flagged)

    score.questions = len(output.asked)
    score.needed_questions = sum(name in expected.ambiguous for name in output.asked)
    score.cost_usd, score.seconds = output.cost_usd, output.seconds
    return score


def _count_silent(
    score: CaseScore,
    status: str,
    name: str,
    wanted: str | None,
    found: str | None,
    flagged: set[str],
) -> None:
    """A cell that is rightly empty is not a value, so it does not water the rate down."""
    if status != "ready" or (wanted is None and found is None):
        return
    score.ready_values += 1
    if wanted != found and name not in flagged:
        score.silent_errors += 1


def _cause(name: str, expected: Expected, output: Output) -> str:
    right, used = expected.mapping[name], output.mapping.get(name, [])
    if set(right) == set(used):
        return f"{name}: right column, values read wrongly or left for fixing"
    return f"{name}: used {_columns(used)}, right was {_columns(right)}"


def _columns(names: Sequence[str]) -> str:
    return " + ".join(f'"{name}"' for name in names) or "no column"


def _rate(top: float, bottom: float) -> float | None:
    return round(top / bottom, 6) if bottom else None


RATES: dict[str, Callable[[Sequence[CaseScore]], float | None]] = {
    "silent_error_rate": lambda s: _rate(_sum(s, "silent_errors"), _sum(s, "ready_values")),
    "column_accuracy": lambda s: _rate(_sum(s, "right_columns"), _sum(s, "columns")),
    "value_accuracy": lambda s: _rate(_sum(s, "right_values"), _sum(s, "expected_values")),
    "rows_ready": lambda s: _rate(_sum(s, "ready_rows"), _sum(s, "valid_rows")),
    "questions_per_file": lambda s: _rate(_sum(s, "questions"), len(s)),
}


def _sum(scores: Sequence[CaseScore], name: str) -> float:
    return sum(getattr(score, name) for score in scores)


def summarize(scores: Sequence[CaseScore]) -> dict[str, object]:
    """All metrics, their 95% intervals, the split by damage and the worst cases."""
    damages = sorted({damage for score in scores for damage in score.damages})
    worst = sorted(scores, key=lambda s: (-s.silent_errors, s.right_values / s.expected_values))
    return {
        "metrics": {
            **{name: rate(scores) for name, rate in RATES.items()},
            "questions_needed_share": _rate(
                _sum(scores, "needed_questions"), _sum(scores, "questions")
            ),
            "cost_usd": _middle_and_high([score.cost_usd for score in scores]),
            "seconds": _middle_and_high([score.seconds for score in scores]),
        },
        "intervals": intervals(scores),
        "counts": {
            "cases": len(scores),
            "silent_errors": int(_sum(scores, "silent_errors")),
            "ready_values": int(_sum(scores, "ready_values")),
        },
        "by_damage": {
            damage: {
                "cases": len(group),
                **{name: RATES[name](group) for name in ("silent_error_rate", "value_accuracy")},
            }
            for damage in damages
            if (group := [score for score in scores if damage in score.damages])
        },
        "worst_cases": [
            {
                "case": score.name,
                "silent_errors": score.silent_errors,
                "value_accuracy": RATES["value_accuracy"]([score]),
                "causes": [f"{cause} ({n} rows)" for cause, n in score.causes.most_common(3)],
            }
            for score in worst[:WORST_CASES]
            if score.causes
        ],
    }


def intervals(scores: Sequence[CaseScore], seed: int = 1) -> dict[str, list[float] | None]:
    """95% intervals from resampling whole files, because rows in one file fail together."""
    rng = random.Random(seed)
    samples = [rng.choices(scores, k=len(scores)) for _ in range(RESAMPLES)]
    result: dict[str, list[float] | None] = {}
    for name, rate in RATES.items():
        values = sorted(v for sample in samples if (v := rate(sample)) is not None)
        result[name] = [_quantile(values, 0.025), _quantile(values, 0.975)] if values else None
    return result


def _middle_and_high(values: Sequence[float]) -> dict[str, float]:
    ordered = sorted(values)
    return {"median": _quantile(ordered, 0.5), "p95": _quantile(ordered, 0.95)}


def _quantile(ordered: Sequence[float], q: float) -> float:
    return round(ordered[round(q * (len(ordered) - 1))], 6)
