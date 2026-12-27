"use client";

import { useMutation } from "@tanstack/react-query";
import { FileUp } from "lucide-react";
import { useRouter } from "next/navigation";
import { type DragEvent, useId, useState } from "react";
import { Notice } from "@/components/notice";
import { createImport, type ImportView, type Sample } from "@/lib/api";
import { CallError, call, toCallError } from "@/lib/calls";

const SAMPLES: { name: Sample; file: string; about: string }[] = [
  {
    name: "messy_crm",
    file: "messy_crm.csv",
    about: "A CRM export with full names in one column, mixed dates and duplicates.",
  },
  {
    name: "messy_crm_next_month",
    file: "messy_crm_next_month.csv",
    about: "The same columns a month later. Run it second, and it needs no questions.",
  },
  {
    name: "events_export",
    file: "events_export.xlsx",
    about: "An event list with title rows, European numbers and local phone numbers.",
  },
];

/** The generated client has no type for form data, so the upload is an ordinary request. */
async function upload(file: File): Promise<ImportView> {
  const body = new FormData();
  body.set("file", file);
  const response = await fetch("/api/v1/imports", { method: "POST", body }).catch(() => null);
  const answer: unknown = await response?.json().catch(() => null);
  if (!response?.ok) throw toCallError(answer);
  return answer as ImportView;
}

export function Start() {
  const router = useRouter();
  const input = useId();
  const [dragging, setDragging] = useState(false);
  const start = useMutation({
    mutationFn: (chosen: Sample | File) =>
      chosen instanceof File ? upload(chosen) : call(createImport({ body: { sample: chosen } })),
    onSuccess: (view) => router.push(`/imports/${view.id}`),
  });
  // Stays busy after success, until the next page is there
  const busy = start.isPending || start.isSuccess;

  function drop(event: DragEvent) {
    event.preventDefault();
    setDragging(false);
    const file = event.dataTransfer.files[0];
    if (file && !busy) start.mutate(file);
  }

  return (
    <section aria-label="Start an import" className="grid gap-8" aria-busy={busy}>
      {start.isError && (
        <Notice tone="alarm">
          {start.error instanceof CallError ? start.error.message : "That did not work."}
        </Notice>
      )}
      <div className="grid gap-4">
        <h2 className="font-semibold text-xl">Try a sample file</h2>
        <ul className="grid gap-3 md:grid-cols-3">
          {SAMPLES.map((sample) => (
            <li key={sample.name}>
              <button
                type="button"
                disabled={busy}
                onClick={() => start.mutate(sample.name)}
                className="panel grid h-full w-full cursor-pointer content-start gap-2 p-4 text-left hover:border-accent disabled:cursor-wait"
              >
                <span className="break-all font-mono font-semibold text-accent text-sm">
                  {sample.file}
                </span>
                <span className="text-soft">{sample.about}</span>
              </button>
            </li>
          ))}
        </ul>
      </div>
      <div className="grid gap-4">
        <h2 className="font-semibold text-xl">Or use your own file</h2>
        {/* biome-ignore lint/a11y/noStaticElementInteractions: dropping is an extra. The input inside does the same by keyboard */}
        <div
          onDragOver={(event) => {
            event.preventDefault();
            setDragging(true);
          }}
          onDragLeave={() => setDragging(false)}
          onDrop={drop}
          className={`grid gap-4 rounded-lg border-2 border-dashed p-6 ${
            dragging ? "border-accent bg-tint" : "border-line bg-panel"
          }`}
        >
          <label htmlFor={input} className="flex items-center gap-2 font-medium">
            <FileUp aria-hidden="true" className="size-5 shrink-0 text-accent" />
            Drop a CSV, TSV or Excel (.xlsx) file here, or choose one
          </label>
          <input
            id={input}
            type="file"
            accept=".csv,.tsv,.xlsx"
            disabled={busy}
            onChange={(event) => {
              const file = event.target.files?.[0];
              if (file) start.mutate(file);
              // Choosing the same file again must count as a new choice
              event.target.value = "";
            }}
            className="max-w-full file:mr-4 file:min-h-11 file:cursor-pointer file:rounded-md file:border-0 file:bg-accent file:px-4 file:font-medium file:text-on-accent"
          />
          <p className="max-w-prose text-soft">
            Use sample data, not real customer data. Column names and sample values go to an AI
            provider. Files are deleted after 24 hours.
          </p>
        </div>
      </div>
      <p role="status" className="sr-only">
        {busy ? "Starting the import" : ""}
      </p>
    </section>
  );
}
