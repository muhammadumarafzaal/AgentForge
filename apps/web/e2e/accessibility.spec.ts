import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];

/** Prepares one of everything, so that no page is empty. Returns the addresses to visit. */
async function prepare(page: Page): Promise<string[]> {
  const headers: Record<string, string> = { "X-AgentForge-Client": "web" };
  const call = async (method: "GET" | "POST", path: string, data?: object | string) => {
    const response = await page.request.fetch(`/api/v1${path}`, { method, headers, data });
    expect(response.ok(), `${path}: ${await response.text()}`).toBe(true);
    return response.json();
  };
  const post = (path: string, data?: object | string) => call("POST", path, data);
  const ended = async (path: string) => {
    await expect
      .poll(async () => (await call("GET", path)).status, { timeout: 30_000 })
      .toMatch(/succeeded|completed|ready/);
  };

  const session = await post("/auth/register", {
    name: "Grace Hopper",
    email: `e2e-a11y-${Date.now()}@example.com`,
    password: "correct-horse-battery",
  });
  headers["X-Organization-Id"] = session.memberships[0].organization_id;
  const [{ id: workspace_id }] = await call("GET", "/workspaces");
  const { id: project_id } = await post("/projects", { workspace_id, name: "Support" });
  const { id: provider_id } = await post("/providers", { name: "Mock", kind: "mock" });
  const model = { primary: { provider_id, model: "mock-1" } };

  const config = { system_prompt: "Answer briefly.", model, tools: ["calculator"] };
  const agent = await post("/agents", { project_id, name: "Support agent", config });
  const second = await post(`/agents/${agent.id}/versions`, {
    config: { ...config, system_prompt: "Answer in detail." },
  });
  const run = await post("/agent-runs", {
    agent_id: agent.id,
    input: '/tool calculator {"expression": "6 * 7"}',
  });

  const step = (id: string, type: string, name: string, config: object) => ({
    id,
    type,
    name,
    config,
  });
  const workflow = await post("/workflows", {
    project_id,
    name: "Greeting",
    definition: {
      nodes: [
        step("start", "start", "Start", { inputs: [{ name: "person", type: "text" }] }),
        step("greet", "transform", "Greet", {
          fields: [{ name: "text", value: "Good morning, {{ input.person }}" }],
        }),
        step("end", "end", "End", { output: "{{ nodes.greet.text }}" }),
      ],
      edges: [
        { id: "a", source: "start", target: "greet" },
        { id: "b", source: "greet", target: "end" },
      ],
    },
  });
  const workflowRun = await post("/workflow-runs", {
    workflow_id: workflow.id,
    input: { person: "Ada" },
  });
  const deployment = await post("/deployments", {
    agent_id: agent.id,
    name: "Support",
    slug: `a11y-${Date.now()}`,
  });

  const base = await post("/knowledge-bases", {
    project_id,
    name: "Handbook",
    embedding: { provider_id, model: "mock-embedding-1", dimensions: 256 },
  });
  headers["Content-Type"] = "application/octet-stream";
  const document = await post(
    `/knowledge-bases/${base.id}/documents?name=refunds.md`,
    "# Refunds\n\nRefunds take five days.",
  );
  delete headers["Content-Type"];

  const dataset = await post("/datasets", { project_id, name: "Questions" });
  const examples = await post(`/datasets/${dataset.id}/versions`, {
    base_version: 1,
    examples: [{ input: "How long do refunds take?", expected_output: "Five days" }],
  });
  const evaluator = await post("/evaluators", {
    project_id,
    name: "Mentions the answer",
    config: { type: "contains" },
  });
  const experiment = await post("/experiments", {
    name: "First try",
    dataset_version_id: examples.id,
    agent_version_ids: [agent.latest_version_id, second.id],
    evaluator_version_ids: [evaluator.latest_version.id],
  });
  await ended(`/agent-runs/${run.id}`);
  await ended(`/workflow-runs/${workflowRun.id}`);
  await ended(`/documents/${document.id}`);
  await ended(`/experiments/${experiment.id}`);
  const [baseline, candidate] = experiment.variants;

  return [
    "/",
    "/assistant",
    "/projects",
    "/agents",
    "/agents/new",
    `/agents/${agent.id}`,
    "/runs",
    `/runs/${run.id}`,
    "/workflows",
    `/workflows/${workflow.id}`,
    `/workflows/runs/${workflowRun.id}`,
    "/knowledge",
    `/knowledge/${base.id}`,
    `/knowledge/${base.id}/documents/${document.id}`,
    "/integrations",
    "/mcp",
    "/evaluation",
    `/evaluation/datasets/${dataset.id}`,
    `/evaluation/experiments/${experiment.id}`,
    "/evaluation/compare",
    `/evaluation/compare?baseline=${baseline.id}&candidate=${candidate.id}`,
    "/deployments",
    `/deployments/${deployment.id}`,
    "/approvals",
    "/observability",
    `/observability/traces/${run.trace_id}`,
    "/usage",
    "/settings",
  ];
}

/** The places where each problem was found. The menu is on every page, and one line is enough. */
type Problems = Map<string, string[]>;

async function scan(page: Page, place: string, problems: Problems) {
  const { violations } = await new AxeBuilder({ page }).withTags(TAGS).analyze();
  for (const { id, nodes } of violations)
    for (const { html, any, all, none } of nodes) {
      const reason = [...any, ...all, ...none].map(({ message }) => message).join(" ");
      const problem = `${id}: ${reason}\n    ${html.replace(/ id="[^"]*"/g, "").slice(0, 200)}`;
      problems.set(problem, [...(problems.get(problem) ?? []), place]);
    }
}

/** Looks at a page and at each of its tabs. */
async function check(page: Page, path: string, problems: Problems) {
  await page.goto(path);
  const heading = page.locator("main h1").first();
  if (!(await heading.waitFor({ timeout: 10_000 }).then(() => true, () => false)))
    return problems.set(`no heading: ${await page.locator("main").innerText()}`, [path]);
  await expect(page.locator('[data-slot="skeleton"]')).toHaveCount(0);
  await scan(page, path, problems);
  const tabs = page.locator('main [role="tablist"]').first().getByRole("tab");
  for (let index = 1; index < (await tabs.count()); index += 1) {
    await tabs.nth(index).click();
    await expect(page.locator('[data-slot="skeleton"]')).toHaveCount(0);
    await scan(page, `${path} (${await tabs.nth(index).innerText()})`, problems);
  }
}

for (const theme of ["dark", "light"]) {
  test(`no page has an accessibility problem in the ${theme} theme`, async ({ page }) => {
    test.setTimeout(300_000);
    await page.addInitScript((value) => localStorage.setItem("theme", value), theme);
    const problems: Problems = new Map();
    for (const path of ["/login", "/register", "/forgot"]) {
      await page.goto(path);
      await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
      await scan(page, path, problems);
    }
    for (const path of await prepare(page)) await check(page, path, problems);
    const report = [...problems].map(([problem, places]) => `${problem}\n    ${places.join(", ")}`);
    expect(report.join("\n\n")).toBe("");
  });
}
