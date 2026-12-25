import { execFileSync } from "node:child_process";

import { expect, test, type Page } from "@playwright/test";

/** The other specs cover these steps in the app, so here they only prepare the test. */
async function prepare(page: Page) {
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
    name: "Grace Hopper",
    email: `e2e-deploy-${Date.now()}@example.com`,
    password: "correct-horse-battery",
  });
  headers["X-Organization-Id"] = session.memberships[0].organization_id;
  const [workspace] = await send("/workspaces");
  const project = await send("/projects", { name: "Support", workspace_id: workspace.id });
  return { send, project };
}

async function createAgent(page: Page) {
  const { send, project } = await prepare(page);
  const provider = await send("/providers", { name: "Mock", kind: "mock" });
  const agent = await send("/agents", {
    project_id: project.id,
    name: "Support agent",
    config: {
      system_prompt: "Answer briefly.",
      model: { primary: { provider_id: provider.id, model: "mock-1" } },
    },
  });
  return `/agents/${agent.id}`;
}

/** Runs the TypeScript sample of the page as a program, as a reader would. */
async function runSample(page: Page, key: string) {
  await page.getByRole("tab", { name: "Call it" }).click();
  await page.getByRole("tab", { name: "TypeScript" }).click();
  const sample = await page.getByLabel("TypeScript example", { exact: true }).innerText();
  return execFileSync(
    process.execPath,
    ["--input-type=module-typescript", "--eval", sample],
    { env: { ...process.env, AGENTFORGE_API_KEY: key }, encoding: "utf8" },
  );
}

/** Greets the person named in the input, on request only after an approval. */
function greeting(options: { approval: boolean }) {
  const start = {
    id: "start",
    type: "start",
    name: "Start",
    config: { inputs: [{ name: "person", type: "text" }] },
  };
  const approval = {
    id: "approval",
    type: "human_approval",
    name: "Approval",
    config: { title: "Greet {{ input.person }}?" },
  };
  const greet = {
    id: "greet",
    type: "transform",
    name: "Greet",
    config: { fields: [{ name: "text", value: "Good morning, {{ input.person }}" }] },
  };
  const end = { id: "end", type: "end", name: "End", config: { output: "{{ nodes.greet.text }}" } };
  const steps = options.approval ? [start, approval, greet, end] : [start, greet, end];
  return {
    nodes: steps,
    edges: steps.slice(1).map((step, index) => ({
      id: `to-${step.id}`,
      source: steps[index].id,
      target: step.id,
      branch: steps[index] === approval ? "approved" : null,
    })),
  };
}

test("deploy an agent, call it with a key, see the call and roll back", async ({
  page,
  playwright,
  baseURL,
}) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  const address = `support-${Date.now()}`;
  const agentUrl = await createAgent(page);
  const dialog = page.getByRole("dialog");

  await page.goto("/");
  await page.getByRole("link", { name: "Deployments" }).click();
  await page.getByRole("button", { name: "Create deployment" }).click();
  await dialog.getByLabel("Agent", { exact: true }).click();
  await page.getByRole("option", { name: /Support agent/ }).click();
  await expect(dialog.getByLabel("Address")).toHaveValue("support-agent");
  await dialog.getByLabel("Address").fill(address);
  await dialog.getByRole("button", { name: "Deploy" }).click();
  await expect(page.getByText("Version 1, revision 1")).toBeVisible();
  const deploymentUrl = page.url();

  await page.getByRole("tab", { name: "API keys" }).click();
  await page.getByRole("button", { name: "Create API key" }).click();
  await dialog.getByLabel("Name").fill("Website backend");
  await dialog.getByRole("button", { name: "Create key" }).click();
  const key = await dialog.getByLabel("API key", { exact: true }).inputValue();
  expect(key).toMatch(/^af_live_/);
  await dialog.getByRole("button", { name: "Done" }).click();
  await expect(page.getByText("never used")).toBeVisible();

  // A separate client, because `request` shares the cookies of the signed-in page.
  const program = await playwright.request.newContext({ baseURL });
  const invoke = (authorization: string) =>
    program.post(`/api/v1/deployments/${address}/invoke`, {
      headers: { Authorization: authorization },
      data: { input: "A call over HTTP" },
    });
  expect((await invoke("Bearer af_live_wrong")).status()).toBe(401);
  const called = await invoke(`Bearer ${key}`);
  expect(called.status()).toBe(200);
  expect(await called.json()).toMatchObject({ status: "succeeded", revision: 1 });
  await program.dispose();

  const printed = await runSample(page, key);
  expect(printed).toContain("What can you do?");

  await page.getByRole("tab", { name: "Logs" }).click();
  await expect(page.getByRole("row", { name: /A call over HTTP/ })).toContainText("Succeeded");
  await expect(page.getByRole("row", { name: /What can you do/ })).toContainText("Succeeded");

  // An edit made while the page still loads its lists counts too.
  let finishLoading = () => {};
  const loaded = new Promise<void>((resolve) => (finishLoading = resolve));
  await page.route("**/api/v1/providers/kinds", async (route) => {
    await loaded;
    await route.continue();
  });
  await page.goto(agentUrl);
  await page.getByRole("tab", { name: "Configure" }).click();
  await page.getByLabel("System prompt").fill("Answer in full sentences.");
  await expect(page.getByRole("button", { name: "Save version 2" })).toBeDisabled();
  finishLoading();
  await page.getByRole("button", { name: "Save version 2" }).click();
  await expect(page.getByText("Saved version 2")).toBeVisible();

  await page.goto(deploymentUrl);
  await expect(page.getByText("Version 1, revision 1")).toBeVisible();
  await page.getByRole("button", { name: "Deploy another version" }).click();
  await expect(dialog.getByText("Answer in full sentences.")).toBeVisible();
  await dialog.getByRole("button", { name: "Deploy" }).click();
  await expect(page.getByText("Version 2, revision 2")).toBeVisible();

  await page.getByRole("tab", { name: "Revisions" }).click();
  await page.getByRole("button", { name: "Roll back to revision 1" }).click();
  await dialog.getByLabel("Note (optional)").fill("Answers were too long");
  await dialog.getByRole("button", { name: "Roll back" }).click();
  await expect(page.getByText("Version 1, revision 3")).toBeVisible();
  await expect(page.getByText("Rollback to revision 1")).toBeVisible();

  await page.getByRole("link", { name: "Usage and Billing" }).click();
  await expect(page.getByText(/Billing is not connected/)).toBeVisible();
  await expect(page.getByRole("row", { name: /Support agent/ })).toContainText("2");
  expect(errors).toEqual([]);
});

