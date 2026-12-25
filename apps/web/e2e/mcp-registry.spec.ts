import { expect, test } from "@playwright/test";

// The demo server of examples/mcp-demo-server, first as the worker reaches it, then as this test does.
// The API must list the host of the first address in MCP_ALLOWED_HOSTS.
const DEMO_SERVER = process.env.E2E_MCP_URL ?? "http://127.0.0.1:8722/mcp";
const DEMO_CONTROL = "http://127.0.0.1:8722/definition";

test("register an MCP server, review a tool, run it from an agent and notice a changed tool", async ({
  page,
  request,
}) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  const define = (version: number) =>
    request.post(DEMO_CONTROL, { data: { version } });
  await define(1);

  await page.goto("/register");
  await page.getByLabel("Name").fill("Ada Lovelace");
  await page.getByLabel("Email").fill(`e2e-mcp-${Date.now()}@example.com`);
  await page.getByLabel("Password").fill("correct-horse-battery");
  await page.getByRole("button", { name: "Create account" }).click();
  await page.getByRole("link", { name: "Projects", exact: true }).click();
  await page.getByRole("button", { name: "Create project" }).first().click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("Name").fill("Support");
  await dialog.getByRole("button", { name: "Create project" }).click();
  await expect(page.getByRole("link", { name: "Support" })).toBeVisible();
  await page.getByRole("link", { name: "Integrations" }).click();
  await page.getByRole("button", { name: "Connect provider" }).first().click();
  await dialog.getByRole("button", { name: "Connect" }).click();
  await expect(page.getByRole("cell", { name: "mock-1", exact: true })).toBeVisible();

  await page.getByRole("link", { name: "MCP Registry" }).click();
  await expect(page.getByText("No MCP servers")).toBeVisible();
  await page.getByRole("button", { name: "Register server" }).click();
  await dialog.getByLabel("Name").fill("Demo");
  await dialog.getByLabel("Address").fill(DEMO_SERVER);
  await dialog.getByRole("button", { name: "Register" }).click();

  await expect(page.getByRole("heading", { name: "Demo", exact: true })).toBeVisible();
  await expect(page.getByText("Connected", { exact: true })).toBeVisible();
  const tool = page.getByRole("listitem").filter({ hasText: "lookup_order" });
  await expect(tool.getByText("Disabled")).toBeVisible();
  await tool.getByRole("button", { name: /lookup_order/ }).click();
  await expect(tool.getByRole("cell", { name: /order_id/ })).toBeVisible();

  await tool.getByLabel(/order_id/).fill("A-100");
  await tool.getByRole("button", { name: "Call tool" }).click();
  const trial = tool.getByRole("region", { name: "Result" });
  await expect(trial.getByText("Succeeded")).toBeVisible();
  await expect(trial.getByText(/Order A-100: shipped/)).toBeVisible();

  await tool.getByLabel("When an agent or workflow calls it").click();
  await page.getByRole("option", { name: "Runs without asking" }).click();
  await tool.getByRole("button", { name: "Enable tool" }).click();
  await expect(tool.getByText("Enabled", { exact: true })).toBeVisible();

  await page.getByRole("link", { name: "Agents", exact: true }).click();
  await page.getByRole("link", { name: "Create agent" }).first().click();
  await page.getByLabel("Name").fill("Order helper");
  await page.getByLabel("Project").click();
  await page.getByRole("option", { name: "Support" }).click();
  await page.getByLabel("System prompt").fill("Look up orders.");
  await page.getByLabel("Model", { exact: true }).click();
  await page.getByRole("option", { name: /Mock/ }).click();
  await page.getByRole("checkbox", { name: "demo__lookup_order" }).click();
  await expect(page.getByText("Runs without asking")).toBeVisible();
  await page.getByRole("button", { name: "Create agent" }).click();

  await page.getByLabel("Message").fill('/tool demo__lookup_order {"order_id": "A-100"}');
  await page.getByRole("button", { name: "Run v1" }).click();
  const response = page.getByRole("region", { name: "Response" });
  await expect(response.getByText(/Tool demo__lookup_order returned:[^]*Order A-100: shipped/)).toBeVisible();
  await expect(response.getByText("Succeeded").first()).toBeVisible();

  await define(2);
  await page.getByRole("link", { name: "MCP Registry" }).click();
  await page.getByRole("link", { name: "Demo" }).click();
  await page.getByRole("button", { name: "Discover tools" }).click();
  await expect(tool.getByText("Changed, review again")).toBeVisible();
  await tool.getByRole("button", { name: /lookup_order/ }).click();
  await expect(tool.getByRole("alert")).toContainText("The server changed this tool");
  await expect(tool.getByRole("button", { name: "Accept changes and enable" })).toBeEnabled();
  await define(1);
  expect(errors).toEqual([]);
});
