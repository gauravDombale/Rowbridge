"use client";

import { useQuery } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { Notice } from "@/components/notice";
import { fetchResults, percent, type Results, SYSTEMS, type System } from "@/lib/results";

const SPLITS = {
  dev: "development files, which were also used for tuning",
  test: "test files, which were never used for tuning",
  handmade: "files made by hand",
} as const;

export function ResultsPage() {
  const query = useQuery({ queryKey: ["results"], queryFn: fetchResults, retry: false });
  return (
    <div className="grid gap-10">
      <div className="grid gap-3">
        <h1 className="font-semibold text-4xl tracking-tight">How often it is wrong</h1>
        <p className="max-w-prose text-lg text-soft">
          The number that matters is the silent error rate: wrong values in rows marked ready, on
          fields where nobody was asked or warned.
        </p>
      </div>
      {query.isPending && <p role="status">Reading the results…</p>}
      {query.isError && (
        <div className="grid justify-items-start gap-3">
          <Notice tone="alarm">The results could not be read.</Notice>
          <button type="button" className="button-quiet" onClick={() => query.refetch()}>
            Try again
          </button>
        </div>
      )}
      {query.data === null && <p>No results have been published yet.</p>}
      {query.data && <Report results={query.data} />}
    </div>
  );
}

function Report({ results }: { results: Results }) {
  const ours = results.systems.rowbridge;
  const baseline = results.systems.name_matching;
  return (
    <>
      <section aria-labelledby="comparison" className="grid gap-4">
        <h2 id="comparison" className="font-semibold text-2xl">
          The systems side by side
        </h2>
        {!ours && (
          <Notice>
            Only the baseline has run so far. Rowbridge and the single prompt need an AI model, and
            their first run is still to come.
          </Notice>
        )}
        <Comparison results={results} />
        <p className="text-soft">
          {results.cases} {SPLITS[results.split]}. {results.model ?? "No model"},{" "}
          {results.created.slice(0, 10)}, commit {results.commit}. Brackets hold 95% intervals.
        </p>
      </section>
      <ByDamage ours={ours} baseline={baseline} />
      <WorstCases system={ours ?? baseline} name={ours ? "Rowbridge" : "Name matching"} />
      <Method />
    </>
  );
}

function Table({ label, children }: { label: string; children: ReactNode }) {
  return (
    // biome-ignore lint/a11y/useSemanticElements: a scroll area has no element of its own
    <div
      role="region"
      aria-label={label}
      // biome-ignore lint/a11y/noNoninteractiveTabindex: a scroll area has to be reachable by keyboard
      tabIndex={0}
      className="panel max-w-full overflow-x-auto"
    >
      <table className="w-full text-left tabular-nums [&_td]:px-4 [&_td]:py-3 [&_th]:px-4 [&_th]:py-3 [&_tr+tr]:border-line [&_tr+tr]:border-t">
        {children}
      </table>
    </div>
  );
}

function Comparison({ results }: { results: Results }) {
  return (
    <Table label="Comparison of the systems">
      <thead>
        <tr className="border-line border-b">
          <th scope="col">System</th>
          <th scope="col">Silent error rate</th>
          <th scope="col">Right columns</th>
          <th scope="col">Right values</th>
          <th scope="col">Valid rows ready</th>
          <th scope="col">Questions a file</th>
          <th scope="col">Cost a file</th>
          <th scope="col">Seconds a file</th>
        </tr>
      </thead>
      <tbody>
        {SYSTEMS.map(({ name, label }) => (
          <SystemRow key={name} label={label} system={results.systems[name]} />
        ))}
      </tbody>
    </Table>
  );
}

function SystemRow({ label, system }: { label: string; system: System | undefined }) {
  if (!system) {
    return (
      <tr>
        <th scope="row" className="font-medium">
          {label}
        </th>
        <td colSpan={7} className="text-soft">
          Not run yet
        </td>
      </tr>
    );
  }
  const { metrics, intervals } = system;
  return (
    <tr>
      <th scope="row" className="font-medium">
        {label}
      </th>
      <td className="font-semibold">
        <WithInterval value={metrics.silent_error_rate} range={intervals.silent_error_rate} />
      </td>
      <td>{percent(metrics.column_accuracy)}</td>
      <td>
        <WithInterval value={metrics.value_accuracy} range={intervals.value_accuracy} />
      </td>
      <td>
        <WithInterval value={metrics.rows_ready} range={intervals.rows_ready} />
      </td>
      <td>
        {metrics.questions_per_file?.toFixed(1) ?? "No value"}
        {metrics.questions_needed_share !== null && (
          <span className="block text-soft text-sm">
            {percent(metrics.questions_needed_share, 0)} truly needed
          </span>
        )}
      </td>
      <td>${metrics.cost_usd.median.toFixed(3)}</td>
      <td>{metrics.seconds.median.toFixed(1)}</td>
    </tr>
  );
}

