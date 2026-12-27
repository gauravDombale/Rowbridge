import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { Start } from "@/components/start";
import { ID, mockApi, refusal, show, view } from "./helpers";

const push = vi.fn();
vi.mock("next/navigation", () => ({ useRouter: () => ({ push }) }));

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  push.mockReset();
});

const file = () => new File(["a,b\n1,2"], "mine.csv", { type: "text/csv" });

test("starts a sample", async () => {
  const seen = mockApi({ "POST /imports": () => Response.json(view(), { status: 202 }) });
  show(<Start />);
  fireEvent.click(screen.getByRole("button", { name: /^messy_crm\.csv/ }));
  await waitFor(() => expect(push).toHaveBeenCalledWith(`/imports/${ID}`));
  expect(seen[0]?.body).toEqual({ sample: "messy_crm" });
});

test("uploads a chosen file, once", async () => {
  const seen = mockApi({ "POST /imports": () => Response.json(view(), { status: 202 }) });
  show(<Start />);
  const input = screen.getByLabelText(/Drop a CSV, TSV or Excel/);
  expect(input.getAttribute("accept")).toBe(".csv,.tsv,.xlsx");
  fireEvent.change(input, { target: { files: [file()] } });
  await waitFor(() => expect(push).toHaveBeenCalledOnce());
  expect(seen).toHaveLength(1);
  expect(seen.map(({ body }) => (body as FormData).get("file"))).toEqual([expect.any(File)]);
  expect(input.hasAttribute("disabled")).toBe(true);
});

test("uploads a dropped file", async () => {
  mockApi({ "POST /imports": () => Response.json(view(), { status: 202 }) });
  show(<Start />);
  const zone = screen.getByText(/Drop a CSV, TSV or Excel/).parentElement as HTMLElement;
  fireEvent.drop(zone, { dataTransfer: { files: [file()] } });
  await waitFor(() => expect(push).toHaveBeenCalledOnce());
});

test("shows why a file was refused, and lets the person try again", async () => {
  mockApi({ "POST /imports": () => refusal("file_too_large", "The file is over 2 MB.", 413) });
  show(<Start />);
  fireEvent.change(screen.getByLabelText(/Drop a CSV, TSV or Excel/), {
    target: { files: [file()] },
  });
  expect((await screen.findByRole("alert")).textContent).toBe("The file is over 2 MB.");
  expect(screen.getByLabelText(/Drop a CSV, TSV or Excel/).hasAttribute("disabled")).toBe(false);
});

test("says when only a proxy answers", async () => {
  mockApi({ "POST /imports": () => new Response("Bad Gateway", { status: 502 }) });
  show(<Start />);
  fireEvent.click(screen.getByRole("button", { name: /^events_export/ }));
  expect((await screen.findByRole("alert")).textContent).toContain("The server is not answering");
});

test("says where the data goes before anything is sent", () => {
  show(<Start />);
  expect(screen.getByText(/Use sample data, not real customer data/)).toBeDefined();
});
