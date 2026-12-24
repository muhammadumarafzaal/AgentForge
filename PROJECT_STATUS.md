# Project status

Updated 2026-12-25.

## Works today

- Registration, sign-in, sessions, invitations by link, five roles, workspaces, projects, audit log
- Tenant isolation by application checks and PostgreSQL row-level security
- Model providers with encrypted keys: OpenAI, Anthropic, Gemini, Ollama and a labelled mock
- Agents with immutable versions, version comparison, fallback models, cost-based routing, limits and
  retries
- Optional JSON Schema for the final answer, checked by the platform on every provider
- Runs in a background worker with live streaming, cancellation, a timeline, tokens and estimated cost
- Overview of runs, success rate, duration and cost

## In progress

- Phase 3: Workflow Studio and approvals
- Phase 4: MCP registry, Knowledge Hub and memory

## Tests

| Suite | Result | Date |
| --- | --- | --- |
| API (pytest) | 107 passed | 2026-12-25 |
| Web units (Vitest) | 19 passed | 2026-12-25 |
| Browser (Playwright): register to run history | 1 passed | 2026-12-25 |

## Known gaps

- **No real model provider has been called.** The adapters are tested against recorded wire formats only.
- Invitations produce a link to share. Nothing is sent by email, and there is no password recovery, because
  no email service is integrated.
- Each run is independent: agents do not remember earlier messages.

## Required credentials

None to run the application. To use a hosted model, an organization adds its own provider key under
Integrations. It is stored encrypted.

## Next

Phases 5 to 8 of the [roadmap](ROADMAP.md): evaluation, observability, deployment and governance, and SaaS
readiness.
