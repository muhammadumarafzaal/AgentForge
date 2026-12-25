import { expect, test, type Page } from "@playwright/test";

/** The vertical slice covers these steps in the app, so here they only prepare the test. */
async function createAgent(page: Page) {
  const headers: Record<string, string> = { "X-AgentForge-Client": "web" };
  const send = async (path: string, data?: object) => {
    const response = await page.request.fetch(`/api/v1${path}`, {
      method: data ? "POST" : "GET",
      headers,
      data,
    });
    expect(response.ok(), await response.text()).toBe(true);
    return response.json();
  };
  const session = await send("/auth/register", {
    name: "Katherine Johnson",
    email: `e2e-traces-${Date.now()}@example.com`,
    password: "correct-horse-battery",
  });
  headers["X-Organization-Id"] = session.memberships[0].organization_id;
  const [workspace] = await send("/workspaces");
  const project = await send("/projects", { name: "Support", workspace_id: workspace.id });
  const provider = await send("/providers", { name: "Mock", kind: "mock" });
  const agent = await send("/agents", {
    project_id: project.id,
    name: "Calculator helper",
    config: {
      system_prompt: "Use the calculator.",
      model: { primary: { provider_id: provider.id, model: "mock-1" } },
      tools: ["calculator"],
    },
  });
  return { send, project, agent, url: `/agents/${agent.id}?tab=test` };
}

test("run an agent, find its trace, look at the tool call and at the statistics", async ({
  page,
}) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  const { url: agentUrl } = await createAgent(page);

  await page.goto(agentUrl);
  const response = page.getByRole("region", { name: "Response" });
  for (const [expression, answer] of [
    ["6 * 7", /returned: 42/],
    ["1 / 0", /returned: .*zero/],
  ] as const) {
    await page.getByLabel("Message").fill(`/tool calculator {"expression": "${expression}"}`);
    await page.getByRole("button", { name: "Run v1" }).click();
    await expect(response.getByText(answer)).toBeVisible();
    await expect(response.getByText("Succeeded").first()).toBeVisible();
  }

  await page.getByRole("link", { name: "Observability" }).click();
  const rows = page.getByRole("row", { name: /Calculator helper/ });
  await expect(rows).toHaveCount(2);
  await page.getByRole("searchbox", { name: "Search in input and output" }).fill("6 * 7");
  await expect(rows).toHaveCount(1);
  await page.reload();
  await expect(rows).toHaveCount(1);
  await page.getByRole("link", { name: /6 \* 7/ }).click();

  await expect(page.getByRole("heading", { level: 1, name: /Calculator helper/ })).toBeVisible();
  const tree = page.getByRole("tree", { name: "Operations" });
  await expect(tree.getByRole("treeitem")).toHaveCount(5);
  const detail = page.getByRole("region", { name: "Selected operation" });
  // The keyboard alone gets from the run to the tool call.
  await tree.getByRole("treeitem", { name: /Agent run/ }).focus();
  await page.keyboard.press("ArrowDown");
  await expect(detail.getByRole("heading", { name: "Load conversation" })).toBeVisible();
  await page.keyboard.press("ArrowDown");
  await expect(detail.getByText("Model call", { exact: true })).toBeVisible();
  await page.keyboard.press("ArrowDown");
  await expect(tree.getByRole("treeitem", { name: /Tool call: calculator/ })).toBeFocused();
  await expect(detail.getByText('"expression": "6 * 7"')).toBeVisible();
  await expect(detail.getByText("42", { exact: true })).toBeVisible();
  // The address leads to the same span.
  await page.reload();
  await expect(detail.getByText('"expression": "6 * 7"')).toBeVisible();
  // Closing the run hides everything inside it.
  await tree.getByRole("treeitem", { name: /Tool call/ }).focus();
  await page.keyboard.press("ArrowLeft");
  await page.keyboard.press("ArrowLeft");
  await expect(tree.getByRole("treeitem")).toHaveCount(1);
  await page.keyboard.press("ArrowRight");
  await expect(tree.getByRole("treeitem")).toHaveCount(5);
  await page.getByRole("link", { name: "Open run" }).click();
  await expect(page.getByRole("heading", { name: "Timeline" })).toBeVisible();
  await page.getByRole("link", { name: /^Trace / }).click();
  await expect(tree).toBeVisible();

  await page.getByRole("link", { name: "Observability" }).click();
  await page.getByRole("tab", { name: "Analytics" }).click();
  const tools = page.getByRole("region", { name: "Tools" });
  await expect(tools.getByRole("row", { name: /calculator 2 50%/ })).toBeVisible();
  await page.getByRole("tab", { name: "Latency" }).click();
  await page.getByRole("tab", { name: "Errors" }).click();
  const problem = page.getByRole("row", { name: /tool_failed/ });
  await expect(problem).toContainText("Tool call");
  await problem.getByRole("link", { name: "All with this code" }).click();
  await expect(rows).toHaveCount(1);
  await expect(page.getByRole("textbox", { name: "Error code" })).toHaveValue("tool_failed");
  expect(errors).toEqual([]);
});

test("choose how long runs are kept", async ({ page }) => {
  await createAgent(page);
  await page.goto("/observability");
  await page.getByRole("button", { name: "Set retention" }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("Days").fill("30");
  await dialog.getByRole("button", { name: "Save" }).click();
  await expect(page.getByText("Finished runs are kept for 30 days.")).toBeVisible();
});

test("open the trace of an experiment's result and add it to a dataset", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  const { send, project, agent } = await createAgent(page);
  const dataset = await send("/datasets", { project_id: project.id, name: "Questions" });
  const version = await send(`/datasets/${dataset.id}/versions`, {
    base_version: 1,
    examples: [{ input: "Where can I park?" }],
  });
  const evaluator = await send("/evaluators", {
    project_id: project.id,
    name: "Contains",
    config: { type: "contains" },
  });
  const experiment = await send("/experiments", {
    name: "Prompt test",
    dataset_version_id: version.id,
    agent_version_ids: [agent.latest_version_id],
    evaluator_version_ids: [evaluator.latest_version.id],
  });

  await page.goto(`/evaluation/experiments/${experiment.id}`);
  await expect(page.getByText("1 of 1 finished")).toBeVisible({ timeout: 30_000 });
  await page.getByRole("button", { name: /result of Calculator helper v1/ }).click();
  await page.getByRole("dialog").getByRole("link", { name: "Open the trace" }).click();
  await expect(page.getByRole("tree", { name: "Operations" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Part of an experiment" })).toBeVisible();

  await page.getByRole("button", { name: "Add to dataset" }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("Dataset", { exact: true }).click();
  await page.getByRole("option", { name: "Questions" }).click();
  await dialog.getByRole("button", { name: "Add example" }).click();
  await expect(page.getByText("Added to version 3")).toBeVisible();

  await page.getByRole("link", { name: "Traces of this experiment" }).click();
  await expect(page.getByText("These are the runs of one experiment.")).toBeVisible();
  await expect(page.getByRole("row", { name: /Calculator helper/ })).toHaveCount(1);
  // Without the filter, runs of experiments are not listed.
  await page.getByRole("button", { name: "Clear filters" }).click();
  await expect(page.getByText("No runs in this period")).toBeVisible();
  await page.getByRole("tab", { name: "Analytics" }).click();
  await expect(page.getByText(/Runs of experiments are not included/)).toBeVisible();
  expect(errors).toEqual([]);
});
