"use client";

import { useMutation } from "@tanstack/react-query";
import { useState } from "react";
import { Notice } from "@/components/notice";
import { BeforeAfter } from "@/components/questions";
import { type ImportView, type MappingView, updateMappings } from "@/lib/api";
import { call } from "@/lib/calls";

const LEAVE_EMPTY = "";

/** Where each field comes from, what is done to it, and why. */
export function Mapping({
  view,
  onChange,
}: {
  view: ImportView;
  onChange: (view: ImportView) => void;
}) {
  const [editing, setEditing] = useState<string | null>(null);
  const change = useMutation({
    mutationFn: ({ target, column }: { target: string; column: string | null }) =>
      call(
        updateMappings({ path: { import_id: view.id }, body: { mappings: [{ target, column }] } }),
      ),
    onSuccess: (next) => {
      setEditing(null);
      onChange(next);
    },
  });
  const editable = view.status === "ready" || view.status === "needs_mapping";

  return (
    <section aria-labelledby="mapping-title" className="grid gap-4">
      <div className="grid gap-1">
        <h2 id="mapping-title" className="font-semibold text-2xl">
          How the columns were read
        </h2>
        {editable && (
          <p className="text-soft">
            Changing a column cleans every row again. Edits you made to single rows are lost.
          </p>
        )}
      </div>
      {change.isError && <Notice tone="alarm">{change.error.message}</Notice>}
      <ul className="panel divide-y divide-line">
        {view.mappings.map((mapping) => (
          <li
            key={mapping.target}
            className="grid gap-x-6 gap-y-3 p-4 md:grid-cols-[9rem_1fr_1fr_auto]"
          >
            <h3 className="font-semibold">
              {mapping.label}
              {mapping.required && (
                <span className="block font-normal text-soft text-sm">Needed</span>
              )}
            </h3>
            <Source mapping={mapping} />
            {mapping.examples.length > 0 ? (
              <BeforeAfter
                examples={mapping.examples}
                caption={`${mapping.label}, before and after`}
              />
            ) : (
              // Keeps the button in its column
              <div className="max-md:hidden" />
            )}
            {editable &&
              (editing === mapping.target ? (
                <ColumnMenu
                  mapping={mapping}
                  columns={view.profile?.columns.map((column) => column.name) ?? []}
                  busy={change.isPending}
                  onCancel={() => setEditing(null)}
                  onSave={(column) => change.mutate({ target: mapping.target, column })}
                />
              ) : (
                <button
                  type="button"
                  className="button-quiet self-start justify-self-start"
                  aria-label={`Change the column of ${mapping.label}`}
                  onClick={() => setEditing(mapping.target)}
                >
                  Change
                </button>
              ))}
          </li>
        ))}
      </ul>
    </section>
  );
}

function Source({ mapping }: { mapping: MappingView }) {
  return (
    <div className="grid min-w-0 content-start gap-1">
      {mapping.source_columns.length > 0 ? (
        <p className="break-words font-medium">{mapping.source_columns.join(" + ")}</p>
      ) : null}
      <p>{mapping.change}</p>
      {mapping.evidence && <p className="text-soft text-sm">{mapping.evidence}</p>}
    </div>
  );
}

function ColumnMenu({
  mapping,
  columns,
  busy,
  onSave,
  onCancel,
}: {
  mapping: MappingView;
  columns: string[];
  busy: boolean;
  onSave: (column: string | null) => void;
  onCancel: () => void;
}) {
  const [column, setColumn] = useState(mapping.source_columns[0] ?? LEAVE_EMPTY);
  return (
    <div className="grid content-start gap-2">
      <select
        // biome-ignore lint/a11y/noAutofocus: opened by the button this replaces, so focus stays in place
        autoFocus
        aria-label={`Column for ${mapping.label}`}
        className="field"
        value={column}
        onChange={(event) => setColumn(event.target.value)}
      >
        {columns.map((name) => (
          <option key={name} value={name}>
            {name}
          </option>
        ))}
        {!mapping.required && <option value={LEAVE_EMPTY}>None. Leave it empty</option>}
      </select>
      <div className="flex gap-2">
        <button
          type="button"
          className="button"
          disabled={busy}
          onClick={() => onSave(column === LEAVE_EMPTY ? null : column)}
        >
          Save
        </button>
        <button type="button" className="button-quiet" disabled={busy} onClick={onCancel}>
          Cancel
        </button>
      </div>
    </div>
  );
}
