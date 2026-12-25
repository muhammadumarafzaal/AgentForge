import { expect, test, type Page } from "@playwright/test";

const refunds = {
  name: "refunds.md",
  mimeType: "text/markdown",
  buffer: Buffer.from("# Refunds\n\nReturned items get a full refund within 30 days.\n"),
};

/** Register, and prepare a project and the mock provider, which another test covers. */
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
  const call = async (method: string, path: string, data?: Buffer | object) => {
    const response = await page.request.fetch(`/api/v1${path}`, { method, headers, data });
    expect(response.ok(), await response.text()).toBe(true);
    return response.json();
  };
  const [{ id: workspace_id }] = await call("GET", "/workspaces");
  const project = await call("POST", "/projects", { workspace_id, name: "Support" });
  const provider = await call("POST", "/providers", { name: "Mock", kind: "mock" });
  return { call, errors, project, provider };
}

test("create a knowledge base, upload files, restrict one and test retrieval", async ({ page }) => {
  const { errors } = await start(page);

  await page.reload();
  await page.getByRole("link", { name: "Knowledge Hub" }).click();
  await page.getByRole("button", { name: "Create knowledge base" }).click();
  const dialog = page.getByRole("dialog");
  // The only project and the only provider with embeddings are filled in.
  await expect(dialog.getByLabel("Embedding model")).toHaveValue("mock-embedding-1");
  await dialog.getByLabel("Name").fill("Handbook");
  await dialog.getByRole("button", { name: "Create knowledge base" }).click();
  await expect(page.getByRole("heading", { name: /Handbook/ })).toBeVisible();

  const upload = page.getByRole("region", { name: "Upload" });
  const documents = page.getByRole("list", { name: "Documents" });
  const chooser = page.waitForEvent("filechooser");
  await upload.getByRole("button", { name: "Upload files" }).click();
  await (await chooser).setFiles([
    refunds,
    { name: "broken.pdf", mimeType: "application/pdf", buffer: Buffer.from("%PDF-1.7 nothing") },
    { name: "program.exe", mimeType: "application/octet-stream", buffer: Buffer.from("MZ") },
  ]);
  const ready = documents.getByRole("listitem").filter({ hasText: "refunds.md" });
  await expect(ready.getByText("Ready")).toBeVisible();
  const broken = documents.getByRole("listitem").filter({ hasText: "broken.pdf" });
  await expect(broken.getByText("Failed")).toBeVisible();
  await expect(broken.getByRole("button", { name: "Process broken.pdf again" })).toBeVisible();
  await expect(upload.getByRole("button", { name: "Upload program.exe again" })).toBeVisible();

  // Dropping the same content again changes nothing.
  const files = await page.evaluateHandle((text) => {
    const transfer = new DataTransfer();
    transfer.items.add(new File([text], "copy.md", { type: "text/markdown" }));
    return transfer;
  }, refunds.buffer.toString());
  await upload.getByText("Or drop them here").dispatchEvent("drop", { dataTransfer: files });
  await expect(upload.getByText("Already here as refunds.md. Nothing was changed.")).toBeVisible();

  await documents.getByRole("link", { name: "refunds.md" }).click();
  await expect(page.getByText("Returned items get a full refund within 30 days.")).toBeVisible();
  await page.getByRole("button", { name: "Change access" }).click();
  await dialog.getByLabel("Access").click();
  await page.getByRole("option", { name: "Chosen roles and people" }).click();
  await expect(dialog.getByRole("button", { name: "Save" })).toBeDisabled();
  await dialog.getByRole("checkbox", { name: "Admins" }).click();
  await dialog.getByRole("button", { name: "Save" }).click();
  await expect(page.getByText("Admins, Owners")).toBeVisible();

  await page.getByRole("link", { name: "Handbook" }).click();
  await page.getByRole("tab", { name: "Test retrieval" }).click();
  await page.getByLabel("Question").fill("Is there a full refund?");
  await page.getByRole("button", { name: "Search" }).click();
  const results = page.getByRole("region", { name: "Results" });
  await expect(results.getByText("Score 1.00")).toBeVisible();
  await expect(results.getByText(/number 1 by meaning .* number 1 by words \(full, refund\)/)).toBeVisible();
  expect(errors).toEqual([]);
});

test("let an agent cite a document, continue a conversation and manage its memory", async ({
  page,
}) => {
  const { call, errors, project, provider } = await start(page);
  const base = await call("POST", "/knowledge-bases", {
    project_id: project.id,
    name: "Handbook",
    embedding: { provider_id: provider.id, model: "mock-embedding-1", dimensions: 256 },
  });
  const document = await call(
    "POST",
    `/knowledge-bases/${base.id}/documents?name=${refunds.name}`,
    refunds.buffer,
  );
  await expect
    .poll(async () => (await call("GET", `/documents/${document.id}`)).status)
    .toBe("ready");
  await page.reload();

  await page.getByRole("link", { name: "Agents", exact: true }).click();
  await page.getByRole("link", { name: "Create agent" }).first().click();
  await page.getByLabel("Name").fill("Handbook helper");
  await page.getByLabel("Project").click();
  await page.getByRole("option", { name: "Support" }).click();
  await page.getByLabel("Model", { exact: true }).click();
  await page.getByRole("option", { name: /Mock/ }).click();
  await page.getByRole("checkbox", { name: "Handbook" }).click();
  await page.getByRole("checkbox", { name: "About each person" }).click();
  await page.getByRole("button", { name: "Create agent" }).click();

  const response = page.getByRole("region", { name: "Response" });
  await page.getByLabel("Message").fill('/tool search_knowledge {"query": "full refund"}');
  await page.getByRole("button", { name: "Run v1" }).click();
  await expect(response.getByRole("link", { name: "refunds.md" })).toBeVisible();
  await expect(response.getByText("Succeeded").first()).toBeVisible();

  await page
    .getByLabel("Message")
    .fill('/tool save_memory {"namespace": "user", "key": "language", "value": "Answers in Urdu"}');
  await page.getByRole("button", { name: "Run v1" }).click();
  await expect(response.getByRole("list", { name: "Earlier turns" })).toContainText(
    "search_knowledge",
  );
  await expect(response.getByText("save_memory", { exact: true })).toBeVisible();
  await expect(response.getByText("Succeeded").first()).toBeVisible();
  await page.getByRole("button", { name: "New conversation" }).click();
  await expect(response.getByRole("list")).toHaveCount(0);

  await page.getByRole("link", { name: "Runs", exact: true }).click();
  await page.getByRole("row", { name: /Handbook helper/ }).last().getByRole("link").first().click();
  await expect(page.getByRole("heading", { name: "Passages found" })).toBeVisible();
  await page.getByRole("link", { name: "refunds.md" }).click();
  await expect(page.getByRole("heading", { name: "refunds.md" })).toBeVisible();

  await page.getByRole("link", { name: "Knowledge Hub" }).first().click();
  await page.getByRole("tab", { name: "Memory" }).click();
  await expect(page.getByText("Answers in Urdu")).toBeVisible();
  await page.getByRole("button", { name: "Edit language" }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("Value").fill("Answers in English");
  await dialog.getByRole("button", { name: "Save" }).click();
  await expect(page.getByText("Answers in English")).toBeVisible();
  await page.getByRole("button", { name: "Delete language" }).click();
  await page.getByRole("alertdialog").getByRole("button", { name: "Delete" }).click();
  await expect(page.getByText("No memories yet")).toBeVisible();
  expect(errors).toEqual([]);
});
