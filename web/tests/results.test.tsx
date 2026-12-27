import { readFileSync } from "node:fs";
import { cleanup, screen, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { HeadlineResult } from "@/components/headline-result";
import { ResultsPage } from "@/components/results-page";
import type { Results } from "@/lib/results";
import { mockApi, show } from "./helpers";

/** The file that is really published, so a change of its shape is noticed here. */
const published: Results = JSON.parse(readFileSync("../evals/results/latest.json", "utf8"));
const baseline = published.systems.name_matching as Results["systems"][string];

function withRowbridge(rate: number): Results {
  const metrics = { ...baseline.metrics, silent_error_rate: rate };
  return {
    ...published,
    systems: { name_matching: baseline, rowbridge: { ...baseline, metrics } },
  };
}

function publish(results: unknown) {
  mockApi({ "GET /results": () => ({ available: results !== null, results }) });
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

test("the published file can be shown, and systems that did not run get no number", async () => {
  publish({ ...published, systems: { name_matching: baseline } });
  show(<ResultsPage />);
  const table = await screen.findByRole("region", { name: "Comparison of the systems" });
  const [ours] = within(table).getAllByRole("row", { name: /Rowbridge, questions answered/ });
  expect(ours?.textContent).toBe("Rowbridge, questions answeredNot run yet");
  expect(screen.getByText(/Only the baseline has run so far/)).toBeDefined();
  expect(screen.getByRole("heading", { name: /Name matching: the files/ })).toBeDefined();
});

test("shows Rowbridge's own cases once it has run", async () => {
  publish(withRowbridge(0.0123));
  show(<ResultsPage />);
  expect(await screen.findByText("1.2%")).toBeDefined();
  expect(screen.queryByText(/Only the baseline/)).toBeNull();
  expect(screen.getByRole("heading", { name: /Rowbridge: the files/ })).toBeDefined();
});

test("has words for no results and for a broken answer", async () => {
  publish(null);
  show(<ResultsPage />);
  expect(await screen.findByText("No results have been published yet.")).toBeDefined();
  cleanup();
  publish({ surprise: true });
  show(<ResultsPage />);
  expect((await screen.findByRole("alert")).textContent).toBe("The results could not be read.");
});

test("the start page never claims a score that was not measured", async () => {
  publish({ ...published, systems: { name_matching: baseline } });
  show(<HeadlineResult />);
  expect(await screen.findByText(/own score is not measured yet/)).toBeDefined();
  cleanup();
  publish(withRowbridge(0.0123));
  show(<HeadlineResult />);
  expect(await screen.findByText(/1\.2% of Rowbridge's values were wrong/)).toBeDefined();
});
