import { test, expect } from "@playwright/test";

/* OMPMM-036 regression: ticking one task checkbox in the Daily Sitrep preview
   must leave every other checkbox enabled, and each tick must persist. */

test("sitrep: ticking checkboxes one after another keeps them all enabled", async ({ page }) => {
  const date = new Date().toISOString().slice(0, 10);
  const res = await page.request.put("/api/sitrep", {
    data: { date, content: "# Ticks\n\n- [ ] alpha\n- [ ] beta\n- [ ] gamma\n" },
  });
  expect(res.ok()).toBeTruthy();

  await page.goto("/#/brief");
  await page.waitForLoadState("networkidle");
  const boxes = page.locator(".sitrep-md input[type=checkbox]");
  await expect(boxes).toHaveCount(3);

  await boxes.nth(0).click();
  await expect(boxes.nth(0)).toBeChecked();
  await expect(boxes.nth(1)).toBeEnabled();
  await expect(boxes.nth(2)).toBeEnabled();

  await boxes.nth(1).click();
  await expect(boxes.nth(1)).toBeChecked();
  await expect(boxes.nth(0)).toBeChecked();
  await expect(boxes.nth(2)).toBeEnabled();

  await boxes.nth(2).click();
  await expect(boxes.nth(2)).toBeChecked();

  const saved = await (await page.request.get(`/api/sitrep?date=${date}`)).json();
  expect(saved.content).toBe("# Ticks\n\n- [x] alpha\n- [x] beta\n- [x] gamma\n");
});

test("sitrep: hide-done toggle hides checked items but keeps the source", async ({ page }) => {
  const date = new Date().toISOString().slice(0, 10);
  const res = await page.request.put("/api/sitrep", {
    data: { date, content: "# Filter\n\n- [x] done-one\n- [ ] open-one\n- [x] done-two\n- [ ] open-two\n" },
  });
  expect(res.ok()).toBeTruthy();

  await page.goto("/#/brief");
  await page.waitForLoadState("networkidle");
  const boxes = page.locator(".sitrep-md input[type=checkbox]");
  await expect(boxes).toHaveCount(4);

  await page.getByRole("button", { name: "hide done" }).click();
  await expect(boxes.nth(0)).toBeHidden();
  await expect(boxes.nth(1)).toBeVisible();
  await expect(boxes.nth(2)).toBeHidden();
  await expect(boxes.nth(3)).toBeVisible();

  /* ticking a visible item hides it too; unchecked siblings stay clickable */
  await boxes.nth(3).click();
  await expect(boxes.nth(3)).toBeHidden();
  const saved = await (await page.request.get(`/api/sitrep?date=${date}`)).json();
  expect(saved.content).toBe("# Filter\n\n- [x] done-one\n- [ ] open-one\n- [x] done-two\n- [x] open-two\n");

  /* toggling off brings everything back */
  await page.getByRole("button", { name: "hide done" }).click();
  await expect(boxes.nth(0)).toBeVisible();
  await expect(boxes.nth(3)).toBeVisible();

  /* toggle back on: the preference survives a reload */
  await page.getByRole("button", { name: "hide done" }).click();
  await page.reload();
  await page.waitForLoadState("networkidle");
  await expect(boxes).toHaveCount(4);
  await expect(boxes.nth(0)).toBeHidden();
});
