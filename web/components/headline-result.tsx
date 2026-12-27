"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { fetchResults, percent, type Results } from "@/lib/results";

function sentence(results: Results): string | null {
  const alone = results.systems.name_matching;
  const ours = results.systems.rowbridge;
  if (!alone) return null;
  const files = `${results.cases} ${results.split === "handmade" ? "handmade" : "generated"} test files`;
  const baseline = percent(alone.metrics.silent_error_rate);
  if (!ours) {
    return `On ${files}, matching columns by name alone gets ${baseline} of the values wrong without a word. Rowbridge's own score is not measured yet.`;
  }
  return `On ${files}, ${percent(ours.metrics.silent_error_rate)} of Rowbridge's values were wrong without a word. Matching columns by name alone: ${baseline}.`;
}

export function HeadlineResult() {
  const query = useQuery({ queryKey: ["results"], queryFn: fetchResults, retry: false });
  const text = query.data ? sentence(query.data) : null;
  // The page works without it, so there is nothing to say when it is missing
  if (!text) return null;
  return (
    <section aria-label="Test results" className="grid gap-2 border-line border-t pt-8">
      <p className="max-w-prose text-lg">{text}</p>
      <p>
        <Link href="/results" className="text-accent underline underline-offset-4">
          See all results and how they were measured
        </Link>
      </p>
    </section>
  );
}
