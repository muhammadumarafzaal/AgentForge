# Project status

Updated 2026-12-25.

## Works today

- Registration, sign-in, sessions, invitations by link, five roles, workspaces, projects, audit log
- Tenant isolation by application checks and PostgreSQL row-level security
- Model providers with encrypted keys: OpenAI, Anthropic, Gemini, OpenRouter, Groq, Ollama and a labelled mock
- Agents with immutable versions, version comparison, fallback models, cost-based routing, limits and
  retries
- Optional JSON Schema for the final answer, checked by the platform on every provider
- MCP registry: servers over HTTP or operator-provided stdio, discovery, review of every tool definition, a
  policy and project limits per tool, trial calls, and use by agents
- Workflow Studio: a visual editor that also works by keyboard, thirteen step types, server-side validation, immutable
  versions, parallel paths, bounded loops, retries, and runs that continue from their last completed step
- Approvals: a run waits, without using a worker, until an owner or admin decides about the exact action
- Knowledge Hub: PDF, Word, Markdown, HTML, text and CSV files, search by meaning and words, citations, and access
  limits per document that also cover everything produced from it
- Conversations, and long-term memory per person, agent or project
- Runs in a background worker with live streaming, cancellation, a timeline, tokens and estimated cost
- Overview of runs, success rate, duration and cost
- Evaluation Lab: versioned datasets with import and export, evaluators by rule, retrieval, similarity or a judge
  model, experiments with limits, comparisons with confidence intervals, and review by people
- Observability: a trace of every run with its timeline, search by many criteria, latency percentiles, cost and grouped
  errors, deletion of old runs after a chosen time, and optional export by OTLP and to Prometheus
- Deployments: a fixed address for one version of an agent or a workflow, called with an API key and answered at once, later or as a
  stream. History, rollback and pause
- Signed webhooks with retries when a run succeeds, fails or waits for an approval
- Limits on runs, tokens and cost per organization, and plans that an operator assigns
- Six built-in assistants that answer with the organization's own model, see only what the person may see, and
  propose agents and workflows for the person to confirm
- Export of an organization's data, and its deletion after seven days in which it can be stopped

## In progress and blocked

Nothing is in progress: all eight phases of the [roadmap](ROADMAP.md) are built. Trying real model providers waits for
a key, and payments wait for an account with a payment provider.

## Tests

| Suite | Result | Date |
| --- | --- | --- |
| API (pytest, in CI) | 820 passed | 2026-12-25 |
| Web units (Vitest, in CI) | 110 passed | 2026-12-25 |
| Browser (Playwright, in CI, with accessibility checks) | 20 passed | 2026-12-25 |

## Known gaps

- **No real model provider has been called.** The adapters are tested against recorded wire formats only.
- The assistants have only been tried with scripted models. How good their answers are is unknown. They need a real
  provider and refuse the mock one.
- The cost shown for an assistant's answer leaves out the embedding of its searches. The usage page includes it.
- Traces were exported to a local stand-in only. Searching the text of traces reads every run in the period, so it takes
  about two seconds with 40,000 runs. A workflow run that was resumed after a failure counts only the time since then.
- Password recovery and invitation emails need an SMTP server (`SMTP_HOST`). Without one, recovery is hidden
  and invitations produce a link to share. They were tested against a local test server only.
- MCP servers can use a credential in a header. OAuth is not supported. Only the bundled demo server has been
  tried, no third-party server.
- While one parallel path of a workflow waits for an approval, the paths that finished wait with it.
- When a worker crashes, its workflow run continues after up to seven minutes, and its agent runs fail after about 16.
- The workflow editor needs a window at least 1024 pixels wide and has no automatic layout. Fallback models and the
  temperature of a model step can be set only through the API.
- Search compares every passage. A knowledge base is limited to 1,000 documents and 20,000 passages.
- Scanned documents are not read (no OCR), and results are not reranked by a model.
- Storage on S3 was tested against a local stand-in only.
- A person cannot delete their own account in the application.
- The load test has only run on a laptop, where one API process reached its limit at about 16 requests per second.
- Billing is not connected. Plans only set limits. Storage is not measured.
- Deployments can be paused, not deleted. The form offers the first 100 agents or workflows of a project. A cancelled run sends no webhook.
- Experiments use real tools. Calls of a judge are counted but not checked against the limits beforehand.
- Uploads are read by the same workers that execute runs, so many large files delay runs.

## Required credentials

None to run the application. To use a hosted model, an organization adds its own provider key under
Integrations. It is stored encrypted.

## Next

See the [roadmap](ROADMAP.md). First of all: a real model provider.
