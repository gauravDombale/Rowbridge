import type { ReactNode } from "react";

/** A short message that must not be missed. Errors are read out at once. */
export function Notice({
  tone = "note",
  children,
}: {
  tone?: "note" | "alarm";
  children: ReactNode;
}) {
  const colors = tone === "alarm" ? "bg-alarm-tint text-alarm" : "bg-note-tint text-note";
  return (
    <div role={tone === "alarm" ? "alert" : undefined} className={`rounded-md px-4 py-3 ${colors}`}>
      {children}
    </div>
  );
}
