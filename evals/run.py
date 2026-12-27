"""Runs the systems over a set of cases and saves one results file.

Name matching always runs, because it is free. The systems that need the model run from recorded
replies, and are left out, with a note, while there are none. `--live` makes the recordings. It
costs money, so it names the most it can spend and asks first.
"""

import argparse
import asyncio
import hashlib
import json
import logging
import subprocess
import sys
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import structlog

from evals.generate import CASES
from evals.score import Expected, Row, score_case, summarize
from evals.systems import (
    LIMITS,
    ApiOutage,
    CaseFiles,
    LimitReached,
    MissingRecording,
    ModelSystems,
    Purse,
    name_matching,
)
from rowbridge.agent.model import PRICES, MapperModel, RecordedMapper, live_mapper
from rowbridge.agent.prompts import PROMPT_VERSION
from rowbridge.core.schema import CONTACT
from rowbridge.core.validate import check_row
from rowbridge.readers import read_table
from rowbridge.settings import RECORDINGS, Settings, get_settings

EVALS = Path(__file__).parent
HANDMADE = EVALS / "handmade"
RESULTS = EVALS / "results"
BASELINE = RESULTS / "baseline.json"

MAX_SILENT_ERROR_RISE = 0.005
MAX_VALUE_ACCURACY_DROP = 0.01


def load_cases(split: str) -> list[CaseFiles]:
    root = HANDMADE if split == "handmade" else CASES / split
    return [
        load_case(folder) for folder in sorted(root.iterdir()) if (folder / "meta.json").exists()
    ]


def load_case(folder: Path) -> CaseFiles:
    def read(name: str) -> object:
        return json.loads((folder / f"{name}.json").read_text(encoding="utf-8"))

    meta, mapping, rows = read("meta"), read("mapping"), read("rows")
    assert isinstance(meta, dict)
    assert isinstance(mapping, dict)
    assert isinstance(rows, list)
    expected = Expected(
        name=folder.name,
        damages=meta["damages"],
        mapping=mapping,
        rows={row["row_number"]: Row(row["status"], row["clean"]) for row in rows},
        ambiguous=meta["ambiguous"],
    )
    return CaseFiles(next(folder.glob("input.*")).read_bytes(), expected)


def case_hash(cases: list[CaseFiles]) -> str:
    """Changes when any file or answer changes, so results can be tied to exact cases."""
    digest = hashlib.sha256()
    for case in cases:
        digest.update(hashlib.sha256(case.data).digest())
        digest.update(hashlib.sha256(repr(case.expected).encode()).digest())
    return digest.hexdigest()[:16]


def current_commit() -> str:
    """The code's commit, marked when files have changed since."""
    try:
        run = subprocess.run(
            ["git", "describe", "--always", "--dirty", "--exclude", "*"],
            cwd=EVALS, capture_output=True, text=True, check=True,
        )  # fmt: skip
    except OSError, subprocess.CalledProcessError:
        return "unknown"
    return run.stdout.strip()


@dataclass(frozen=True)
class Model:
    """A model with its settings, and its recorded replies."""

    name: str
    effort: str

    def mapper(self, live: MapperModel | None = None) -> RecordedMapper:
        return RecordedMapper(RECORDINGS, self.name, self.effort, live)

    def is_recorded(self) -> bool:
        return not self.mapper().is_empty()


def run(split: str, model: Model) -> dict[str, object]:
    cases = load_cases(split)
    if not cases:
        sys.exit(f"There are no {split} cases yet.")
    systems = {"name_matching": name_matching}
    if model.is_recorded():
        systems |= ModelSystems(model.mapper()).all()
    else:
        print(f"No replies of {model.name} are recorded, so only name matching runs.")
    return {
        "created": datetime.now(UTC).isoformat(timespec="seconds"),
        "commit": current_commit(),
        "split": split,
        "cases": len(cases),
        "case_hash": case_hash(cases),
        "model": model.name if model.is_recorded() else None,
        "effort": model.effort if model.is_recorded() else None,
        "prompt_version": PROMPT_VERSION if model.is_recorded() else None,
        "systems": {
            name: summarize([score_case(case.expected, system(case)) for case in cases])
            for name, system in systems.items()
        },
    }


def record(split: str, model: Model, limit: Decimal) -> None:
    """Asks the live model for the replies that are not recorded yet, one case after another."""
    try:
        live = live_mapper(get_settings(), model.name, model.effort)
    except ValueError as problem:
        sys.exit(str(problem))
    cases = load_cases(split)
    print(
        f"This sends the profiles of {len(cases)} generated {split} files to {model.name}, with "
        f"{model.effort} effort.\nIt costs real money, unless the key is a free one: at most "
        f"${limit:.2f}. Usable replies from earlier runs are not paid for again."
    )
    if input("Type yes to go on: ").strip().lower() != "yes":
        sys.exit("Nothing was sent.")
    purse = Purse(limit)
    systems = ModelSystems(model.mapper(live), purse)

    async def ask_for_all() -> None:
        # In one event loop, because the live client keeps its connections open between calls
        for number, case in enumerate(cases, start=1):
            # The other systems' calls are among the ones this makes
            await systems.with_answers(case)
            print(f"{number} of {len(cases)}: {case.expected.name}, ${purse.spent:.2f} spent")

    asyncio.run(ask_for_all())


