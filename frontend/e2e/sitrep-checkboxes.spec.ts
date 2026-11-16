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
