import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, test, vi } from "vitest";
import { ImportPage } from "@/components/import-page";
import type { ImportView } from "@/lib/api";
import { ID, mapping, mockApi, question, refusal, row, show, view } from "./helpers";

const push = vi.fn();
vi.mock("next/navigation", () => ({ useRouter: () => ({ push }) }));

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  push.mockReset();
});

const noRows = () => ({ rows: [], next_cursor: null });

describe("progress", () => {
  test("asks every second while work is running, and stops when it is done", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const states: ImportView["status"][] = ["queued", "mapping", "ready"];
    const seen = mockApi({
      [`GET /imports/${ID}/rows`]: noRows,
      [`GET /imports/${ID}`]: () => view({ status: states.shift() ?? "ready" }),
    });
    const polls = () => seen.filter((request) => request.path === `/imports/${ID}`).length;
    show(<ImportPage id={ID} />);
    expect(await screen.findByText("Waiting for its turn")).toBeDefined();
    await vi.advanceTimersByTimeAsync(1000);
    expect(await screen.findByText("Working out which column is which")).toBeDefined();
    await vi.advanceTimersByTimeAsync(1000);
    expect(await screen.findByText("Ready to load")).toBeDefined();
    await vi.advanceTimersByTimeAsync(5000);
    expect(polls()).toBe(3);
  });

  test("says when an import does not exist", async () => {
    mockApi({
      "GET /imports": () =>
        refusal("not_found", "There is nothing here. It may have expired.", 404),
    });
    show(<ImportPage id={ID} />);
    expect((await screen.findByRole("alert")).textContent).toContain("It may have expired");
    expect(screen.getByRole("link", { name: "Start a new import" })).toBeDefined();
  });

  test("shows warnings, and that no AI is used", async () => {
    mockApi({
      [`GET /imports/${ID}/rows`]: noRows,
      "GET /imports": () =>
        view({ uses_ai: false, warnings: [{ target: "phone", message: "Phone was left empty." }] }),
    });
    show(<ImportPage id={ID} />);
    expect(await screen.findByText("Phone was left empty.")).toBeDefined();
    expect(screen.getByText(/runs without AI/)).toBeDefined();
    expect(screen.queryByText(/AI call/)).toBeNull();
  });
});