def problems_against_baseline(results: dict[str, object], baseline: dict[str, object]) -> list[str]:
    """Where a system got worse than the saved baseline by more than the allowed margin."""
    problems = []
    if results["case_hash"] != baseline["case_hash"]:
        return ["The cases changed, so the baseline has to be made again in its own commit."]
    old_systems, new_systems = baseline["systems"], results["systems"]
    assert isinstance(old_systems, dict)
    assert isinstance(new_systems, dict)
    for name, old in old_systems.items():
        if name not in new_systems:
            problems.append(f"{name} is in the baseline but did not run.")
            continue
        before, after = old["metrics"], new_systems[name]["metrics"]
        if after["silent_error_rate"] > before["silent_error_rate"] + MAX_SILENT_ERROR_RISE:
            problems.append(f"{name}: the silent error rate rose too much.")
        if after["value_accuracy"] < before["value_accuracy"] - MAX_VALUE_ACCURACY_DROP:
            problems.append(f"{name}: the value accuracy fell too much.")
    return problems


def check_answers(split: str) -> None:
    """Finds mistakes in answer files, without running any system on the cases."""
    cases = load_cases(split)
    for case in cases:
        expected, table = case.expected, read_table(case.data, LIMITS)
        columns = {name for names in expected.mapping.values() for name in names}
        problems = [f"there is no column {name!r}" for name in columns - set(table.headers)]
        if missing := set(CONTACT.names) ^ set(expected.mapping):
            problems.append(f"mapping.json needs exactly the ten fields: {sorted(missing)}")
        if set(table.row_numbers) != set(expected.rows):
            problems.append("rows.json does not list the same rows as the file")
        for number, row in expected.rows.items():
            clean, errors = check_row(row.clean, date.today())
            if row.status == "ready" and (errors or clean != row.clean):
                problems.append(f"row {number} is not in its clean form: {errors or clean}")
        print(f"{expected.name}: {'; '.join(problems) or 'fine'}")
    print(f"{len(cases)} {split} cases checked.")


def print_table(results: dict[str, object]) -> None:
    systems = results["systems"]
    assert isinstance(systems, dict)
    print(f"{results['split']}: {results['cases']} cases, commit {results['commit']}")
    for name, summary in systems.items():
        m = summary["metrics"]
        print(
            f"  {name}: silent errors {percent(m['silent_error_rate'])}, "
            f"columns {percent(m['column_accuracy'])}, values {percent(m['value_accuracy'])}, "
            f"rows ready {percent(m['rows_ready'])}, questions {m['questions_per_file']:.2f} a file"
        )


def percent(value: float | None) -> str:
    return "none" if value is None else f"{value:.2%}"


def _default(name: str) -> str:
    """The app's own default, whatever a local .env says, so results are the same everywhere."""
    return str(Settings.model_fields[name].default)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", choices=["dev", "test", "handmade"], default="dev")
    parser.add_argument("--check", action="store_true", help="fail if worse than baseline.json")
    parser.add_argument("--final", action="store_true", help="needed for test and handmade cases")
    parser.add_argument("--check-answers", action="store_true", help="only check the answer files")
    parser.add_argument("--live", action="store_true", help="record missing replies. Costs money")
    parser.add_argument("--limit", type=Decimal, default=Decimal("5.00"), help="in US dollars")
    parser.add_argument("--model", choices=sorted(PRICES), default=_default("mapper_model"))
    parser.add_argument("--effort", default=_default("mapper_effort"))
    options = parser.parse_args()
    # The app's own logs would bury the results
    structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.ERROR))
    if options.check_answers:
        check_answers(options.split)
        return
    if options.split != "dev" and not options.final:
        sys.exit("Test and handmade cases run once, in phase 9. Add --final when that is now.")

    model = Model(options.model, options.effort)
    try:
        if options.live:
            record(options.split, model, options.limit)
        results = run(options.split, model)
    except LimitReached as problem:
        sys.exit(f"{problem}\nThe replies so far are saved. Run it again with a higher --limit.")
    except ApiOutage as problem:
        sys.exit(f"{problem}\nNothing was scored. The replies so far are saved.")
    except MissingRecording as problem:
        sys.exit(f"{problem}\nRecord them with `make eval-live`, which costs money and asks first.")
    print_table(results)
    if options.check:
        problems = problems_against_baseline(results, json.loads(BASELINE.read_text()))
        print("\n".join(problems) or "No worse than the baseline.")
        sys.exit(bool(problems))
    # Groq's model names hold a slash
    name = str(results["model"] or "no-model").replace("/", "-")
    path = RESULTS / f"{datetime.now(UTC):%Y-%m-%d}-{name}-{options.split}.json"
    path.write_text(json.dumps(results, indent=1) + "\n")
    print(f"Saved {path.relative_to(EVALS.parent)}")


if __name__ == "__main__":
    main()
