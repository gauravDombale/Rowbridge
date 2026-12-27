"use client";

import { useInfiniteQuery, useMutation } from "@tanstack/react-query";
import { Dialog, Tabs } from "radix-ui";
import { type FormEvent, useState } from "react";
import { Notice } from "@/components/notice";
import {
  editRow,
  type ImportView,
  listRows,
  type MappingView,
  type RowState,
  type RowView,
} from "@/lib/api";
import { call } from "@/lib/calls";

const PAGE_SIZE = 25;

const TABS: { state: RowState; label: string; empty: string; always: boolean }[] = [
  { state: "ready", label: "Ready", empty: "No row is waiting to be loaded.", always: true },
  { state: "loaded", label: "Loaded", empty: "", always: false },
  { state: "load_failed", label: "Refused", empty: "", always: false },
  { state: "needs_fix", label: "Needs fixing", empty: "Nothing needs fixing.", always: true },
  { state: "duplicate", label: "Duplicates", empty: "No email appears twice.", always: true },
];

export function Rows({ view, onEdited }: { view: ImportView; onEdited: () => void }) {
  const tabs = TABS.filter((tab) => tab.always || (view.counts[tab.state] ?? 0) > 0);
  const first = tabs.find((tab) => (view.counts[tab.state] ?? 0) > 0) ?? tabs[0];
  const [chosen, setChosen] = useState<string | undefined>();
  const current = tabs.some((tab) => tab.state === chosen) ? chosen : first?.state;

  return (
    <section aria-labelledby="rows-title" className="grid gap-4">
      <h2 id="rows-title" className="font-semibold text-2xl">
        Rows
      </h2>
      <Tabs.Root value={current} onValueChange={setChosen} className="grid gap-4">
        <Tabs.List aria-label="Rows by state" className="flex flex-wrap gap-2">
          {tabs.map((tab) => (
            <Tabs.Trigger
              key={tab.state}
              value={tab.state}
              className="min-h-11 cursor-pointer rounded-md border border-line bg-panel px-4 data-[state=active]:border-accent data-[state=active]:bg-tint data-[state=active]:font-semibold"
            >
              {tab.label} <span className="tabular-nums">{view.counts[tab.state] ?? 0}</span>
            </Tabs.Trigger>
          ))}
        </Tabs.List>
        {tabs.map((tab) => (
          <Tabs.Content key={tab.state} value={tab.state}>
            <RowList view={view} tab={tab} onEdited={onEdited} />
          </Tabs.Content>
        ))}
      </Tabs.Root>
    </section>
  );
}

function RowList({
  view,
  tab,
  onEdited,
}: {
  view: ImportView;
  tab: (typeof TABS)[number];
  onEdited: () => void;
}) {
  const query = useInfiniteQuery({
    // The counts change whenever rows move, and then the lists are read again
    queryKey: ["rows", view.id, tab.state, view.status, view.counts],
    queryFn: ({ pageParam }) =>
      call(
        listRows({
          path: { import_id: view.id },
          query: { status: [tab.state], cursor: pageParam, limit: PAGE_SIZE },
        }),
      ),
    initialPageParam: 0,
    getNextPageParam: (page) => page.next_cursor,
    placeholderData: (previous) => previous,
  });

  if (query.isPending) return <p role="status">Reading the rows…</p>;
  if (query.isError) {
    return (
      <div className="grid justify-items-start gap-3">
        <Notice tone="alarm">{query.error.message}</Notice>
        <button type="button" className="button-quiet" onClick={() => query.refetch()}>
          Try again
        </button>
      </div>
    );
  }
  const rows = query.data.pages.flatMap((page) => page.rows);
  if (rows.length === 0) return <p className="text-soft">{tab.empty}</p>;
  const canEdit = view.status !== "loading";

  return (
    <div className="grid justify-items-start gap-4">
      {tab.state === "needs_fix" ? (
        <ul className="grid w-full gap-3">
          {rows.map((row) => (
            <li key={row.id} className="panel p-4">
              <RowForm
                view={view}
                row={row}
                fields={view.mappings.filter((mapping) => mapping.target in row.errors)}
                disabled={!canEdit}
                onSaved={onEdited}
              />
            </li>
          ))}
        </ul>
      ) : (
        <RowTable view={view} rows={rows} canEdit={canEdit} onEdited={onEdited} />
      )}
      {query.hasNextPage && (
        <button
          type="button"
          className="button-quiet"
          disabled={query.isFetchingNextPage}
          onClick={() => query.fetchNextPage()}
        >
          Show more
        </button>
      )}
    </div>
  );
}

