# API

Every feature of the web app uses this REST API. The complete, always current reference of endpoints and fields
is the OpenAPI document of a running instance: `/api/v1/openapi.json`, or `/api/v1/docs` to browse it. This page
explains what applies to all of them.

> The API is not stable yet. Until version 1.0, fields and endpoints can change between releases.

## Authentication

The API uses the session of a signed-in person. `POST /auth/register` and `POST /auth/login` set two `httpOnly`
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
| Evaluator | start and cancel runs |
| Developer | change projects and agents |
| Admin | manage members, workspaces, model providers and MCP servers, read the audit log |
| Owner | the same as an admin, and can make other people owners |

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
| 429 | Too many requests. Wait for the number of seconds in `Retry-After` |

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
| `run.succeeded`, `run.failed`, `run.cancelled` | `output`, `error_code`, `error_message`. The stream then ends |

Events are kept for an hour after a run ends. After that the stream contains only the final event.

## MCP servers

Contacting an MCP server also happens in the worker. `POST /mcp-servers/{id}/test` and `/discover` answer `202`;
read the server again until `checking` is `false`. `POST /mcp-tools/{id}/calls` returns the id of a trial call,
whose result is kept for ten minutes.

To enable a tool, send the `schema_hash` that you reviewed. If the server changed the tool in the meantime, the
answer is `409 tool_changed`.
