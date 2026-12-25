import { expect, test, type Page } from "@playwright/test";

const questions = {
  name: "questions.csv",
  mimeType: "text/csv",
  buffer: Buffer.from(
    [
      "input,expected_output,tags",
      "How long do refunds take?,How long do refunds take?,refunds",
      ",This row has no input,",
      "Where can I park?,Behind the building,visitors",
      "=1+1,=1+1,",
    ].join("\n"),
  ),
};

/** Register, and prepare a project, the mock provider and two versions of an agent. */
async function start(page: Page) {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await page.goto("/register");
  await page.getByLabel("Name").fill("Grace Hopper");
  await page.getByLabel("Email").fill(`e2e-${Date.now()}@example.com`);
  await page.getByLabel("Password").fill("correct-horse-battery");
  await page.getByRole("button", { name: "Create account" }).click();
  await expect(page.getByRole("heading", { name: "Run your first agent" })).toBeVisible();

  const organization = await page.evaluate(() => localStorage.getItem("agentforge.organization"));
  const headers = { "X-AgentForge-Client": "web", "X-Organization-Id": organization! };
  const call = async (method: string, path: string, data?: object) => {
    const response = await page.request.fetch(`/api/v1${path}`, { method, headers, data });
    expect(response.ok(), await response.text()).toBe(true);
    return response.json();
  };
  const [{ id: workspace_id }] = await call("GET", "/workspaces");
  const project = await call("POST", "/projects", { workspace_id, name: "Support" });
  const provider = await call("POST", "/providers", { name: "Mock", kind: "mock" });
  const config = {
    system_prompt: "Answer briefly.",
    model: { primary: { provider_id: provider.id, model: "mock-1" } },
  };
  const agent = await call("POST", "/agents", {
    project_id: project.id,
    name: "Support agent",
    config,
  });
  await call("POST", `/agents/${agent.id}/versions`, {
    config: { ...config, system_prompt: "Answer in detail." },
  });
  return { errors, call, project };
}

test("import a dataset, edit it and create an evaluator", async ({ page }) => {
  const { errors } = await start(page);
  const dialog = page.getByRole("dialog");
  await page.reload();
  await page.getByRole("link", { name: "Evaluation Lab" }).click();
  await expect(page.getByText("No experiments yet")).toBeVisible();

  await page.getByRole("tab", { name: "Datasets" }).click();
  await page.getByRole("button", { name: "Create dataset" }).click();
  await dialog.getByLabel("Name").fill("Common questions");
  await dialog.getByRole("button", { name: "Create dataset" }).click();
  await expect(page.getByRole("heading", { name: "Common questions" })).toBeVisible();

  await page.getByRole("button", { name: "Import" }).click();
  const chooser = page.waitForEvent("filechooser");
  await dialog.getByRole("button", { name: "Choose a file" }).click();
  await (await chooser).setFiles(questions);
  await expect(dialog.getByText("1 row has a problem")).toBeVisible();
  await expect(dialog.getByRole("list", { name: "Problems" })).toContainText("Row 3 input");
  await dialog.getByRole("button", { name: "Import 3 examples" }).click();
  await page.getByRole("button", { name: "Where can I park?" }).click();
  await dialog.getByLabel("Tags").fill("visitors, parking");
  await dialog.getByRole("button", { name: "Apply" }).click();
  await page.getByRole("button", { name: "Save version 2" }).click();
  await expect(page.getByText("Saved version 2")).toBeVisible();
  await expect(page.getByText("parking", { exact: true })).toBeVisible();

  await page.getByRole("link", { name: "Datasets" }).click();
  await page.getByRole("tab", { name: "Evaluators" }).click();
  await page.getByRole("button", { name: "Create evaluator" }).click();
  await dialog.getByLabel("What to measure").click();
  await page.getByRole("option", { name: "Contains" }).click();
  await dialog.getByRole("button", { name: "Create evaluator" }).click();
  await expect(page.getByRole("list", { name: "Evaluators" })).toContainText("Contains");
  expect(errors).toEqual([]);
});

