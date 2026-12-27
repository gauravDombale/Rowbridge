/**
 * Plays the demo from the README and saves a picture of every step, with how long to show it.
 * Needs `make dev` with LLM_MODE=fake. Usage: node e2e/record-demo.mts <folder>
 */
import { writeFileSync } from "node:fs";
import { chromium, type Locator } from "@playwright/test";

const folder = process.argv[2];
if (!folder) throw new Error("Name the folder for the pictures.");

const browser = await chromium.launch();
const page = await browser.newPage({ viewport: { width: 1100, height: 720 } });
const frames: { file: string; seconds: number; text: string }[] = [];

async function show(text: string, seconds: number, target?: Locator) {
  if (target) {
    await target.evaluate((element) => {
      window.scrollTo({ top: element.getBoundingClientRect().top + window.scrollY - 24 });
    });
  }
  // The badge of Next.js's development server
  await page.addStyleTag({ content: "nextjs-portal { display: none; }" });
  await page.waitForTimeout(400);
  const file = `${String(frames.length).padStart(2, "0")}.png`;
  await page.screenshot({ path: `${folder}/${file}` });
  frames.push({ file, seconds, text });
}

async function choose(name: string) {
  await page.goto("http://localhost:3000/");
  await page.getByRole("button", { name: new RegExp(`^${name}\\.`) }).click();
}

const heading = (name: string | RegExp) => page.getByRole("heading", { name });

await page.goto("http://localhost:3000/");
await heading(/Messy contact files in/).waitFor();
await show("Choose a messy file: joined names, mixed dates", 5);

await choose("messy_crm");
const question = heading("One question about this file");
await question.waitFor();
await show("It asks only what the file cannot tell: day or month first?", 6, question);
await page.getByRole("radio", { name: /month first/ }).check();
await show("One answer is enough", 3);
await page.getByRole("button", { name: "Continue" }).click();

await heading("59 clean contacts").waitFor();
await show("59 clean contacts", 4, page.getByRole("heading", { level: 1 }));
const mapping = page.getByRole("region", { name: "How the columns were read" });
await show("Each column: source, reason, before and after", 7, mapping);
await show("Dates in several formats become one", 6, mapping.getByRole("listitem").nth(6));

const load = page.getByRole("button", { name: "Load", exact: true });
await show("Load the contacts", 3, load);
await load.click();
await page.getByText("59 new, 0 already there, 0 refused.").waitFor();
await show("59 new contacts", 4);
await page.getByRole("button", { name: "Load again" }).click();
await page.getByText("0 new, 59 already there, 0 refused.").waitFor();
await show("Load again: nothing is doubled", 5);

await choose("messy_crm_next_month");
await heading("25 clean contacts").waitFor();
await page.getByText(/no AI was needed/).waitFor();
await show("Next month's file: no question, no AI", 5, page.getByRole("heading", { level: 1 }));

await page.goto("http://localhost:3000/results");
const table = page.getByRole("region", { name: "Comparison of the systems" });
await table.waitFor();
await show("How often it is wrong, beside simpler ways", 7, table);
await show("And the files it got most wrong", 5, heading(/worst|most wrong/i));

writeFileSync(`${folder}/frames.json`, JSON.stringify(frames, null, 1));
await browser.close();
