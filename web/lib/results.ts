import { z } from "zod";
import { getResults } from "@/lib/api";
import { call } from "@/lib/calls";

const rate = z.number().nullable();
const interval = z.tuple([z.number(), z.number()]).nullable();
const spread = z.object({ median: z.number(), p95: z.number() });

const systemSchema = z.object({
  metrics: z.object({
    silent_error_rate: rate,
    column_accuracy: rate,
    value_accuracy: rate,
    rows_ready: rate,
    questions_per_file: rate,
    questions_needed_share: rate,
    cost_usd: spread,
    seconds: spread,
  }),
  intervals: z.object({
    silent_error_rate: interval,
    value_accuracy: interval,
    rows_ready: interval,
  }),
  by_damage: z.record(
    z.string(),
    z.object({ cases: z.number(), silent_error_rate: rate, value_accuracy: rate }),
  ),
  worst_cases: z.array(
    z.object({
      case: z.string(),
      silent_errors: z.number(),
      value_accuracy: rate,
      causes: z.array(z.string()),
    }),
  ),
});

/** The part of a results file that the pages show. `evals/run.py` writes it. */
const resultsSchema = z.object({
  created: z.string(),
  commit: z.string(),
  split: z.enum(["dev", "test", "handmade"]),
  cases: z.number(),
  model: z.string().nullable(),
  prompt_version: z.string().nullable(),
  systems: z.record(z.string(), systemSchema),
});

export type System = z.infer<typeof systemSchema>;
export type Results = z.infer<typeof resultsSchema>;

export const SYSTEMS = [
  { name: "name_matching", label: "Name matching, no AI" },
  { name: "single_prompt", label: "Single prompt" },
  { name: "rowbridge_no_answers", label: "Rowbridge, questions left open" },
  { name: "rowbridge", label: "Rowbridge, questions answered" },
] as const;

/** The published results, or null when nothing has been published. */
export async function fetchResults(): Promise<Results | null> {
  const answer = await call(getResults());
  return answer.available ? resultsSchema.parse(answer.results) : null;
}

export function percent(value: number | null | undefined, digits = 1): string {
  return value === null || value === undefined ? "No value" : `${(value * 100).toFixed(digits)}%`;
}