test("deploy a workflow, call it with JSON, and wait for an approval", async ({
  page,
  playwright,
  baseURL,
}) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  const address = `greeter-${Date.now()}`;
  const { send, project } = await prepare(page);
  const workflow = await send("/workflows", {
    project_id: project.id,
    name: "Greeter",
    definition: greeting({ approval: false }),
  });
  const { key } = await send("/api-keys", { name: "Website backend" });
  const dialog = page.getByRole("dialog");

  await page.goto("/deployments");
  await page.getByRole("button", { name: "Create deployment" }).click();
  await dialog.getByLabel("Type").click();
  await page.getByRole("option", { name: "Workflow" }).click();
  await dialog.getByLabel("Address").fill(address);
  await dialog.getByLabel("Workflow", { exact: true }).click();
  await page.getByRole("option", { name: /Greeter/ }).click();
  await expect(dialog.getByLabel("Name")).toHaveValue("Greeter");
  await expect(dialog.getByLabel("Address")).toHaveValue(address);
  await dialog.getByRole("button", { name: "Deploy" }).click();
  await expect(page.getByText("Version 1, revision 1")).toBeVisible();
  const deploymentUrl = page.url();
  expect(await runSample(page, key)).toContain("Good morning, Hello");

  // A newer version changes nothing until it is deployed.
  await send(`/workflows/${workflow.id}/versions`, { definition: greeting({ approval: true }) });
  const program = await playwright.request.newContext({
    baseURL,
    extraHTTPHeaders: { Authorization: `Bearer ${key}` },
  });
  const invoke = (input: unknown) =>
    program.post(`/api/v1/deployments/${address}/invoke`, { data: { input } });
  const refused = await invoke("Ada");
  expect(refused.status()).toBe(422);
  expect((await refused.json()).error.message).toContain("JSON object");
  expect(await (await invoke({ person: "Ada" })).json()).toMatchObject({
    status: "succeeded",
    output: "Good morning, Ada",
  });

  await page.reload();
  await page.getByRole("button", { name: "Deploy another version" }).click();
  await expect(dialog.getByText("steps.approval")).toBeVisible();
  await dialog.getByRole("button", { name: "Deploy" }).click();
  await expect(page.getByText("Version 2, revision 2")).toBeVisible();

  const waiting = await invoke({ person: "Grace" });
  expect(waiting.status()).toBe(202);
  const run = await waiting.json();
  expect(run.status).toBe("waiting_approval");
  await page.getByRole("tab", { name: "Logs" }).click();
  await page.getByRole("row", { name: /Waiting/ }).getByRole("link").click();
  await expect(page.getByRole("link", { name: "Called through a deployment" })).toBeVisible();
  await page.getByRole("button", { name: "Approve" }).click();
  await expect(page.getByText("Good morning, Grace", { exact: true })).toBeVisible();
  const finished = await program.get(`/api/v1/deployments/${address}/runs/${run.id}`);
  expect(await finished.json()).toMatchObject({ output: "Good morning, Grace" });
  await program.dispose();

  await page.goto(`${deploymentUrl}?tab=webhooks`);
  await page.getByRole("button", { name: "Add webhook" }).click();
  await expect(dialog.getByRole("checkbox", { name: "A run asks for an approval" })).toBeVisible();
  await page.keyboard.press("Escape");
  await page.getByRole("tab", { name: "Revisions" }).click();
  await page.getByRole("button", { name: "Roll back to revision 1" }).click();
  await dialog.getByRole("button", { name: "Roll back" }).click();
  await expect(page.getByText("Version 1, revision 3")).toBeVisible();
  expect(errors).toEqual([]);
});