function RowTable({
  view,
  rows,
  canEdit,
  onEdited,
}: {
  view: ImportView;
  rows: RowView[];
  canEdit: boolean;
  onEdited: () => void;
}) {
  const showNote = rows.some((row) => row.duplicate_of_row !== null || row.load_note !== null);
  return (
    // biome-ignore lint/a11y/useSemanticElements: a scroll area has no element of its own
    <div
      role="region"
      aria-label="Rows, scrolls sideways"
      // biome-ignore lint/a11y/noNoninteractiveTabindex: a scroll area has to be reachable by keyboard
      tabIndex={0}
      // "relative" keeps the hidden "Edit" heading inside, or it would widen the whole page
      className="panel relative max-w-full overflow-x-auto"
    >
      <table className="text-left text-sm">
        <thead className="border-line border-b">
          <tr>
            <th scope="col" className="px-3 py-3">
              Row
            </th>
            {showNote && (
              <th scope="col" className="px-3 py-3">
                Note
              </th>
            )}
            {view.mappings.map((mapping) => (
              <th key={mapping.target} scope="col" className="whitespace-nowrap px-3 py-3">
                {mapping.label}
              </th>
            ))}
            <th scope="col" className="px-3 py-3">
              <span className="sr-only">Edit</span>
            </th>
          </tr>
        </thead>
        <tbody className="divide-y divide-line">
          {rows.map((row) => (
            <tr key={row.id}>
              <th scope="row" className="px-3 py-2 font-normal text-soft tabular-nums">
                {row.row_number}
              </th>
              {showNote && (
                <td className="min-w-48 px-3 py-2">
                  {row.load_note ??
                    (row.duplicate_of_row !== null && `Same email as row ${row.duplicate_of_row}`)}
                </td>
              )}
              {view.mappings.map((mapping) => (
                <td key={mapping.target} className="whitespace-nowrap px-3 py-2 font-mono">
                  {row.clean[mapping.target]}
                </td>
              ))}
              <td className="px-3 py-1">
                {canEdit && <RowDialog view={view} row={row} onEdited={onEdited} />}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function RowDialog({
  view,
  row,
  onEdited,
}: {
  view: ImportView;
  row: RowView;
  onEdited: () => void;
}) {
  const [open, setOpen] = useState(false);
  return (
    <Dialog.Root open={open} onOpenChange={setOpen}>
      <Dialog.Trigger
        aria-label={`Edit row ${row.row_number}`}
        className="min-h-11 cursor-pointer px-2 text-accent underline underline-offset-4"
      >
        Edit
      </Dialog.Trigger>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 bg-black/50" />
        <Dialog.Content
          aria-describedby={undefined}
          className="panel fixed top-1/2 left-1/2 grid max-h-[calc(100dvh-2rem)] w-[min(36rem,calc(100vw-2rem))] -translate-x-1/2 -translate-y-1/2 gap-4 overflow-y-auto p-6"
        >
          <Dialog.Title className="font-semibold text-xl">Edit row {row.row_number}</Dialog.Title>
          <RowForm
            view={view}
            row={row}
            fields={view.mappings}
            onSaved={() => {
              setOpen(false);
              onEdited();
            }}
          >
            <Dialog.Close className="button-quiet">Cancel</Dialog.Close>
          </RowForm>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}

/** What the file says for this field, before cleaning. */
function original(row: RowView, mapping: MappingView): string {
  return mapping.source_columns
    .map((column) => row.source[column])
    .filter(Boolean)
    .join(" ");
}

function RowForm({
  view,
  row,
  fields,
  disabled = false,
  onSaved,
  children,
}: {
  view: ImportView;
  row: RowView;
  fields: MappingView[];
  disabled?: boolean;
  onSaved: () => void;
  children?: React.ReactNode;
}) {
  const save = useMutation({
    mutationFn: (clean: Record<string, string>) =>
      call(editRow({ path: { import_id: view.id, row_id: row.id }, body: { clean } })),
    onSuccess: onSaved,
  });

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    save.mutate(
      Object.fromEntries(fields.map(({ target }) => [target, String(form.get(target) ?? "")])),
    );
  }

  const name = [row.clean.first_name, row.clean.last_name].filter(Boolean).join(" ");
  return (
    <form
      onSubmit={submit}
      aria-label={`Row ${row.row_number}`}
      className="grid items-start gap-4 sm:grid-cols-2"
    >
      {fields.length < view.mappings.length && (
        <p className="sm:col-span-2">
          <span className="font-semibold">Row {row.row_number}</span>
          {name && <span className="text-soft">, {name}</span>}
        </p>
      )}
      {fields.map((mapping) => (
        <RowField key={mapping.target} row={row} mapping={mapping} />
      ))}
      {save.isError && (
        <div className="sm:col-span-2">
          <Notice tone="alarm">{save.error.message}</Notice>
        </div>
      )}
      <div className="flex gap-3 sm:col-span-2">
        <button type="submit" className="button" disabled={disabled || save.isPending}>
          Save
        </button>
        {children}
      </div>
    </form>
  );
}

function RowField({ row, mapping }: { row: RowView; mapping: MappingView }) {
  const id = `${row.id}-${mapping.target}`;
  const error = row.errors[mapping.target];
  const before = original(row, mapping);
  return (
    <div className="grid min-w-0 gap-1">
      <label htmlFor={id} className="font-medium">
        {mapping.label}
      </label>
      <input
        id={id}
        name={mapping.target}
        defaultValue={row.clean[mapping.target] ?? (error ? before : "")}
        aria-invalid={Boolean(error)}
        aria-describedby={`${id}-about`}
        autoComplete="off"
        className="field font-mono"
      />
      <p id={`${id}-about`} className="break-words text-sm">
        {error && <span className="text-alarm">{error}. </span>}
        {before && <span className="text-soft">In your file: {before}</span>}
      </p>
    </div>
  );
}