function WithInterval({ value, range }: { value: number | null; range: [number, number] | null }) {
  return (
    <>
      {percent(value)}
      {range && (
        <span className="block whitespace-nowrap font-normal text-soft text-sm">
          [{percent(range[0])}, {percent(range[1])}]
        </span>
      )}
    </>
  );
}

/** "phones_without_codes" becomes "Phones without codes". */
function words(name: string): string {
  const text = name.replaceAll("_", " ");
  return text.charAt(0).toUpperCase() + text.slice(1);
}

function ByDamage({ ours, baseline }: { ours?: System; baseline?: System }) {
  const kinds = Object.entries((ours ?? baseline)?.by_damage ?? {});
  if (kinds.length === 0) return null;
  return (
    <section aria-labelledby="damage" className="grid gap-4">
      <h2 id="damage" className="font-semibold text-2xl">
        By what is wrong with the file
      </h2>
      <p className="max-w-prose text-soft">
        Silent error rate. Each file has several kinds of damage, so one file counts in several
        lines.
      </p>
      <Table label="Silent errors by kind of damage">
        <thead>
          <tr className="border-line border-b">
            <th scope="col">Damage</th>
            <th scope="col">Files</th>
            <th scope="col">Name matching</th>
            <th scope="col">Rowbridge</th>
          </tr>
        </thead>
        <tbody>
          {kinds.map(([kind, { cases }]) => (
            <tr key={kind}>
              <th scope="row" className="font-medium">
                {words(kind)}
              </th>
              <td>{cases}</td>
              <td>{percent(baseline?.by_damage[kind]?.silent_error_rate)}</td>
              <td>
                {ours ? (
                  percent(ours.by_damage[kind]?.silent_error_rate)
                ) : (
                  <span className="text-soft">Not run yet</span>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </Table>
    </section>
  );
}

function WorstCases({ system, name }: { system?: System; name: string }) {
  if (!system || system.worst_cases.length === 0) return null;
  return (
    <section aria-labelledby="worst" className="grid gap-4">
      <h2 id="worst" className="font-semibold text-2xl">
        {name}: the files it handled worst
      </h2>
      <ol className="panel divide-y divide-line">
        {system.worst_cases.map((worst) => (
          <li key={worst.case} className="grid gap-1 p-4">
            <h3 className="font-semibold">
              File {worst.case}: {worst.silent_errors} silent errors,{" "}
              {percent(worst.value_accuracy)} of values right
            </h3>
            <ul className="text-soft">
              {worst.causes.map((cause) => (
                <li key={cause} className="break-words">
                  {cause}
                </li>
              ))}
            </ul>
          </li>
        ))}
      </ol>
    </section>
  );
}

function Method() {
  return (
    <section aria-labelledby="method" className="grid max-w-prose gap-4">
      <h2 id="method" className="font-semibold text-2xl">
        How this was measured, and its limits
      </h2>
      <p>
        A script makes clean contacts, writes down the right answer, and then damages a copy: other
        headers, joined names, mixed dates, foreign number formats, missing country codes, planted
        instructions and more. Each system gets only the damaged file.
      </p>
      <p>
        Name matching compares headers and uses default parsing. The single prompt is one AI call
        with no test run, repair or questions. For Rowbridge with answers, a script answers the
        questions from the right answers, as a careful person would.
      </p>
      <ul className="grid list-disc gap-2 pl-5">
        <li>
          All contacts are invented. Real exports are messy in ways a script does not think of.
        </li>
        <li>Files made by the same script share its habits, so scores on them look too good.</li>
        <li>Real people answer questions less carefully than the script does.</li>
        <li>Code written by the AI is switched off in these runs, so anyone can repeat them.</li>
        <li>Intervals come from drawing whole files again 1,000 times.</li>
      </ul>
    </section>
  );
}
