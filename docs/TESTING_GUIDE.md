# Testing guide

| Suite | Tool | Location | Needs |
| --- | --- | --- | --- |
| API | pytest, HTTPX | `apps/api/tests` | PostgreSQL, Redis |
| Web units | Vitest | `apps/web/tests` | nothing |
| Browser | Playwright | `apps/web/e2e` | the whole application |

CI runs all three on every push. The browser tests run there against the container images.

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

## What a change needs

- A test that fails without the change.
- For a new resource: another organization gets 404, and a role without the permission gets 403.
- For a new failure mode: a test that causes the failure and checks what the user sees.
