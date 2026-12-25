import { execFileSync } from "node:child_process";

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
    name: "Grace Hopper",
    email: `e2e-deploy-${Date.now()}@example.com`,
    password: "correct-horse-battery",
  });
  headers["X-Organization-Id"] = session.memberships[0].organization_id;
  const [workspace] = await send("/workspaces");
  const project = await send("/projects", { name: "Support", workspace_id: workspace.id });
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
  await page.getByRole("button", { name: "Deploy an agent" }).click();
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

  await page.getByRole("tab", { name: "Call it" }).click();
  await page.getByRole("tab", { name: "TypeScript" }).click();
  const sample = await page.getByLabel("TypeScript example", { exact: true }).innerText();
  const printed = execFileSync(
    process.execPath,
    ["--input-type=module-typescript", "--eval", sample],
    { env: { ...process.env, AGENTFORGE_API_KEY: key }, encoding: "utf8" },
  );
  expect(printed).toContain("What can you do?");

  await page.getByRole("tab", { name: "Logs" }).click();
  await expect(page.getByRole("row", { name: /A call over HTTP/ })).toContainText("Succeeded");
  await expect(page.getByRole("row", { name: /What can you do/ })).toContainText("Succeeded");

  await page.goto(agentUrl);
  await page.getByRole("tab", { name: "Configure" }).click();
  await page.getByLabel("System prompt").fill("Answer in full sentences.");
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