describe("questions", () => {
  test("sends the chosen answer", async () => {
    const seen = mockApi({
      [`POST /imports/${ID}/answers`]: () => view({ status: "mapping" }),
      "GET /imports": () => view({ status: "waiting", questions: [question()] }),
    });
    show(<ImportPage id={ID} />);
    const group = await screen.findByRole("group", { name: "Is 03/04/2025 3 April or March 4?" });
    expect(within(group).getByText(/03\/04\/2025 ·/)).toBeDefined();

    // Nothing is preselected, so an empty form cannot go out
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    expect(screen.getByRole("alert").textContent).toBe("Answer every question first.");
    expect(seen.filter((request) => request.method === "POST")).toEqual([]);

    fireEvent.click(screen.getByRole("radio", { name: "March 4 (month first)" }));
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    expect(await screen.findByText("Working out which column is which")).toBeDefined();
    expect(seen.find((request) => request.method === "POST")?.body).toEqual({
      answers: [{ question_id: "q1", value: "month_first" }],
    });
  });

  test("takes a meaning for every value, and null for none", async () => {
    const seen = mockApi({
      [`POST /imports/${ID}/answers`]: () => view({ status: "mapping" }),
      "GET /imports": () =>
        view({
          status: "waiting",
          questions: [
            question({
              kind: "value_meaning",
              text: "What do these values mean for the lifecycle stage?",
              values: ["Hot", "Old"],
              options: [{ value: "lead", label: "Lead", samples: [] }],
            }),
          ],
        }),
    });
    show(<ImportPage id={ID} />);
    fireEvent.change(await screen.findByRole("combobox", { name: 'What "Hot" means' }), {
      target: { value: "lead" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    expect(screen.getByRole("alert")).toBeDefined();
    fireEvent.change(screen.getByRole("combobox", { name: 'What "Old" means' }), {
      target: { value: "" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    await waitFor(() =>
      expect(seen.find((request) => request.method === "POST")?.body).toEqual({
        answers: [{ question_id: "q1", value: { Hot: "lead", Old: null } }],
      }),
    );
  });

  test("shows code with what it does before asking for approval", async () => {
    mockApi({
      "GET /imports": () =>
        view({
          status: "waiting",
          questions: [
            question({
              kind: "approve_code",
              text: "Approve this code for the company?",
              samples: [],
              code: "def transform(values): ...",
              examples: [{ before: "Acme (old)", after: "Acme" }],
            }),
          ],
        }),
    });
    show(<ImportPage id={ID} />);
    expect(await screen.findByText("def transform(values): ...")).toBeDefined();
    expect(screen.getByRole("cell", { name: "Acme (old)" })).toBeDefined();
  });

  test("keeps the form when the server refuses an answer", async () => {
    mockApi({
      [`POST /imports/${ID}/answers`]: () => refusal("invalid_answer", "Pick one of the choices."),
      "GET /imports": () =>
        view({ status: "waiting", questions: [question({ preselected: "day_first" })] }),
    });
    show(<ImportPage id={ID} />);
    fireEvent.click(await screen.findByRole("button", { name: "Continue" }));
    expect((await screen.findByRole("alert")).textContent).toBe("Pick one of the choices.");
    expect(screen.getByRole<HTMLInputElement>("radio", { name: /3 April/ }).checked).toBe(true);
  });
});

describe("mapping", () => {
  test("shows source, change, evidence and both values", async () => {
    mockApi({ [`GET /imports/${ID}/rows`]: noRows, "GET /imports": () => view() });
    show(<ImportPage id={ID} />);
    const section = await screen.findByRole("region", { name: "How the columns were read" });
    const [email] = within(section).getAllByRole("listitem");
    for (const text of ["Mail", "Copied", 'The header is "Mail".', "ANA@example.com"]) {
      expect(within(email as HTMLElement).getByText(text)).toBeDefined();
    }
  });

  test("changes the column of a field", async () => {
    const seen = mockApi({
      [`GET /imports/${ID}/rows`]: noRows,
      [`PUT /imports/${ID}/mappings`]: () => view({ status: "applying" }),
      "GET /imports": () => view(),
    });
    show(<ImportPage id={ID} />);
    fireEvent.click(await screen.findByRole("button", { name: "Change the column of Company" }));
    const menu = screen.getByRole("combobox", { name: "Column for Company" });
    fireEvent.change(menu, { target: { value: "Firm" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("Cleaning every row")).toBeDefined();
    expect(seen.find((request) => request.method === "PUT")?.body).toEqual({
      mappings: [{ target: "company", column: "Firm" }],
    });
  });

  test("does not offer to leave a needed field empty", async () => {
    mockApi({ [`GET /imports/${ID}/rows`]: noRows, "GET /imports": () => view() });
    show(<ImportPage id={ID} />);
    fireEvent.click(await screen.findByRole("button", { name: "Change the column of Email" }));
    expect(screen.queryByRole("option", { name: "None. Leave it empty" })).toBeNull();
  });
});

describe("rows", () => {
  const broken = row({
    id: "r2",
    row_number: 5,
    status: "needs_fix",
    source: { Mail: "bo at example.com", Given: "Bo" },
    clean: { email: null, first_name: "Bo", company: null },
    errors: { email: "Not an email address" },
  });

  test("a wrong value is fixed in place", async () => {
    let fixed = false;
    const seen = mockApi({
      [`GET /imports/${ID}/rows?status=needs_fix`]: () => ({
        rows: fixed ? [] : [broken],
        next_cursor: null,
      }),
      [`GET /imports/${ID}/rows`]: () => ({ rows: [row()], next_cursor: null }),
      "PATCH /imports": () => {
        fixed = true;
        return { ...broken, status: "ready", errors: {} };
      },
      "GET /imports": () => view(fixed ? { counts: { ready: 3 } } : {}),
    });
    show(<ImportPage id={ID} />);
    const tab = await screen.findByRole("tab", { name: "Needs fixing 1" });
    fireEvent.mouseDown(tab, { button: 0 });
    const input = await screen.findByRole<HTMLInputElement>("textbox", { name: "Email" });
    expect(input.value).toBe("bo at example.com");
    expect(input.getAttribute("aria-invalid")).toBe("true");
    expect(screen.getByText(/Not an email address/)).toBeDefined();
    fireEvent.change(input, { target: { value: "bo@example.com" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("Nothing needs fixing.")).toBeDefined();
    expect(seen.find((request) => request.method === "PATCH")).toMatchObject({
      method: "PATCH",
      path: `/imports/${ID}/rows/r2`,
      body: { clean: { email: "bo@example.com" } },
    });
  });

  test("a duplicate names the row it repeats, and more rows come on demand", async () => {
    mockApi({
      [`GET /imports/${ID}/rows?status=duplicate&cursor=9`]: () => ({
        rows: [row({ id: "r9", row_number: 12, status: "duplicate", duplicate_of_row: 3 })],
        next_cursor: null,
      }),
      [`GET /imports/${ID}/rows`]: () => ({
        rows: [row({ row_number: 9, status: "duplicate", duplicate_of_row: 2 })],
        next_cursor: 9,
      }),
      "GET /imports": () => view({ counts: { duplicate: 2 } }),
    });
    show(<ImportPage id={ID} />);
    expect(await screen.findByText("Same email as row 2")).toBeDefined();
    fireEvent.click(screen.getByRole("button", { name: "Show more" }));
    expect(await screen.findByText("Same email as row 3")).toBeDefined();
    expect(screen.queryByRole("button", { name: "Show more" })).toBeNull();
  });
});

describe("loading and deleting", () => {
  test("loads, says what happened, and can load again", async () => {
    let loaded = false;
    const after = view({
      status: "loaded",
      counts: { loaded: 2, needs_fix: 1 },
      last_load: {
        destination: "postgres",
        status: "loaded",
        sent: 2,
        created: 2,
        updated: 0,
        failed: 0,
      },
    });
    const seen = mockApi({
      [`GET /imports/${ID}/rows`]: noRows,
      [`POST /imports/${ID}/load`]: () => {
        loaded = true;
        return view({ status: "loading" });
      },
      "GET /imports": () => (loaded ? after : view()),
    });
    show(<ImportPage id={ID} />);
    fireEvent.click(await screen.findByRole("button", { name: "Load" }));
    expect(
      await screen.findByText(/2 new, 0 already there, 0 refused/, {}, { timeout: 3000 }),
    ).toBeDefined();
    expect(screen.getByRole("button", { name: "Load again" })).toBeDefined();
    expect(screen.getByRole("link", { name: "Export as CSV" }).getAttribute("href")).toBe(
      `/api/v1/imports/${ID}/export.csv`,
    );
    expect(seen.find((request) => request.method === "POST")?.body).toEqual({
      destination: "postgres",
    });
  });

  test("gives no numbers while a load is still running", async () => {
    const last_load = { destination: "postgres", status: "queued", sent: 0, created: 0 } as const;
    mockApi({
      [`GET /imports/${ID}/rows`]: noRows,
      "GET /imports": () =>
        view({ status: "loading", last_load: { ...last_load, updated: 0, failed: 0 } }),
    });
    show(<ImportPage id={ID} />);
    expect(await screen.findByRole("button", { name: "Loading…" })).toBeDefined();
    expect(screen.queryByText(/Sent 0/)).toBeNull();
  });

  test("offers no load when nothing is ready", async () => {
    mockApi({
      [`GET /imports/${ID}/rows`]: noRows,
      "GET /imports": () => view({ counts: { needs_fix: 3 }, mappings: [mapping()] }),
    });
    show(<ImportPage id={ID} />);
    expect(await screen.findByText(/No row is ready yet/)).toBeDefined();
    expect(screen.queryByRole("button", { name: "Load" })).toBeNull();
  });

  test("HubSpot is there for the owner only, with a token that is not kept", async () => {
    const tokens: (string | null)[] = [];
    mockApi({
      [`GET /imports/${ID}/rows`]: noRows,
      [`POST /imports/${ID}/load`]: ({ headers }) => {
        tokens.push(headers.get("Authorization"));
        return refusal("owner_only", "Only the owner can do this.", 403);
      },
      "GET /imports": () => view({ hubspot_enabled: true }),
    });
    show(<ImportPage id={ID} />);
    fireEvent.change(await screen.findByLabelText("Admin token"), { target: { value: "s3cret" } });
    fireEvent.click(screen.getByRole("button", { name: "Load into HubSpot" }));
    expect((await screen.findByRole("alert")).textContent).toBe("Only the owner can do this.");
    expect(tokens).toEqual(["Bearer s3cret"]);
    expect(Object.keys(localStorage).length + Object.keys(sessionStorage).length).toBe(0);
  });

  test("asks before it deletes", async () => {
    const seen = mockApi({
      [`GET /imports/${ID}/rows`]: noRows,
      "DELETE /imports": () => new Response(null, { status: 204 }),
      "GET /imports": () => view(),
    });
    show(<ImportPage id={ID} />);
    fireEvent.click(await screen.findByRole("button", { name: "Delete" }));
    const dialog = await screen.findByRole("alertdialog", { name: "Delete this import?" });
    expect(seen.some((request) => request.method === "DELETE")).toBe(false);
    fireEvent.click(within(dialog).getByRole("button", { name: "Delete now" }));
    await waitFor(() => expect(push).toHaveBeenCalledWith("/"));
  });
});
