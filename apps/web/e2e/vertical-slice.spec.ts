import { expect, test } from "@playwright/test";

test("register, create a project, connect a provider, build an agent, run it and view history", async ({
  page,
}) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));

  await page.goto("/");
  await expect(page).toHaveURL(/\/login$/);
  await page.getByRole("link", { name: "Create an account" }).click();
  await page.getByLabel("Name").fill("Ada Lovelace");
  await page.getByLabel("Email").fill(`e2e-${Date.now()}@example.com`);
  await page.getByLabel("Password").fill("correct-horse-battery");
  await page.getByRole("button", { name: "Create account" }).click();
  await expect(page.getByRole("heading", { name: "Run your first agent" })).toBeVisible();

  await page.getByRole("link", { name: /Create a project/ }).click();
  await page.getByRole("button", { name: "Create project" }).first().click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("Name").fill("Support");
  await dialog.getByRole("button", { name: "Create project" }).click();
  await expect(page.getByRole("link", { name: "Support" })).toBeVisible();

  await page.getByRole("link", { name: "Integrations" }).click();
  await page.getByRole("button", { name: "Connect provider" }).first().click();
  await dialog.getByRole("button", { name: "Connect" }).click();
  await expect(page.getByRole("cell", { name: "mock-1", exact: true })).toBeVisible();

  await page.getByRole("link", { name: "Agents", exact: true }).click();
  await page.getByRole("link", { name: "Create agent" }).first().click();
  await page.getByLabel("Name").fill("Calculator helper");
  await page.getByLabel("Project").click();
  await page.getByRole("option", { name: "Support" }).click();
  await page.getByLabel("System prompt").fill("Use the calculator for arithmetic.");
  await page.getByLabel("Model", { exact: true }).click();
  await page.getByRole("option", { name: /Mock/ }).click();
  await page.getByRole("checkbox", { name: "calculator" }).click();
  await page.getByRole("button", { name: "Create agent" }).click();

  await page.getByLabel("Message").fill('/tool calculator {"expression": "6 * 7"}');
  await page.getByRole("button", { name: "Run v1" }).click();
  const response = page.getByRole("region", { name: "Response" });
  await expect(response.getByText(/no model was called\] Tool calculator returned: 42/)).toBeVisible();
  await expect(response.getByText("Succeeded").first()).toBeVisible();
  await expect(response.getByText("Mock", { exact: true })).toBeVisible();

  await response.getByRole("link", { name: "Run details" }).click();
  await expect(page.getByRole("heading", { name: "Timeline" })).toBeVisible();
  await expect(page.getByText("Model call")).toHaveCount(2);
  await expect(page.getByText("Tool call")).toHaveCount(1);

  await page.getByRole("link", { name: "Runs", exact: true }).click();
  await expect(page.getByRole("row", { name: /Calculator helper/ })).toHaveCount(1);
  await page.getByRole("link", { name: "Overview" }).click();
  await expect(page.getByText("Success rate")).toBeVisible();
  await expect(page.getByText("100%")).toBeVisible();

  await page.getByRole("link", { name: "Settings" }).click();
  await expect(page.getByText("Chrome on")).toBeVisible();
  await expect(page.getByText("This device")).toBeVisible();
  expect(errors).toEqual([]);
});
