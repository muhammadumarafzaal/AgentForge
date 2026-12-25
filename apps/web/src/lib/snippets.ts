import type { InputField } from "./workflow";

export type Snippet = { value: string; label: string; code: string };
type Input = string | Record<string, string | number | boolean>;

export const AGENT_INPUT = "Hello! What can you do?";

/** A value for every field of a workflow. */
export const exampleInput = (fields: InputField[]): Input =>
  Object.fromEntries(
    fields.map(({ name, type }) => [
      name,
      type === "number" ? 1 : type === "boolean" ? true : "Hello",
    ]),
  );

/** The input as a literal. Python differs from JSON and TypeScript only in its booleans. */
function literal(input: Input, booleans = { true: "true", false: "false" }): string {
  if (typeof input === "string") return JSON.stringify(input);
  const fields = Object.entries(input).map(
    ([name, value]) =>
      `${JSON.stringify(name)}: ${typeof value === "boolean" ? booleans[`${value}`] : JSON.stringify(value)}`,
  );
  return `{${fields.join(", ")}}`;
}

/** Programs that call a deployment and print the answer. Each one runs as it is shown, and reads
 * the key from the environment variable AGENTFORGE_API_KEY. */
export function snippets(origin: string, slug: string, input: Input): Snippet[] {
  const base = `${origin}/api/v1/deployments/${slug}`;
  return [
    {
      value: "curl",
      label: "curl",
      code: `curl "${base}/invoke" \\
  -H "Authorization: Bearer $AGENTFORGE_API_KEY" \\
  -H "Content-Type: application/json" \\
  -d '{"input": ${literal(input)}}'`,
    },
    {
      value: "python",
      label: "Python",
      code: `import os
import time

import httpx

DEPLOYMENT = "${base}"

with httpx.Client(
    headers={"Authorization": f"Bearer {os.environ['AGENTFORGE_API_KEY']}"},
    timeout=60,
) as client:
    response = client.post(f"{DEPLOYMENT}/invoke", json={"input": ${literal(input, { true: "True", false: "False" })}})
    run = response.raise_for_status().json()
    # A call waits up to 25 seconds. A run that takes longer has to be followed.
    while run["finished_at"] is None:
        time.sleep(2)
        response = client.get(f"{DEPLOYMENT}/runs/{run['id']}")
        run = response.raise_for_status().json()

print(run["output"] if run["status"] == "succeeded" else run["error"])`,
    },
    {
      value: "typescript",
      label: "TypeScript",
      code: `const DEPLOYMENT = "${base}";

type Run = {
  id: string;
  status: string;
  output: ${typeof input === "string" ? "string | null" : "unknown"};
  error: { code: string; message: string } | null;
  finished_at: string | null;
};

async function request(path: string, body?: object): Promise<Run> {
  const response = await fetch(DEPLOYMENT + path, {
    method: body ? "POST" : "GET",
    headers: {
      Authorization: \`Bearer \${process.env.AGENTFORGE_API_KEY}\`,
      "Content-Type": "application/json",
    },
    body: body && JSON.stringify(body),
  });
  if (!response.ok) throw new Error(await response.text());
  return response.json();
}

let run = await request("/invoke", { input: ${literal(input)} });
// A call waits up to 25 seconds. A run that takes longer has to be followed.
while (run.finished_at === null) {
  await new Promise((resolve) => setTimeout(resolve, 2000));
  run = await request(\`/runs/\${run.id}\`);
}
console.log(run.status === "succeeded" ? run.output : run.error);`,
    },
  ];
}
