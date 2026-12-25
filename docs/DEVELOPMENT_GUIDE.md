# Development guide

Start with the [quick start](../README.md#quick-start). It runs PostgreSQL and Redis in containers and the
three processes on your machine, so that they reload when you change the code.

## Repository

```text
apps/api
  migrations/            Alembic, with row-level security policies
  src/agentforge/
    api/                 routes, request and response schemas, access checks
    core/                settings, database sessions, security, errors, logging
    models/              SQLAlchemy tables
    services/            logic shared by routes
    gateway/             one adapter per model provider
    execution/           agent configuration, tools, LangGraph loop, run lifecycle
    workflows/           definition, validation, compiler, step handlers, checkpoints
    knowledge/           file parsing, passages, embeddings, retrieval
    main.py              API process
    worker.py            worker process
apps/web
  src/app/               pages
  src/components/        shared and feature components, ui/ holds the primitives
  src/lib/               API client, event stream, form mapping
infra/postgres           creates the restricted database role
examples/mcp-demo-server MCP server with well-behaved and hostile tools
```

## How a run works

1. `POST /api/v1/agent-runs` stores a `queued` run and puts its id on the queue.
2. The worker claims the run, loads the agent version and resolves its tools.
3. LangGraph alternates between the model and its tools until the model answers or a limit is reached.
4. Every model call and tool call is stored, and each step is published to a Redis stream.
5. `GET /api/v1/agent-runs/{id}/events` relays that stream. A reconnecting browser sends the last event id
   it saw and continues from there.

## Common tasks

**Add a table.** Write the model, run `uv run alembic revision --autogenerate -m "..."`, call `protect()` for
the new table in the migration, then `uv run alembic upgrade head` and
`uv run python scripts/schema_doc.py`.

**Add an endpoint.** Put the schemas and the route next to the related ones, depend on
`require(Permission.X)`, then run `npm run api:types` in `apps/web` while the API is running.

**Add a kind of tool.** Write a function that returns `BoundTool` objects for a run and add it to `SOURCES`
in `execution/toolbox.py`.

**Add a workflow step type.** Add its node and configuration to `workflows/definition.py`, write a handler in
`workflows/nodes/` and list it in `HANDLERS`. In the web app, add it to `lib/workflow.ts`, `node-settings.tsx` and the
palette in `editor.tsx`.

**Add a model provider.** Implement `ModelProvider` in `gateway/`, declare its capabilities, and register it
in `gateway/factory.py`.

## Working without a provider key

The mock provider calls no model. It repeats the input, labelled as mock output. The input
`/tool calculator {"expression": "6 * 7"}` makes it request that tool, which exercises the whole path.

For a free local model, run Ollama and connect it under **Integrations**. Its address must be listed in
`OLLAMA_ALLOWED_HOSTS`.

## Free hosted models

These providers offer free use. Create a key on their site and enter it under **Integrations**, not in `.env`.
Models and limits change often: this was the state on 25 December 2026, taken from the providers' pages. None of
them has been called from this project yet.

| Provider | Models to start with | Limits |
| --- | --- | --- |
| [Gemini](https://aistudio.google.com/apikey) | `gemini-3.8-flash`; `gemini-embedding-2` for documents | Shown in AI Studio |
| [OpenRouter](https://openrouter.ai/settings/keys) | `z-ai/glm-5.3:free`, and others ending in `:free` | 20 requests a minute, 50 a day |
| [Groq](https://console.groq.com/keys) | `openai/gpt-oss-120b` | Shown in the Groq console |

- An agent can name one of them as its model and another as its fallback.
- OpenRouter and Groq cannot embed documents here. Use Gemini, OpenAI or Ollama for a knowledge base.
- Google may use what is sent to its free tier to improve its products. Do not send private data to a free
  tier without reading the provider's terms.
- The limits are enough to try things out, not to serve users.

## Trying MCP

The demo server offers tools that behave well and tools that do not. Set `MCP_ALLOWED_HOSTS=127.0.0.1:8722` in
`.env`, restart the API and the worker, and start it from `apps/api`:

```bash
uv run python ../../examples/mcp-demo-server/server.py --port 8722
```

Register `http://127.0.0.1:8722/mcp` under **MCP Registry**. When everything runs in containers, set
`MCP_ALLOWED_HOSTS=mcp-demo:8722`, start `docker compose --profile app --profile demo up -d --wait` and register
`http://mcp-demo:8722/mcp`.

## Troubleshooting

| Symptom | Cause |
| --- | --- |
| A run stays `queued` | The worker is not running. It also exits when Redis restarts. |
| Port 3000 is taken | `npm run dev -- -p 3100`, and set `WEB_ORIGIN` to match. |
| `permission denied for table` | The migration did not call `protect()` or `grant()`. |
| A query unexpectedly returns nothing | No organization is set on the session. |
| Ports 55433 or 56380 are taken | Change the port mapping in `docker-compose.yml` and the matching value in `.env`. |
