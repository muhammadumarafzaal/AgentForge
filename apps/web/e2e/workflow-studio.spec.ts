import { expect, test, type APIRequestContext, type Page } from "@playwright/test";

/** Signs up and adds a project. The other spec covers the pages for this. */
async function createProject(request: APIRequestContext, name: string) {
  let organization = "";
  const send = async (path: string, data?: object) => {
    const response = await request.fetch(`/api/v1${path}`, {
      method: data ? "POST" : "GET",
      headers: { "X-AgentForge-Client": "web", ...(organization && { "X-Organization-Id": organization }) },
      data,
    });
    expect(response.ok(), await response.text()).toBe(true);
    return response.json();
  };
  const session = await send("/auth/register", {
    name: "Ada Lovelace",
    email: `e2e-workflow-${Date.now()}@example.com`,
    password: "correct-horse-battery",
  });
  organization = session.memberships[0].organization_id;
  const [workspace] = await send("/workspaces");
  const project = await send("/projects", { workspace_id: workspace.id, name });
  return { project, send };
}

async function createWorkflow(page: Page, name: string, project: string) {
  const dialog = page.getByRole("dialog");
  await page.goto("/workflows");
  await page.getByRole("button", { name: "Create workflow" }).first().click();
  await dialog.getByLabel("Name").fill(name);
  await dialog.getByLabel("Project").click();
  await page.getByRole("option", { name: project }).click();
  await dialog.getByRole("button", { name: "Create workflow" }).click();
}

async function field(page: Page, label: string, value: string) {
  await page.getByLabel(label, { exact: true }).fill(value);
}

async function connect(page: Page, outcome: string, target: string) {
  await page.getByLabel(`Connect ${outcome} to`).click();
  await page.getByRole("option", { name: target, exact: true }).click();
}

test("build a workflow with an approval, run it, approve it and see it finish", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));

  await createProject(page.request, "Support");
  const dialog = page.getByRole("dialog");
  await createWorkflow(page, "Checked sum", "Support");

  // The steps are added and connected without the mouse canvas.
  const canvas = page.getByRole("region", { name: "Canvas" });
  await expect(canvas.getByText("Start").first()).toBeVisible();
  await canvas.getByText("Start").first().click();
  await page.getByRole("button", { name: "Add input" }).click();
  await page.getByRole("group", { name: "Input 1" }).getByLabel("Name").fill("sum");

  await page.getByRole("button", { name: "Add Tool" }).click();
  await page.getByLabel("Tool", { exact: true }).click();
  await page.getByRole("option", { name: "calculator" }).click();
  await expect(page.getByRole("button", { name: /Insert a value into expression/ })).toHaveCount(0);
  await connect(page, "Next", "End");

  await page.getByRole("button", { name: "Add Approval" }).click();
  await field(page, "Question", "Calculate the sum?");
  await expect(canvas.getByText(/problems?$/).first()).toBeAttached();
  await connect(page, "Approved", "Tool");

  await canvas.getByText("Start").first().click();
  await page.getByRole("button", { name: "Disconnect End" }).click();
  await connect(page, "Next", "Approval");

  // Now that the tool comes after Start, its settings offer the input.
  await canvas.getByText("Tool").first().click();
  await page.getByRole("button", { name: "Insert a value into expression" }).click();
  await page.getByRole("menuitem", { name: /input\.sum/ }).click();
  await expect(page.getByLabel("expression", { exact: true })).toHaveValue("{{ input.sum }}");

  await canvas.getByText("End").first().click();
  await field(page, "Output", "Result: {{ nodes.tool.text }}");
  await expect(page.getByText("No problems")).toBeVisible();

  // Leaving with unsaved changes asks first.
  await page.getByRole("link", { name: "Overview" }).click();
  await page.getByRole("button", { name: "Keep editing" }).click();
  await page.getByRole("button", { name: "Undo" }).click();
  await expect(page.getByLabel("Output", { exact: true })).toHaveValue("");
  await page.getByRole("button", { name: "Redo" }).click();
  await expect(page.getByLabel("Output", { exact: true })).toHaveValue(
    "Result: {{ nodes.tool.text }}",
  );

  // Undo also works when the deleted step had the focus.
  const tool = canvas.getByRole("group").filter({ hasText: "Tool" });
  await tool.press("Enter");
  await tool.press("Delete");
  await expect(tool).toHaveCount(0);
  await page.keyboard.press("Control+z");
  await expect(page.getByText("No problems")).toBeVisible();

  await page.getByRole("button", { name: "Save version" }).click();
  await dialog.getByLabel(/What changed/).fill("Ask before calculating");
  await dialog.getByRole("button", { name: "Save version" }).click();
  await expect(page.getByText("Saved version 2")).toBeVisible();

  await page.getByRole("tab", { name: "Run", exact: true }).click();
  await field(page, "sum", "6 * 7");
  await page.getByRole("button", { name: "Run v2" }).click();
  const run = page.getByRole("region", { name: "Latest run" });
  await expect(run.getByText("Waiting for approval")).toBeVisible();
  await expect(canvas.getByText("Waiting", { exact: true })).toBeVisible();
  await expect(run.getByRole("article")).toContainText('"expression": "6 * 7"');

  await page.getByRole("link", { name: /Approvals 1 waiting/ }).click();
  const request = page.getByRole("article", { name: "Calculate the sum?" });
  await expect(request).toContainText("calculator");
  await request.getByLabel(/Comment/).fill("Looks right");
  await request.getByRole("button", { name: "Approve" }).click();
  await expect(page.getByText("Nothing is waiting")).toBeVisible();

  await page.getByRole("link", { name: "Workflow Studio" }).click();
  await page.getByRole("link", { name: /Checked sum/ }).click();
  await page.getByRole("tab", { name: "Runs" }).click();
  await page.getByRole("row", { name: /v2/ }).getByRole("link").click();
  await expect(page.getByRole("region", { name: "Output" })).toContainText("Result: 42");
  await expect(page.getByRole("listitem").filter({ hasText: "Succeeded" })).toHaveCount(4);
  expect(errors).toEqual([]);
});

test("search a knowledge base from a workflow", async ({ page }) => {
  const { project, send } = await createProject(page.request, "Support");
  const provider = await send("/providers", { name: "Mock", kind: "mock" });
  await send("/knowledge-bases", {
    project_id: project.id,
    name: "Handbook",
    embedding: { provider_id: provider.id, model: "mock-embedding-1", dimensions: 256 },
  });
  await createWorkflow(page, "Look it up", "Support");

  const canvas = page.getByRole("region", { name: "Canvas" });
  await canvas.getByText("Start").first().click();
  await page.getByRole("button", { name: "Disconnect End" }).click();
  await page.getByRole("button", { name: "Add Knowledge search" }).click();
  await page.getByLabel("Knowledge base", { exact: true }).click();
  await page.getByRole("option", { name: "Handbook" }).click();
  await field(page, "Question", "How long do refunds take?");
  await connect(page, "Next", "End");
  await canvas.getByText("Start").first().click();
  await connect(page, "Next", "Knowledge search");
  await canvas.getByText("End").first().click();
  await field(page, "Output", "{{ nodes.retriever.text }}");
  await expect(page.getByText("No problems")).toBeVisible();

  await page.getByRole("button", { name: "Save version" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Save version" }).click();
  await expect(page.getByText("Saved version 2")).toBeVisible();
  await page.getByRole("tab", { name: "Run", exact: true }).click();
  await page.getByRole("button", { name: "Run v2" }).click();
  await expect(page.getByRole("region", { name: "Latest run" })).toContainText(
    "No matching passages were found.",
  );
});
