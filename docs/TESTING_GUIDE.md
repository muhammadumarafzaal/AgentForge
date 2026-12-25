# Testing guide

| Suite | Tool | Location | Needs |
| --- | --- | --- | --- |
| API | pytest, HTTPX | `apps/api/tests` | PostgreSQL, Redis |
| Web units | Vitest | `apps/web/tests` | nothing |
| Browser | Playwright | `apps/web/e2e` | the whole application |
| Load | Locust | `loadtest` | the API and a worker, not part of CI |

CI runs the first three on every push to `main` and to branches named `ci/...`. The browser tests run there against
the container images, followed by a backup and a restore of the database. On a small computer, pushing to a
`ci/...` branch is faster than running everything locally.

## API tests

```bash
docker compose up -d --wait
cd apps/api
uv run pytest -n 2                     # everything, on two processes
uv run pytest tests/test_tenancy.py    # one file
```

Tests run against a real PostgreSQL server and connect as the restricted application role, so row-level
security is part of every test. Each process gets a database cloned from a migrated template. The template
is rebuilt when a migration changes. Your development database is never touched.

Set `TEST_SLOT` to a different number from 0 to 6 to run the suite from two checkouts at once.

**Models are scripted.** `tests/support.py` has `ScriptedProvider`, which plays back exact model turns,
including errors and delays. It makes agent behaviour testable without a network. Provider adapters are
tested against recorded wire formats. No automated test calls a real provider, so a passing suite does not
prove that a provider accepts our requests today.

MCP tests start the demo server in `examples/mcp-demo-server` and talk to it over HTTP and stdio.

## Browser tests

```bash
export MCP_ALLOWED_HOSTS=mcp-demo:8722 E2E_MCP_URL=http://mcp-demo:8722/mcp
docker compose --profile app build
docker compose --profile app --profile demo up -d --wait
cd apps/web
npx playwright install chromium        # once, or set E2E_BROWSER=chrome to use an installed Chrome
npm run test:e2e
```

`E2E_BASE_URL` changes the address, which is `http://localhost:3000` by default. Each test registers its own
account, so the tests can run repeatedly against the same database. After a failure, open the trace with
`npx playwright show-trace <path>`.

`assistant.spec.ts` starts a scripted model server on port 11434, which must be free, and speaks to it through the
Ollama adapter. `E2E_OLLAMA_URL` is its address as the worker sees it, `http://127.0.0.1:11434` by default. When the
application runs in containers, use `http://host.docker.internal:11434` and add `host.docker.internal:11434` to
`OLLAMA_ALLOWED_HOSTS`.

`accessibility.spec.ts` checks every page with axe, in the dark and the light theme. Add new pages to its list.

## Load test

```bash
uvx --from locust locust -f loadtest/locustfile.py --headless --host http://127.0.0.1:8000 -u 20 -r 10 -t 60s
```

It registers four organizations and leaves them there, so use a test installation. Three of four users look at the overview,
runs, an agent and the usage page. The fourth calls a deployment and waits for the answer. Only the mock provider is
used, so the numbers show what the platform adds, not how fast a model is.

Measured on 25 December 2026 with one API process, one worker, PostgreSQL, Redis and Locust itself all on one laptop with
two cores (Intel i7-7600U), for a minute each:

| Users | Requests per second | Pages, median / 95 % | Call of a deployment, median / 95 % | Failed |
| --- | --- | --- | --- | --- |
| 20 | 8 | 50–120 ms / 360–580 ms | 0.7 s / 1.8 s | 0 of 494 |
| 60 | 16 | 0.9–1.3 s / 1.5–2.2 s | 3.6 s / 5.6 s | 0 of 934 |

With 60 users this machine was at its limit. No larger installation has been measured, nor how several API processes or
workers share the load.

## Scenarios that must stay covered

| Scenario | Test |
| --- | --- |
| Access across organizations is denied | `test_tenancy.py` |
| People without the permission cannot edit agents | `test_agents.py::test_agents_are_isolated_and_role_restricted` |
| Invalid model output is handled | `test_output_schema.py`, `test_gateway.py::test_truncated_stream_is_reported_as_bad_output` |
| Tool permissions are enforced | `test_mcp.py::test_denied_and_disabled_tools_cannot_be_used` |
| Workflows branch | `test_workflow_runs.py::test_branches_follow_the_data` |
| Workflow steps are retried | `test_workflow_runs.py::test_retries_record_every_attempt` |
| Workflows resume from a checkpoint | `test_workflow_runs.py::test_after_a_crash_completed_nodes_are_not_repeated` |
| MCP failures are contained | `test_mcp.py::test_a_crashed_server_fails_the_call_and_then_fails_fast` |
| Searches respect the access to documents | `test_knowledge.py::test_a_restricted_workspace_hides_its_knowledge`, `TestRestrictedDocuments` |
| Metrics have the expected values | `test_evaluation_metrics.py`, `test_evaluation_statistics.py` |
| Traces are created | `test_traces.py` |
| Secrets stay out of logs | `test_deployments.py::test_the_key_never_reaches_the_log`, `test_mcp.py::test_the_credential_is_sent_but_never_shown` |
| Quotas and rate limits apply | `test_usage.py`, `test_deployments.py::test_rate_limits_of_the_key_and_the_deployment` |
| An approval blocks a sensitive action | `test_approvals.py::test_an_approval_blocks_the_action_until_it_is_given` |
| A deployment uses the version that was chosen | `test_deployments.py::test_a_deployment_keeps_its_version_until_someone_deploys_or_rolls_back` |

## What a change needs

- A test that fails without the change.
- For a new resource: another organization gets 404, and a role without the permission gets 403.
- For a new failure mode: a test that causes the failure and checks what the user sees.
