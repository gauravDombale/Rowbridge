"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { AlertDialog } from "radix-ui";
import { LoadPanel } from "@/components/load-panel";
import { Mapping } from "@/components/mapping";
import { Notice } from "@/components/notice";
import { Questions } from "@/components/questions";
import { Rows } from "@/components/rows";
import { deleteImport, getImport, type ImportView } from "@/lib/api";
import { CallError, call } from "@/lib/calls";
import { finishedSteps, isWorking, STATUS_TEXT, STEPS } from "@/lib/import-status";

const HAS_ROWS: ReadonlySet<ImportView["status"]> = new Set([
  "ready",
  "loading",
  "loaded",
  "partly_loaded",
]);

export function ImportPage({ id }: { id: string }) {
  const client = useQueryClient();
  const queryKey = ["import", id];
  const query = useQuery({
    queryKey,
    queryFn: () => call(getImport({ path: { import_id: id } })),
    // Only asks again while there is something to wait for
    refetchInterval: ({ state }) => (state.data && isWorking(state.data.status) ? 1000 : false),
    retry: (count, error) => count < 3 && error instanceof CallError && error.code === "offline",
  });
  const view = query.data;

  if (!view) {
    if (query.isPending) return <p role="status">Opening the import…</p>;
    return <Gone message={query.error?.message} onRetry={() => query.refetch()} />;
  }
  const update = (next: ImportView) => client.setQueryData(queryKey, next);

  return (
    <div className="grid gap-8">
      <Heading view={view} />
      <Progress view={view} />
      {query.isError && <Notice>{query.error.message}</Notice>}
      {!view.uses_ai && (
        <Notice>
          This server runs without AI. The samples use saved answers, and other files are matched by
          their column names only.
        </Notice>
      )}
      {view.warnings.length > 0 && (
        <Notice>
          <ul className="grid gap-1">
            {view.warnings.map((warning) => (
              <li key={warning.message}>{warning.message}</li>
            ))}
          </ul>
        </Notice>
      )}
      {view.error && <Notice tone="alarm">{view.error.message}</Notice>}
      {view.status === "waiting" && (
        // A new round of questions starts with an empty form
        <Questions key={view.questions[0]?.id} view={view} onAnswered={update} />
      )}
      {HAS_ROWS.has(view.status) && (
        <>
          <LoadPanel view={view} onChange={update} />
          <Rows view={view} onEdited={() => client.invalidateQueries({ queryKey })} />
        </>
      )}
      {view.mappings.length > 0 && view.status !== "expired" && (
        <Mapping view={view} onChange={update} />
      )}
    </div>
  );
}

function Gone({ message, onRetry }: { message?: string; onRetry: () => void }) {
  return (
    <div className="grid justify-items-start gap-4">
      <h1 className="font-semibold text-3xl">This import cannot be shown</h1>
      <Notice tone="alarm">{message ?? "Something went wrong."}</Notice>
      <div className="flex flex-wrap gap-3">
        <button type="button" className="button-quiet" onClick={onRetry}>
          Try again
        </button>
        <Link href="/" className="button">
          Start a new import
        </Link>
      </div>
    </div>
  );
}

function Heading({ view }: { view: ImportView }) {
  const expires = new Date(view.expires_at);
  return (
    <div className="flex flex-wrap items-start justify-between gap-4">
      <div className="grid min-w-0 gap-1">
        <h1 className="break-all font-semibold text-3xl tracking-tight">{view.file_name}</h1>
        <p className="text-soft">
          {view.row_count} rows
          {view.skipped_rows > 0 && `, ${view.skipped_rows} rows above the headers left out`}
          {view.status !== "expired" &&
            `. Deleted ${expires.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" })}`}
        </p>
        <p className="text-soft">{aiUse(view)}</p>
      </div>
      <DeleteButton view={view} />
    </div>
  );
}

function aiUse(view: ImportView): string | null {
  if (view.reused_recipe) {
    return "You accepted a mapping for these columns before, so no AI was needed.";
  }
  if (!view.uses_ai || view.cost.calls === 0) return null;
  const calls = view.cost.calls === 1 ? "1 AI call" : `${view.cost.calls} AI calls`;
  return `${calls}, $${view.cost.usd.toFixed(3)}`;
}

function DeleteButton({ view }: { view: ImportView }) {
  const router = useRouter();
  const client = useQueryClient();
  const remove = useMutation({
    mutationFn: async () => {
      // An empty reply is a success here, so only the error matters
      const { error } = await deleteImport({ path: { import_id: view.id } });
      if (error) await call(Promise.resolve({ error }));
    },
    onSuccess: () => {
      router.push("/");
      client.removeQueries({ queryKey: ["import", view.id] });
    },
  });
  return (
    <AlertDialog.Root>
      <AlertDialog.Trigger className="button-quiet">Delete</AlertDialog.Trigger>
      <AlertDialog.Portal>
        <AlertDialog.Overlay className="fixed inset-0 bg-black/50" />
        <AlertDialog.Content className="panel fixed top-1/2 left-1/2 grid w-[min(28rem,calc(100vw-2rem))] -translate-x-1/2 -translate-y-1/2 gap-4 p-6">
          <AlertDialog.Title className="font-semibold text-xl">
            Delete this import?
          </AlertDialog.Title>
          <AlertDialog.Description className="text-soft">
            The file, its rows and your answers are deleted now. Contacts that you loaded stay where
            they are.
          </AlertDialog.Description>
          {remove.isError && <Notice tone="alarm">{remove.error.message}</Notice>}
          <div className="flex flex-wrap justify-end gap-3">
            <AlertDialog.Cancel className="button-quiet">Keep it</AlertDialog.Cancel>
            <button
              type="button"
              className="button"
              disabled={remove.isPending}
              onClick={() => remove.mutate()}
            >
              Delete now
            </button>
          </div>
        </AlertDialog.Content>
      </AlertDialog.Portal>
    </AlertDialog.Root>
  );
}

function Progress({ view }: { view: ImportView }) {
  const done = finishedSteps(view.status);
  return (
    <section aria-label="Progress" className="grid gap-3">
      <ol className="grid grid-cols-4 gap-2 text-sm">
        {STEPS.map((step, index) => (
          <li
            key={step}
            aria-current={index === done ? "step" : undefined}
            className={`border-t-4 pt-2 ${
              index < done ? "border-accent" : "border-line text-soft"
            } ${index === done ? "font-semibold text-ink" : ""}`}
          >
            {step}
            {index < done && <span className="sr-only">, done</span>}
          </li>
        ))}
      </ol>
      <p role="status" className="flex items-center gap-2 font-medium">
        {isWorking(view.status) && (
          <span
            aria-hidden="true"
            className="size-3 rounded-full bg-accent motion-safe:animate-pulse"
          />
        )}
        {STATUS_TEXT[view.status]}
      </p>
    </section>
  );
}