test("run an experiment, rate the answers and compare two versions", async ({ page }) => {
  const { errors, call, project } = await start(page);
  const dialog = page.getByRole("dialog");
  const dataset = await call("POST", "/datasets", {
    project_id: project.id,
    name: "Common questions",
  });
  await call("POST", `/datasets/${dataset.id}/versions`, {
    base_version: 1,
    examples: [
      { input: "How long do refunds take?", expected_output: "How long do refunds take?" },
      { input: "Where can I park?", expected_output: "Behind the building" },
      { input: "=1+1", expected_output: "=1+1" },
    ],
  });
  await call("POST", "/evaluators", {
    project_id: project.id,
    name: "Contains",
    config: { type: "contains" },
  });

  await page.goto("/evaluation");
  await page.getByRole("button", { name: "Start experiment" }).click();
  await dialog.getByLabel("Name").fill("Prompt test");
  await dialog.getByLabel("Dataset").click();
  await page.getByRole("option", { name: /Common questions v2/ }).click();
  await dialog.getByRole("button", { name: "Add another version" }).click();
  for (const number of [1, 2]) {
    await dialog.getByRole("combobox", { name: `Agent ${number}` }).click();
    await page.getByRole("option", { name: "Support agent" }).click();
    await dialog.getByRole("combobox", { name: `Version ${number}` }).click();
    await page.getByRole("option", { name: `v${number}` }).click();
  }
  await dialog.getByRole("checkbox", { name: "Contains" }).click();
  await dialog.getByRole("button", { name: "Add limit" }).click();
  await dialog.getByLabel("Metric of limit 1").click();
  await page.getByRole("option", { name: "Contains: Contains" }).click();
  await dialog.getByLabel("Value of limit 1").fill("90");
  await expect(dialog.getByText("This starts 6 agent runs.")).toBeVisible();
  await dialog.getByRole("button", { name: "Start experiment" }).click();

  await expect(page.getByRole("heading", { name: /Prompt test/ })).toBeVisible();
  await expect(page.getByText("6 of 6 finished")).toBeVisible({ timeout: 30_000 });
  await expect(page.getByText("Completed", { exact: true }).first()).toBeVisible();
  // Two of three answers repeat the question that was expected.
  const averages = page.getByRole("row", { name: /Contains: Contains/ });
  await expect(averages).toContainText("66.7%");
  await expect(averages).toContainText("3 of 3 scored");
  await expect(page.getByText("Not passed").first()).toBeVisible();
  await expect(page.getByText("nothing about quality")).toBeVisible();

  await page.getByRole("button", { name: /result of Support agent v1 for example 2/ }).click();
  await expect(dialog.getByText("Behind the building", { exact: true })).toBeVisible();
  await expect(dialog.getByText("Not found: Behind the building")).toBeVisible();
  await dialog.getByText("Poor").click();
  await dialog.getByRole("button", { name: "Save rating" }).click();
  await expect(dialog.getByText("2 of 5")).toBeVisible();
  await dialog.getByRole("button", { name: "Close" }).click();

  await page.getByRole("link", { name: "Rate the answers" }).click();
  await expect(page.getByText("5 answers to rate")).toBeVisible();
  await page.getByText("Good").click();
  await page.getByRole("button", { name: "Save rating" }).click();
  await expect(page.getByText("4 answers to rate")).toBeVisible();

  await page.getByRole("link", { name: "Prompt test" }).click();
  await page.getByRole("link", { name: "Compare", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Comparison" })).toBeVisible();
  const compared = page.getByRole("row", { name: /Contains: Contains/ });
  // The mock says nothing about quality, whatever the numbers are.
  await expect(compared).toContainText("Mock, no verdict");
  await expect(compared).toContainText("3 of 3");
  await expect(page.getByRole("table", { name: "Examples" }).getByRole("row")).toHaveCount(4);
  expect(errors).toEqual([]);
});
