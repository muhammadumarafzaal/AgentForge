# Architecture

AgentForge is a modular monolith with a separately scalable execution worker. Both processes run the
same Python package and share one PostgreSQL database.

```mermaid
flowchart LR
  B[Browser] -->|same origin| W[Next.js web]
  W -->|/api/v1 proxy| A[FastAPI control plane]
  A -->|SQL, app role, RLS| P[(PostgreSQL + pgvector)]
  A -->|enqueue run id| R[(Redis)]
  R -->|job| X[Execution worker]
  X -->|LangGraph run| G[Model gateway]
  G --> L[OpenAI / Anthropic / Gemini / Ollama / mock]
  X -->|tools| M[MCP servers]
  X -->|run, traces, usage| P
  X -->|run events| R
  R -->|SSE| A
```

## Control plane and execution plane

The **control plane** (`agentforge.main`) handles identity, tenancy, configuration and reads. It never
calls a model provider during a run. It validates a request, writes a `queued` run, enqueues the run
id and returns.

The **execution plane** (`agentforge.worker`) loads the run and its immutable agent version, executes
it with LangGraph, and publishes events to a Redis stream. The API relays that stream to the browser
over Server-Sent Events, so a dropped connection resumes from the last event id and never affects the
run itself.

## Tenant isolation

Isolation has two independent layers.

1. **Application authorization.** Every request resolves an organization membership and a role. Each
   endpoint declares the permission it needs.
2. **Row-level security.** The API and worker connect as `agentforge_app`, which owns no tables and
   cannot bypass RLS. Each transaction sets `app.org_id` and `app.user_id`; policies compare them with
   the row. With no organization set, a query on a tenant table returns no rows.

A missing `WHERE` clause therefore fails closed. Composite foreign keys that include
`organization_id` stop a row in one tenant from referencing a row in another.

## Tools

Every kind of tool is a source in `execution/toolbox.py` that turns an agent version into callable tools for one
run. The model only names a tool. Whether it runs is decided by code at the time of the call.

MCP servers are contacted only by the worker, for discovery, trial calls and runs. The API stores a request and
the browser polls for the result, so a slow server never holds an API connection. A server that fails
repeatedly is paused for a short time.

## Decisions

| Decision | Reason |
| --- | --- |
| Own provider adapters, not LiteLLM | Four providers are in scope. Thin adapters keep capability differences explicit and keep credentials out of a third-party layer's logging. Anthropic goes through its official SDK, the others through `httpx`. |
| arq on Redis for jobs | Redis is already required for streaming and rate limits. Run state lives in PostgreSQL, so the queue can be replaced. |
| Agent versions are append-only | Runs, evaluations and deployments must refer to configuration that cannot change. The application role has no UPDATE or DELETE privilege on them. |
| Cookie sessions through a same-origin proxy | Tokens stay in `httpOnly` cookies, out of reach of scripts, and no CORS setup is needed. |
| Mock provider is a separate provider type | Mock output is stored and shown as mock. It is never a silent fallback for a real provider. |
