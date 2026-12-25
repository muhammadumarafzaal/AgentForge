import { createServer, type Server } from "node:http";

/** A scripted stand-in for Ollama, because CI has no real model. The API must list its host in
 * OLLAMA_ALLOWED_HOSTS. In containers its address there is not the one this process listens on. */
export const MODEL_SERVER = process.env.E2E_OLLAMA_URL ?? "http://127.0.0.1:11434";

type ChatMessage = { role: string; content: string; tool_name?: string };
export type ModelTurn = { text: string } | { tool: string; arguments: object };
/** Decides about the next turn from the system prompt and the conversation so far. */
export type Script = (system: string, messages: ChatMessage[]) => ModelTurn | "silence";

export async function startModelServer(script: Script): Promise<Server> {
  const server = createServer(async (request, response) => {
    const chunks: Buffer[] = [];
    for await (const chunk of request) chunks.push(chunk as Buffer);
    const { messages } = JSON.parse(Buffer.concat(chunks).toString()) as {
      messages: ChatMessage[];
    };
    const turn = script(messages[0].content, messages.slice(1));
    response.writeHead(200, { "Content-Type": "application/x-ndjson" });
    const send = (body: object) => response.write(`${JSON.stringify(body)}\n`);
    if (turn === "silence") {
      // Never finishes, so the test can stop it.
      send({ message: { content: "Let me think" } });
      return;
    }
    if ("text" in turn)
      for (const word of turn.text.split(/(?<= )/)) send({ message: { content: word } });
    else
      send({
        message: {
          content: "",
          tool_calls: [{ function: { name: turn.tool, arguments: turn.arguments } }],
        },
      });
    send({ done: true, prompt_eval_count: 120, eval_count: 30 });
    response.end();
  });
  const { hostname, port } = new URL(MODEL_SERVER);
  const local = ["127.0.0.1", "localhost"].includes(hostname);
  await new Promise<void>((resolve, reject) => {
    server.once("error", reject);
    server.listen(Number(port), local ? hostname : "0.0.0.0", resolve);
  });
  return server;
}
