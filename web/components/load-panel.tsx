"use client";

import { useMutation } from "@tanstack/react-query";
import { Download } from "lucide-react";
import { useId, useState } from "react";
import { Notice } from "@/components/notice";
import { type Destination, type ImportView, type LoadView, loadImport } from "@/lib/api";
import { call } from "@/lib/calls";

const DESTINATION_NAMES: Record<Destination, string> = {
  postgres: "Rowbridge's own contact table",
  hubspot: "HubSpot",
};

export function LoadPanel({
  view,
  onChange,
}: {
  view: ImportView;
  onChange: (view: ImportView) => void;
}) {
  const load = useMutation({
    mutationFn: ({ destination, token }: { destination: Destination; token?: string }) =>
      call(
        loadImport({
          path: { import_id: view.id },
          body: { destination },
          headers: token ? { Authorization: `Bearer ${token}` } : undefined,
        }),
      ),
    onSuccess: onChange,
  });
  const count = (name: string) => view.counts[name] ?? 0;
  const loadable = count("ready") + count("loaded") + count("load_failed");
  const busy = load.isPending || view.status === "loading";

  return (
    <section aria-labelledby="load-title" className="panel grid gap-4 p-4 sm:p-6">
      <h2 id="load-title" className="font-semibold text-2xl">
        {loadable === 1 ? "1 clean contact" : `${loadable} clean contacts`}
      </h2>
      {view.last_load && view.last_load.status !== "running" && (
        <LoadResult load={view.last_load} />
      )}
      {load.isError && <Notice tone="alarm">{load.error.message}</Notice>}
      {loadable > 0 ? (
        <div className="flex flex-wrap gap-3">
          <button
            type="button"
            className="button"
            disabled={busy}
            onClick={() => load.mutate({ destination: "postgres" })}
          >
            {busy ? "Loading…" : view.last_load ? "Load again" : "Load"}
          </button>
          <a href={`/api/v1/imports/${view.id}/export.csv`} download className="button-quiet">
            <Download aria-hidden="true" className="size-4" />
            Export as CSV
          </a>
        </div>
      ) : (
        <p>No row is ready yet. Fix the rows below, or change a column.</p>
      )}
      {view.hubspot_enabled && loadable > 0 && (
        <OwnerLoad busy={busy} onLoad={(token) => load.mutate({ destination: "hubspot", token })} />
      )}
      <p className="text-soft">
        Contacts are matched by email, so loading twice adds nothing twice.
      </p>
    </section>
  );
}

function LoadResult({ load }: { load: LoadView }) {
  return (
    <p>
      Sent {load.sent} to {DESTINATION_NAMES[load.destination]}: {load.created} new, {load.updated}{" "}
      already there, {load.failed} refused.
    </p>
  );
}

/** The token stays in this component's memory. It is never stored, and a reload forgets it. */
function OwnerLoad({ busy, onLoad }: { busy: boolean; onLoad: (token: string) => void }) {
  const field = useId();
  const [token, setToken] = useState("");
  return (
    <details className="border-line border-t pt-4">
      <summary className="min-h-11 cursor-pointer py-2 font-medium">
        Load into HubSpot, for the owner only
      </summary>
      <form
        onSubmit={(event) => {
          event.preventDefault();
          if (token) onLoad(token);
        }}
        className="flex flex-wrap items-end gap-3 pt-2"
      >
        <div className="grid min-w-0 flex-1 basis-60 gap-1">
          <label htmlFor={field} className="font-medium">
            Admin token
          </label>
          <input
            id={field}
            type="password"
            autoComplete="off"
            value={token}
            onChange={(event) => setToken(event.target.value)}
            className="field"
          />
        </div>
        <button type="submit" className="button-quiet" disabled={busy || !token}>
          Load into HubSpot
        </button>
      </form>
    </details>
  );
}
