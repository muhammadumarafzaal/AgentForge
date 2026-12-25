import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";

test("find a model in a long list, in the catalog and when choosing one", async ({ page }) => {
  const headers: Record<string, string> = { "X-AgentForge-Client": "web" };
  const post = async (path: string, data: object) => {
    const response = await page.request.post(`/api/v1${path}`, { headers, data });
    expect(response.ok(), `${path}: ${await response.text()}`).toBe(true);
    return response.json();
  };
  const session = await post("/auth/register", {
    name: "Ada Lovelace",
    email: `e2e-models-${Date.now()}@example.com`,
    password: "correct-horse-battery",
  });
  headers["X-Organization-Id"] = session.memberships[0].organization_id;
  const provider = await post("/providers", { name: "Router", kind: "mock" });

  // Only a real provider lists this many models, so the list itself is made up here.
  await page.route("**/api/v1/models", (route) =>
    route.fulfill({
      json: Array.from({ length: 60 }, (_, index) => ({
        id: `00000000-0000-4000-8000-${String(index).padStart(12, "0")}`,
        provider_id: provider.id,
        model: `maker/model-${index}`,
        display_name: `Model ${index}`,
        context_window: null,
        input_price: "0",
        output_price: "0",
        cached_input_price: null,
      })),
    }),
  );

  await page.goto("/integrations");
  const rows = page.getByRole("row");
  await expect(rows).toHaveCount(26);
  await expect(page.getByText("1–25 of 60")).toBeVisible();
  await page.getByRole("button", { name: "Next page" }).click();
  await expect(page.getByText("26–50 of 60")).toBeVisible();
  // A search starts again at the first page.
  await page.getByLabel("Search models").fill("router model-42");
  await expect(rows).toHaveCount(2);
  await expect(page.getByRole("cell", { name: "maker/model-42", exact: true })).toBeVisible();
  await page.getByLabel("Search models").fill("nothing like it");
  await expect(page.getByText("No model matches your search.")).toBeVisible();

  await page.goto("/agents/new");
  const field = page.getByLabel("Model", { exact: true });
  await field.click();
  const search = page.getByRole("combobox", { name: "Search" });
  await expect(search).toBeFocused();
  await search.fill("model 42");
  await expect(page.getByRole("option")).toHaveCount(1);
  const { violations } = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.html).join(" ")}`)).toEqual([]);
  await page.keyboard.press("Enter");
  await expect(search).toBeHidden();
  await expect(field).toContainText("Model 42");
});
