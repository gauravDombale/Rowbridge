"""Publishes one results file: copies it to `latest.json` and rebuilds the README table.

With `--compare` it only prints the newest dev results of each model side by side.
"""

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from evals.run import RESULTS, percent

README = RESULTS.parents[1] / "README.md"
START, END = "<!-- results:start -->", "<!-- results:end -->"

SYSTEM_LABELS = {
    "name_matching": "Name matching, no AI",
    "single_prompt": "Single prompt",
    "rowbridge_no_answers": "Rowbridge, questions left open",
    "rowbridge": "Rowbridge, questions answered",
}


def readme_table(results: dict[str, Any]) -> str:
    """A system that has not run says so. It never gets a number."""
    model = results["model"] or "no model"
    lines = [
        f"{results['cases']} {results['split']} cases, {model}, {results['created'][:10]}, "
        f"commit `{results['commit']}`. Brackets hold 95% intervals.",
        "",
        "| System | Silent error rate | Value accuracy | Rows ready | Questions a file |",
        "| --- | --- | --- | --- | --- |",
    ]
    for name, label in SYSTEM_LABELS.items():
        summary = results["systems"].get(name)
        if summary is None:
            lines.append(f"| {label} | Not run yet | Not run yet | Not run yet | Not run yet |")
            continue
        cells = [
            _with_interval(summary, metric)
            for metric in ("silent_error_rate", "value_accuracy", "rows_ready")
        ]
        questions = summary["metrics"]["questions_per_file"]
        lines.append(f"| {label} | {' | '.join(cells)} | {questions:.1f} |")
    return "\n".join(lines)


def _with_interval(summary: dict[str, Any], metric: str) -> str:
    value, interval = summary["metrics"][metric], summary["intervals"][metric]
    if value is None or interval is None:
        return "No value"
    return f"{percent(value)} [{percent(interval[0])}, {percent(interval[1])}]"


def put_table(readme: str, table: str) -> str:
    before, _, rest = readme.partition(START)
    _, found, after = rest.partition(END)
    if not found:
        raise ValueError("the README has no place marked for the results table")
    return f"{before}{START}\n{table}\n{END}{after}"


def all_results() -> list[tuple[Path, dict[str, Any]]]:
    """Every saved run, oldest first."""
    files = [p for p in RESULTS.glob("*.json") if p.name not in {"latest.json", "baseline.json"}]
    return sorted(
        ((path, json.loads(path.read_text())) for path in files), key=lambda run: run[1]["created"]
    )


def comparison(runs: list[dict[str, Any]]) -> str:
    """One line for each model, from its newest run on the dev cases."""
    by_model = {(r["model"], r["effort"]): r for r in runs if r["split"] == "dev" and r["model"]}
    if not by_model:
        return "No model has run on the dev cases yet. Start with `make eval-live`."
    lines = [
        "| Model | Silent error rate | Value accuracy | Questions a file | Cost a file "
        "| Seconds a file |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for (model, effort), results in sorted(by_model.items()):
        summary = results["systems"]["rowbridge"]
        m = summary["metrics"]
        lines.append(
            f"| {model}, {effort} effort | {_with_interval(summary, 'silent_error_rate')} "
            f"| {_with_interval(summary, 'value_accuracy')} | {m['questions_per_file']:.1f} "
            f"| ${m['cost_usd']['median']:.4f}, 95% under ${m['cost_usd']['p95']:.4f} "
            f"| {m['seconds']['median']:.1f}, 95% under {m['seconds']['p95']:.1f} |"
        )
    lines += ["", "Baselines on the same cases:"]
    newest_run = max(by_model.values(), key=lambda r: r["created"])
    for name in ("name_matching", "single_prompt"):
        rate = _with_interval(newest_run["systems"][name], "silent_error_rate")
        lines.append(f"- {SYSTEM_LABELS[name]}: silent error rate {rate}")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", nargs="?", type=Path, help="defaults to the newest results file")
    parser.add_argument("--compare", action="store_true", help="print the models side by side")
    options = parser.parse_args()
    saved = all_results()
    if options.compare:
        print(comparison([results for _, results in saved]))
        return
    if not options.file and not saved:
        sys.exit("There is no results file yet. Run `make eval` first.")
    path = options.file or saved[-1][0]
    results = json.loads(path.read_text())
    README.write_text(put_table(README.read_text(), readme_table(results)))
    (RESULTS / "latest.json").write_text(
        json.dumps({"file": path.name, **results}, indent=1) + "\n"
    )
    print(f"Published {path.name}")


if __name__ == "__main__":
    main()
