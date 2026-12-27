import { render } from "@testing-library/react";
import type { ReactElement } from "react";
import { vi } from "vitest";
import { Providers } from "@/components/providers";
import type { ImportView, MappingView, QuestionView, RowView } from "@/lib/api";
import { client } from "@/lib/api/client.gen";

// Browsers resolve "/api/..." against the page address. Node needs the whole address
client.setConfig({ baseUrl: window.location.origin });

export const ID = "0198f000-0000-7000-8000-000000000001";

export type Request = { method: string; path: string; body: unknown; headers: Headers };

/** Answers API calls. The first handler whose "METHOD /path" fits gives the reply. */
export function mockApi(handlers: Record<string, (request: Request) => unknown>): Request[] {
  const seen: Request[] = [];
  vi.stubGlobal("fetch", async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(
      input instanceof Request ? input.url : String(input),
      window.location.origin,
    );
    const method = input instanceof Request ? input.method : (init?.method ?? "GET");
    const text = input instanceof Request ? await input.text() : init?.body;
    const body = typeof text === "string" && text ? JSON.parse(text) : text;
    const headers = new Headers(input instanceof Request ? input.headers : init?.headers);
    const request = {
      method,
      path: url.pathname.replace("/api/v1", "") + url.search,
      body,
      headers,
    };
    seen.push(request);
    const match = Object.keys(handlers).find((key) => {
      const [wanted, path = ""] = key.split(" ");
      return wanted === method && request.path.startsWith(path);
    });
    if (!match) throw new Error(`no answer for ${method} ${request.path}`);
    const reply = handlers[match]?.(request);
    return reply instanceof Response ? reply : Response.json(reply);
  });
  return seen;
}

export function refusal(code: string, message: string, status = 422): Response {
  return Response.json({ error: { code, message, request_id: "r" } }, { status });
}

export function show(element: ReactElement) {
  return render(<Providers>{element}</Providers>);
}

export function mapping(changes: Partial<MappingView> = {}): MappingView {
  return {
    target: "email",
    label: "Email",
    required: true,
    op: { kind: "copy", source: "Mail" },
    source_columns: ["Mail"],
    change: "Copied",
    confidence: "high",
    evidence: 'The header is "Mail".',
    alternatives: [],
    examples: [{ before: "ANA@example.com", after: "ana@example.com" }],
    ...changes,
  };
}

export const NAME = mapping({
  target: "first_name",
  label: "First name",
  op: { kind: "copy", source: "Given" },
  source_columns: ["Given"],
});
export const COMPANY = mapping({
  target: "company",
  label: "Company",
  required: false,
  op: { kind: "unmapped" },
  source_columns: [],
  change: "Left empty",
  evidence: "",
  examples: [],
});

export function question(changes: Partial<QuestionView> = {}): QuestionView {
  return {
    id: "q1",
    kind: "date_order",
    target: "signup_date",
    target_label: "Signup date",
    text: "Is 03/04/2025 3 April or March 4?",
    detail: "Nothing in the file shows which comes first.",
    options: [
      { value: "day_first", label: "3 April (day first)", samples: [] },
      { value: "month_first", label: "March 4 (month first)", samples: [] },
    ],
    preselected: null,
    samples: ["03/04/2025", "2025-01-02"],
    values: [],
    code: null,
    examples: [],
    ...changes,
  };
}

function column(name: string) {
  return {
    name,
    position: 1,
    blank_share: 0,
    distinct_count: 1,
    samples: [],
    email_share: 0,
    phone_share: 0,
    number_share: 0,
    date_share: 0,
    date_order: null,
    currency_signs: [],
    distinct_values: [],
  };
}

export function view(changes: Partial<ImportView> = {}): ImportView {
  return {
    id: ID,
    file_name: "contacts.csv",
    file_kind: "csv",
    size_bytes: 100,
    row_count: 3,
    skipped_rows: 0,
    status: "ready",
    error: null,
    created_at: "2026-12-26T10:00:00Z",
    expires_at: "2026-12-27T10:00:00Z",
    reused_recipe: false,
    uses_ai: true,
    hubspot_enabled: false,
    counts: { ready: 2, needs_fix: 1 },
    profile: {
      row_count: 3,
      columns: ["Mail", "Given", "Firm"].map(column),
    } as unknown as ImportView["profile"],
    mappings: [mapping(), NAME, COMPANY],
    warnings: [],
    questions: [],
    cost: { calls: 1, input_tokens: 3000, output_tokens: 900, usd: 0.03 },
    last_load: null,
    ...changes,
  };
}

export function row(changes: Partial<RowView> = {}): RowView {
  return {
    id: "r1",
    row_number: 2,
    status: "ready",
    source: { Mail: "ANA@example.com", Given: "Ana", Firm: "Acme" },
    clean: { email: "ana@example.com", first_name: "Ana", company: null },
    errors: {},
    duplicate_of_row: null,
    load_note: null,
    ...changes,
  };
}
