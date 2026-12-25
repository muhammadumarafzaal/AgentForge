import type { Server } from "node:http";

import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

import { MODEL_SERVER, startModelServer, type Script } from "./model-server";

/** Register, and return a way to call the API as this person. */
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
  return { call, errors };
}

test("without a real provider the page says so and offers no conversation", async ({ page }) => {
  const { call, errors } = await start(page);
  await call("POST", "/providers", { name: "Mock", kind: "mock" });
  await page.getByRole("link", { name: "Assistant" }).click();
  await expect(
    page.getByRole("heading", { name: "Assistants need a real model provider" }),
  ).toBeVisible();
  await expect(page.getByText("The mock provider calls no model")).toBeVisible();
  await expect(page.getByLabel("Message")).toHaveCount(0);
  await page.getByRole("link", { name: "Open Integrations" }).click();
  await expect(page.getByRole("heading", { name: "Integrations" })).toBeVisible();
  expect(errors).toEqual([]);
});

/** The first id behind a name in what a tool returned. */
const idIn = (messages: Parameters<Script>[1], tool: string, field: string) =>
  messages
    .findLast((message) => message.tool_name === tool)
    ?.content.match(new RegExp(`"${field}": "([0-9a-f-]{36})"`))?.[1];

const script: Script = (system, messages) => {
  const question = messages.findLast((message) => message.role === "user")!.content;
  const last = messages.at(-1)!;
  if (question.startsWith("Wait")) return "silence";
  if (system.startsWith("You are the Platform Supervisor"))
    return { tool: "hand_over", arguments: { assistant: "agent_builder" } };
  if (question.startsWith("Make it kinder")) {
    if (last.role === "user") return { tool: "list_agents", arguments: {} };
    if (last.tool_name === "list_agents")
      return {
        tool: "propose_agent_version",
        arguments: {
          agent_id: idIn(messages, "list_agents", "id"),
          changes: { system_prompt: "Answer support questions kindly." },
          note: "A kinder tone",
        },
      };
    return { text: "The new version is ready for review." };
  }
  if (last.role === "user") return { tool: "list_projects", arguments: {} };
  if (last.tool_name === "list_projects") return { tool: "list_models", arguments: {} };
  if (last.tool_name === "list_models")
    return {
      tool: "propose_agent",
      arguments: {
        project_id: idIn(messages, "list_projects", "id"),
        name: "Support helper",
        config: {
          system_prompt: "Answer support questions.",
          model: {
            primary: {
              provider_id: idIn(messages, "list_models", "provider_id"),
              model: "scripted",
            },
          },
        },
      },
    };
  return { text: "I drafted an agent for support questions. Please review it." };
};

/** A project and a provider whose models are played by the script above. */
async function connect({ call }: Awaited<ReturnType<typeof start>>) {
  const [{ id: workspace_id }] = await call("GET", "/workspaces");
  await call("POST", "/projects", { workspace_id, name: "Support" });
  const provider = await call("POST", "/providers", {
    name: "Local",
    kind: "ollama",
    base_url: MODEL_SERVER,
  });
  await call("POST", "/models", { provider_id: provider.id, model: "scripted" });
  return { provider_id: provider.id, model: "scripted" };
}

test.describe("with a model", () => {
  let server: Server;
  test.beforeAll(async () => {
    server = await startModelServer(script);
  });
  test.afterAll(() => {
    server.closeAllConnections();
    server.close();
  });

  test("ask, confirm a draft and dismiss the next one", async ({ page }) => {
    const session = await start(page);
    const { call, errors } = session;
    await connect(session);

    // An administrator chooses the model that answers.
    await page.reload();
    await page.getByRole("link", { name: "Assistant" }).click();
    await page.getByRole("button", { name: "Choose a model" }).click();
    const dialog = page.getByRole("dialog");
    await dialog.getByLabel("Model").click();
    await page.getByRole("option", { name: /scripted/ }).click();
    await dialog.getByRole("button", { name: "Save" }).click();
    await expect(page.getByText("Answers come from scripted on Local.")).toBeVisible();
    await expect(
      page.getByRole("list", { name: "Assistants" }).getByRole("heading"),
    ).toHaveCount(5);

    // The supervisor hands over, and only a draft is made.
    const message = page.getByLabel("Message");
    await message.fill("I need an agent for support questions");
    await message.press("Control+Enter");
    const conversation = page.getByRole("list", { name: "Conversation" });
    await expect(conversation.getByText("I drafted an agent for support questions")).toBeVisible();
    await expect(
      conversation.getByText(/Platform Supervisor\s*handed over to\s*Agent Builder/),
    ).toBeVisible();
    await conversation.getByText("3 tool calls").click();
    await expect(conversation.getByText("list_projects", { exact: true })).toBeVisible();
    const created = page.getByRole("region", { name: "New agent: Support helper" });
    await expect(created.getByText("Waiting for you")).toBeVisible();
    await expect(created.getByText("Answer support questions.", { exact: true })).toBeVisible();
    expect((await call("GET", "/agents")).total).toBe(0);

    await created.getByRole("button", { name: "Confirm and create" }).press("Enter");
    await expect(created.getByText("Confirmed")).toBeVisible();
    await expect(created).toBeFocused();
    expect((await call("GET", "/agents")).total).toBe(1);

    // The specialist goes on. A change is shown next to what it replaces, and can be dismissed.
    await message.fill("Make it kinder");
    await page.getByRole("button", { name: "Send" }).click();
    const changed = page.getByRole("region", { name: "New version of an agent: Support helper" });
    await expect(
      changed.getByText("Answer support questions kindly.", { exact: true }),
    ).toBeVisible();
    await expect(changed.getByText("Version 1")).toBeVisible();
    await expect(page.getByText("The new version is ready for review.")).toBeVisible();
    const { violations } = await new AxeBuilder({ page })
      .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
      .analyze();
    expect(violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.html).join(" ")}`)).toEqual([]);
    await changed.getByRole("button", { name: "Dismiss" }).click();
    await expect(changed.getByText("Dismissed")).toBeVisible();
    await expect(changed.getByRole("button", { name: "Confirm and save" })).toHaveCount(0);

    await created.getByRole("link", { name: "Open Support helper" }).click();
    await expect(
      page.getByRole("heading", { name: "Support helper", exact: true }),
    ).toBeVisible();
    expect((await call("GET", "/agents")).items[0].latest_version).toBe(1);
    expect(errors).toEqual([]);
  });

  test("stop an answer after a reload and delete the conversation", async ({ page }) => {
    const session = await start(page);
    await session.call("PUT", "/assistant/model", await connect(session));
    await page.reload();
    await page.getByRole("link", { name: "Assistant" }).click();
    await page.getByLabel("Message").fill("Wait for me");
    await page.getByRole("button", { name: "Send" }).click();
    const conversation = page.getByRole("list", { name: "Conversation" });
    await expect(conversation.getByText("Let me think")).toBeVisible();
    await page.reload();
    await expect(conversation.getByText("Let me think")).toBeVisible();
    await page.getByRole("button", { name: "Stop" }).click();
    await expect(conversation.getByText("You stopped this answer.")).toBeVisible();

    await page.getByRole("button", { name: "Delete conversation" }).click();
    await page.getByRole("alertdialog").getByRole("button", { name: "Delete" }).click();
    await expect(page.getByRole("list", { name: "Assistants" })).toBeVisible();
    expect((await session.call("GET", "/assistant/threads")).total).toBe(0);
    expect(session.errors).toEqual([]);
  });
});
