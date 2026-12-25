import { readFileSync } from "node:fs";

import { expect, test } from "@playwright/test";

const PASSWORD = "correct-horse-battery";

test("export the data of an organization, delete it and change one's mind", async ({ page }) => {
  const response = await page.request.post("/api/v1/auth/register", {
    headers: { "X-AgentForge-Client": "web" },
    data: { name: "Ada Lovelace", email: `e2e-data-${Date.now()}@example.com`, password: PASSWORD },
  });
  expect(response.ok(), await response.text()).toBe(true);
  const name = (await response.json()).memberships[0].organization_name;

  await page.goto("/settings");
  await page.getByRole("tab", { name: "Organization" }).click();

  await page.getByRole("button", { name: "Request export" }).click();
  const downloading = page.waitForEvent("download");
  await page.getByRole("button", { name: "Download" }).click({ timeout: 30_000 });
  const file = readFileSync(await (await downloading).path());
  expect(file.subarray(0, 4).toString("latin1")).toBe("PK\x03\x04");
  expect(file.includes("projects.jsonl")).toBe(true);

  await page.getByRole("button", { name: "Delete organization" }).click();
  const dialog = page.getByRole("dialog");
  const submit = dialog.getByRole("button", { name: "Delete organization" });
  await dialog.getByLabel(`Type ${name} to confirm`).fill("Another name");
  await dialog.getByLabel("Your password").fill("not-my-password");
  await submit.click();
  await expect(dialog.getByText("This is not the name of the organization.")).toBeVisible();
  await dialog.getByLabel(`Type ${name} to confirm`).fill(name);
  await submit.click();
  await expect(dialog.getByText("The password is incorrect.")).toBeVisible();
  await dialog.getByLabel("Your password").fill(PASSWORD);
  await submit.click();
  await expect(dialog).toBeHidden();

  // Everyone sees it on every page, and an owner can stop it there.
  await page.goto("/projects");
  const notice = page.getByText(`${name} and all of its data will be deleted after`);
  await expect(notice).toBeVisible();
  await page.getByRole("button", { name: "Keep it" }).click();
  await expect(notice).toBeHidden();
});
