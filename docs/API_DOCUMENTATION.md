# API

Every feature of the web app uses this REST API. The complete, always current reference of endpoints and fields
is the OpenAPI document of a running instance: `/api/v1/openapi.json`, or `/api/v1/docs` to browse it. This page
explains what applies to all of them.

> The API is not stable yet. Until version 1.0, fields and endpoints can change between releases.

## Authentication

Programs call a deployment with an API key, as described under [Deployments](#deployments). Everything else uses the
session of a signed-in person. `POST /auth/register` and `POST /auth/login` set two `httpOnly`
cookies: an access token that lasts 15 minutes, and a refresh token that `POST /auth/refresh` exchanges for new
ones.

| Header | When |
| --- | --- |
| `X-AgentForge-Client: web` | On every request that changes data. It proves that the request does not come from a form on another site. |
| `X-Organization-Id: <uuid>` | On everything that belongs to an organization. `GET /auth/me` lists yours under `memberships`. |

```bash
API=http://localhost:3000/api/v1

curl -s -c cookies.txt -H 'X-AgentForge-Client: web' -H 'Content-Type: application/json' \
  -d '{"name": "Ada", "email": "ada@example.com", "password": "correct-horse-battery"}' $API/auth/register
curl -s -b cookies.txt $API/auth/me
curl -s -b cookies.txt -H "X-Organization-Id: $ORG" $API/projects
```

What a person may do depends on their role in that organization:

| Role | Adds |
| --- | --- |
| Viewer | read |
| Evaluator | start and cancel runs, manage datasets and evaluators, run experiments and rate answers |
| Developer | change projects, agents, workflows and knowledge, deploy and roll back |
| Admin | decide approvals, manage members, workspaces, model providers, MCP servers, API keys and webhooks, read the audit log |
| Owner | make other people owners, set limits for the organization |

## Errors

Every error has the same shape. Use `code` in programs, since `message` is written for people and can change.
Quote `request_id` when you report a problem. It is also in the server log.

```json
{
  "error": {
    "code": "validation_error",
    "message": "The request is invalid.",
    "details": [{ "loc": ["body", "name"], "message": "Field required", "type": "missing" }],
    "request_id": "0f8c..."
  }
}
```

| Status | Meaning |
| --- | --- |
| 401 | Not signed in, or the session has ended |
| 403 | Your role does not allow this, or a required header is missing |
| 404 | It does not exist, or you may not know that it does |
| 409 | It conflicts with the current state, for example a name that is taken |
| 422 | The request is invalid |
| 429 | Too many requests, or `quota_exceeded`. Wait for the number of seconds in `Retry-After` |

## Lists

Lists that can grow take `limit` (1 to 100, default 25) and `offset`, and return
`{"items": [...], "total": 42, "limit": 25, "offset": 0}`. Short lists, such as model providers, are plain arrays.

## Runs

A run is asynchronous. `POST /agent-runs` answers `202` at once with a `queued` run, and a worker executes it.

```bash
curl -s -b cookies.txt -H 'X-AgentForge-Client: web' -H "X-Organization-Id: $ORG" \
  -H 'Content-Type: application/json' -H 'Idempotency-Key: order-4711' \
  -d "{\"agent_id\": \"$AGENT\", \"input\": \"Hello\"}" $API/agent-runs
```

- `agent_version_id` selects a version. Without it the latest one runs.
- `Idempotency-Key` makes a retry safe: the same key with the same request returns the run that already exists,
  and with a different request it returns `409 idempotency_mismatch`.
- `POST /agent-runs/{id}/cancel` stops a run.
- `thread_id` makes the run a turn of a conversation, created with `POST /threads`. A conversation takes one turn at a
  time and answers `409 thread_busy` until the current one has ended.
- `output_hidden` is `true` when the run used documents or personal memory that you may not read. Its output, tool data
  and passages are then left out.
- `citations` lists the passages that were found, by the numbers the answer uses.
- `cost_usd` is `null` when the price of a model is not known. It is an estimate and never an invoice.
- `is_mock` is `true` when any part of the output came from the mock provider.

### Live events

`GET /agent-runs/{id}/events` is a stream of server-sent events. Each event has an id. Send the last one you
received as `Last-Event-ID` to continue after a lost connection. A run does not depend on anyone listening.

| Event | Data |
| --- | --- |
| `run.started` | |
| `text.delta` | `text`, the next part of the answer |
| `model.completed`, `model.failed` | `provider`, `model`, `attempt`, `input_tokens`, `output_tokens`, `latency_ms`, `error` |
| `tool.started` | `call_id`, `name`, `arguments` |
| `tool.completed` | `call_id`, `name`, `status`, `output`, `latency_ms` |
| `approval.requested` | `approval_id`, `title`, `expires_at` |
| `run.resumed` | |
| `run.succeeded`, `run.failed`, `run.cancelled` | `output`, `error_code`, `error_message`. The stream then ends |

Events are kept for an hour after a run ends. After that the stream contains only the final event.

## Deployments

A deployment gives an agent or a workflow a fixed address and runs exactly the version that was deployed. Create one
and an API key under Deployments, or with `POST /deployments` and an `agent_id` or a `workflow_id`. The key is shown
once. It works only on the addresses below, and only for the deployment or organization it was created for.

```bash
curl -s -H "Authorization: Bearer $AGENTFORGE_KEY" -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: ticket-4711' \
  -d '{"input": "Where is my order?"}' https://agents.example.com/api/v1/deployments/support/invoke
```

The `input` is text for an agent, and an object with the fields of the Start step for a workflow, such as
`{"input": {"order": 4711}}`. Anything else answers `422 invalid_input`.

| `mode` | Answer |
| --- | --- |
| `sync` (default) | `200` with the result. If the run takes longer than `wait_seconds`, `202` with its address in `Location` |
| `async` | `202` at once, with the address in `Location` |
| `stream` | Server-sent events: `run.created`, `run.started`, `text.delta`, `approval.requested`, and the final event |

- `GET /deployments/{slug}/runs/{id}` and `.../events` return a run that the same key started. They need the scope
  for reading runs.
- `RateLimit-*` headers tell how many calls are left in the current minute.
- A paused deployment answers `409 deployment_paused`. If something a workflow uses is gone, such as an archived agent,
  the answer is `409 deployment_unavailable`, and the log of the API says what is missing.
- A workflow sends no `text.delta`. Its callers do not see its steps, and when it fails they get the error code without
  the message, which names a step.
- A key acts for no person, so its runs do not find documents that are limited to certain people.
- Deploying another version and rolling back both create a new revision, so the history shows what ran at any time.

## Evaluation

A dataset is a list of examples. Every change creates a version, and an experiment refers to exactly one. To
import CSV, JSON or JSON Lines, send the file to `POST /datasets/import-preview?format=...`, which returns the usable
examples and an error for every other row, and save the examples with `POST /datasets/{id}/versions`.

`POST /experiments` runs every example with up to five agent versions and applies the chosen evaluators. It answers
`202`. Follow it at `/experiments/{id}/events`.

- `gate` holds thresholds for metrics. When the experiment ends, `passed` says whether all were met.
- `GET /experiments/compare` compares two agent versions example by example, with a 95 % interval for the difference. It
  gives no verdict on fewer than six examples or when any result comes from the mock provider.
- The status `paused` means that a limit of the organization was reached. Continue with `POST /experiments/{id}/resume`.
- `GET /agent-runs?experiment_id=...` lists the runs of an experiment. Other lists leave them out.

> The runs of an experiment are real. Tools take effect, and every call is counted and paid for.

## Webhooks

AgentForge sends a `POST` for these events, of one deployment or of the whole organization:

| Event | Data |
| --- | --- |
| `run.succeeded`, `run.failed` | `run_type` (`agent` or `workflow`), `run_id`, `status`, the version and the usage |
| `approval.requested` | `approval_id`, `kind`, `run_type`, `run_id`, `workflow_run_id`, `expires_at` |

The body holds neither input nor output, and does not say what is to be approved. Read that with the id. The agent runs
inside a workflow are not announced on their own, and the runs of an experiment not at all.

Requests are signed as described by [Standard Webhooks](https://www.standardwebhooks.com), whose libraries can verify
them. Check the signature, and use `webhook-id` to ignore an event that arrives twice. Any `2xx` answer counts as
received. Otherwise there are five more attempts within about nine hours. After 20 failures in a row the webhook is
turned off. After a change of the secret, requests carry signatures of the old and the new one for 24 hours.

## Limits

`GET /usage` returns what the organization used today and this month next to its limits: runs in progress, runs per
day, and runs, tokens and cost per month. When one is reached, new runs get `429 quota_exceeded` with the limit and the
time it resets. Runs that have started continue, so tokens and cost can end a little above their limit. A workflow run
counts as one run, whatever it starts.

## Traces and analytics

`GET /observability/traces` finds runs by time, status, agent, workflow, model, tool, cost, duration or text, and
`GET /observability/traces/{id}` returns the steps of one as a tree. `GET /observability/analytics` and
`GET /observability/errors` summarize a period. Runs of experiments appear only when `experiment_id` is given.

## Approvals

A run whose next action needs a person has the status `waiting_approval`. `GET /approvals?status=pending` lists the
open requests with the exact action. Owners and admins answer with
`POST /approvals/{id}/decision` and `{"approved": true, "comment": "..."}`. The first decision is final: a second one
gets `409 already_decided`, and one that comes too late `409 approval_expired`.

## Workflows

`POST /workflows/validate` returns the problems of a definition, each with its step and field. Creating a workflow or a
version with problems answers `422 invalid_workflow` with the same list.

`POST /workflow-runs` starts a run in the same way as an agent run, with `workflow_id` and an `input` object. Its events
are at `/workflow-runs/{id}/events`: `node.<status>` for every step, `run.waiting_approval`, and the events of a run
above except those of models and tools. A run that failed continues with `POST /workflow-runs/{id}/resume`, if the limits
of the organization allow it. If a step
was cut off and may already have had an effect, the answer is `409 confirm_repeat`; send `{"repeat_interrupted": true}`
to run it again.

## Documents

Upload a file as the raw request body, with its name in the query:

```bash
curl -s -b cookies.txt -H 'X-AgentForge-Client: web' -H "X-Organization-Id: $ORG" \
  --data-binary @handbook.pdf "$API/knowledge-bases/$BASE/documents?name=handbook.pdf"
```

The answer is `202` while the worker reads the file, or `200` when the knowledge base already has exactly this content.
Read `/documents/{id}` until `status` is `ready` or `failed`. `POST /knowledge-bases/{id}/search` returns the passages a
question finds, with the reasons for their rank.

## Exporting and deleting an organization

Only owners can do this.

- `POST /organizations/current/exports` starts an export and answers `202`. List your exports with `GET` on the same
  address, and once one is `ready`, fetch the ZIP archive from `.../exports/{id}/download`. It is deleted after 24 hours.
  An export holds what the person who requested it may see, so nobody else can download it.
- `POST /organizations/current/deletion` with the exact `name` and your `password` schedules the deletion in seven days.
  Until then, `DELETE` on the same address cancels it. `deletion_at` in the session and the organization shows the date.

## MCP servers

Contacting an MCP server also happens in the worker. `POST /mcp-servers/{id}/test` and `/discover` answer `202`;
read the server again until `checking` is `false`. `POST /mcp-tools/{id}/calls` returns the id of a trial call,
whose result is kept for ten minutes.

To enable a tool, send the `schema_hash` that you reviewed. If the server changed the tool in the meantime, the
answer is `409 tool_changed`.
