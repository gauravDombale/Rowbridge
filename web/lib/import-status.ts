import type { ImportStatus } from "@/lib/api";

const WORKING: ReadonlySet<ImportStatus> = new Set([
  "queued",
  "profiling",
  "mapping",
  "applying",
  "loading",
]);

export function isWorking(status: ImportStatus): boolean {
  return WORKING.has(status);
}

export const STATUS_TEXT: Record<ImportStatus, string> = {
  queued: "Waiting for its turn",
  profiling: "Reading the columns",
  mapping: "Working out which column is which",
  waiting: "Waiting for your answer",
  applying: "Cleaning every row",
  ready: "Ready to load",
  loading: "Loading the contacts",
  loaded: "Loaded",
  partly_loaded: "Partly loaded. Some rows were refused",
  needs_mapping: "A needed column is still unclear",
  failed: "This import failed",
  expired: "This import has expired",
};

export const STEPS = ["Read the file", "Map the columns", "Clean the rows", "Load"] as const;

/** How many of the steps are finished. */
export function finishedSteps(status: ImportStatus): number {
  switch (status) {
    case "queued":
    case "profiling":
    case "failed":
    case "expired":
      return 0;
    case "mapping":
    case "waiting":
    case "needs_mapping":
      return 1;
    case "applying":
      return 2;
    case "ready":
    case "loading":
    case "partly_loaded":
      return 3;
    case "loaded":
      return 4;
  }
}
