import { HeadlineResult } from "@/components/headline-result";
import { Start } from "@/components/start";

/** Real cells from `messy_crm.csv`, and what the import turns them into. */
const EXAMPLES = [
  ["Bruce Singh", "Bruce | Singh"],
  ["Active client", "customer"],
  ["+44 20 7946 0040", "+442079460040"],
  ["Mar 07, 2025", "2025-03-07"],
  ["$79,238.00", "79238.00"],
] as const;

export default function HomePage() {
  return (
    <div className="grid gap-12">
      <section className="grid items-center gap-8 md:grid-cols-[3fr_2fr]">
        <div className="grid gap-4">
          <h1 className="font-semibold text-4xl leading-tight tracking-tight sm:text-5xl">
            Messy contact files in, clean CRM records out
          </h1>
          <p className="max-w-prose text-lg text-soft">
            Rowbridge works out what each column holds, tests its own mapping, and asks you when the
            file leaves room for doubt.
          </p>
        </div>
        <dl className="panel divide-y divide-line px-4 font-mono text-sm">
          {EXAMPLES.map(([before, after]) => (
            <div key={before} className="grid grid-cols-2 gap-3 py-3">
              <dt className="text-before">{before}</dt>
              <dd className="font-semibold text-accent">{after}</dd>
            </div>
          ))}
        </dl>
      </section>
      <Start />
      <HeadlineResult />
    </div>
  );
}
