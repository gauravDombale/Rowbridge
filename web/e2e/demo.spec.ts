import AxeBuilder from "@axe-core/playwright";
import { expect, type Page, test } from "@playwright/test";

/** No accessibility rule of any weight may be broken. */
async function expectAccessible(page: Page) {
  const { violations } = await new AxeBuilder({ page }).analyze();
  expect(violations).toEqual([]);
}

async function chooseSample(page: Page, name: string) {
  await page.goto("/");
  await page.getByRole("button", { name: new RegExp(`^${name}\\.`) }).click();
  await expect(page.getByRole("heading", { level: 1 })).toContainText(name);
}

test("the whole demo", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText(/Messy contact files in/);
  await expectAccessible(page);

  await chooseSample(page, "messy_crm");
  await expect(page.getByRole("heading", { name: "One question about this file" })).toBeVisible();
  await expectAccessible(page);
  await page.getByRole("radio", { name: /month first/ }).check();
  await page.getByRole("button", { name: "Continue" }).click();

  await expect(page.getByRole("heading", { name: "59 clean contacts" })).toBeVisible();
  const mapping = page.getByRole("region", { name: "How the columns were read" });
  await expect(mapping.getByRole("listitem")).toHaveCount(10);
  await expectAccessible(page);

  await page.getByRole("button", { name: "Load", exact: true }).click();
  await expect(page.getByText("59 new, 0 already there, 0 refused.")).toBeVisible();
  await page.getByRole("button", { name: "Load again" }).click();
  await expect(page.getByText("0 new, 59 already there, 0 refused.")).toBeVisible();

  await chooseSample(page, "messy_crm_next_month");
  await expect(page.getByRole("heading", { name: "25 clean contacts" })).toBeVisible();
  await expect(page.getByText(/no AI was needed/)).toBeVisible();
});

test("a wrong value is fixed, and the row becomes ready", async ({ page }) => {
  await chooseSample(page, "messy_crm");
  await page.getByRole("radio", { name: /month first/ }).check();
  await page.getByRole("button", { name: "Continue" }).click();
  await page.getByRole("tab", { name: /Needs fixing 1/ }).click();
  await expectAccessible(page);
  const email = page.getByRole("textbox", { name: "Email" });
  await email.fill((await email.inputValue()).replace(" at ", "@"));
  await page.getByRole("button", { name: "Save" }).click();
  await expect(page.getByText("Nothing needs fixing.")).toBeVisible();
  await expect(page.getByRole("heading", { name: "60 clean contacts" })).toBeVisible();
});

test("the demo works by keyboard alone", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: /^messy_crm\./ }).focus();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("heading", { name: "One question about this file" })).toBeVisible();
  await page.getByRole("radio", { name: /day first/ }).focus();
  await page.keyboard.press("Space");
  await page.keyboard.press("Tab");
  await page.keyboard.press("Enter");
  await expect(page.getByRole("heading", { name: "59 clean contacts" })).toBeVisible();
  await page.getByRole("tab", { name: /^Ready/ }).focus();
  await page.keyboard.press("ArrowRight");
  await expect(page.getByRole("tab", { name: /^Needs fixing/ })).toBeFocused();
});

test("nothing is wider than a phone", async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 740 });
  const overflow = () =>
    page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
  await chooseSample(page, "messy_crm");
  await page.getByRole("radio", { name: /month first/ }).check();
  expect(await overflow()).toBe(0);
  await page.getByRole("button", { name: "Continue" }).click();
  await expect(page.getByRole("heading", { name: "59 clean contacts" })).toBeVisible();
  expect(await overflow()).toBe(0);
  await page.goto("/results");
  await expect(page.getByRole("region", { name: "Comparison of the systems" })).toBeVisible();
  expect(await overflow()).toBe(0);
  await expectAccessible(page);
});

test("an unknown import says so", async ({ page }) => {
  await page.goto("/imports/0198f000-0000-7000-8000-000000000001");
  await expect(page.getByRole("heading", { name: "This import cannot be shown" })).toBeVisible();
});
