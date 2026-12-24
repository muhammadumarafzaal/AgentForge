# Project status

Updated 2026-12-25.

## Works today

- Registration, sign-in, sessions, invitations by link, five roles, workspaces, projects, audit log
- Tenant isolation by application checks and PostgreSQL row-level security
- Model providers with encrypted keys: OpenAI, Anthropic, Gemini, Ollama and a labelled mock
- Agents with immutable versions, version comparison, fallback models, cost-based routing, limits and
  retries
- Optional JSON Schema for the final answer, checked by the platform on every provider
- MCP registry: servers over HTTP or operator-provided stdio, discovery, review of every tool definition, a
  policy and project limits per tool, trial calls, and use by agents
- Runs in a background worker with live streaming, cancellation, a timeline, tokens and estimated cost
- Overview of runs, success rate, duration and cost

## In progress

- Phase 3: Workflow Studio and approvals
- Phase 4: Knowledge Hub and memory

## Tests

| Suite | Result | Date |
| --- | --- | --- |
| API (pytest) | 220 passed | 2026-12-25 |
| Web units (Vitest) | 30 passed | 2026-12-25 |
| Browser (Playwright): register to run history | 1 passed | 2026-12-25 |

## Known gaps

- **No real model provider has been called.** The adapters are tested against recorded wire formats only.
- Password recovery and invitation emails need an SMTP server (`SMTP_HOST`). Without one, recovery is hidden
  and invitations produce a link to share. They were tested against a local test server only.
- An MCP tool whose policy is "needs an approval" is refused during a run until approvals arrive with phase 3.
- MCP servers can use a credential in a header. OAuth is not supported. Only the bundled demo server has been
  tried, no third-party server.
- Each run is independent: agents do not remember earlier messages.

## Required credentials

None to run the application. To use a hosted model, an organization adds its own provider key under
Integrations. It is stored encrypted.

## Next

Phases 5 to 8 of the [roadmap](ROADMAP.md): evaluation, observability, deployment and governance, and SaaS
readiness.
