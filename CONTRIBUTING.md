# Contributing

Set up the project with the [quick start](README.md#quick-start) first.

## Checks

Run these before every pull request.

```bash
cd apps/api
uv run ruff check . && uv run ruff format --check .
uv run mypy src --ignore-missing-imports
uv run pytest -n 2
uv run alembic check                  # models and migrations agree

cd ../web
npm run lint && npm run typecheck && npm test
npm run build
npm run test:e2e                      # needs the API, worker and web server
```

API tests use their own databases (`agentforge_test_*`) in the local PostgreSQL server. To run them
from two checkouts at the same time, give each a different `TEST_SLOT` (0 to 6).

## API

- **Every tenant table** inherits `TenantMixin`, references other tenant tables with a composite
  `(organization_id, x_id)` foreign key, and gets its row-level security policy from
  `protect()` in the migration that creates it. Append-only tables get no `UPDATE` or `DELETE`.
- **Every route** depends on `require(Permission.X)`. A resource the caller may not see returns 404.
  Project-scoped resources go through `services/access.py`.
- **Every new resource** gets a cross-tenant test and a role test.
- Changes to persistent configuration are written to the audit log with `services/audit.py`.
- Long work runs in the worker. A request never waits for a model, a tool or a file import.
- A session is never held open across a network call.
- Never log or return a secret. Use `redact()` for anything a user or a tool supplied.
- Output from tools, MCP servers and documents is untrusted data. It never changes which tools may
  run, what a user may see, or whether an approval is needed.
- An unknown cost is `NULL`, never zero. Runs that used the mock provider are marked `is_mock`.

## Web

- Read the guide for the feature you need in `apps/web/node_modules/next/dist/docs/`: this version
  of Next.js differs from earlier ones.
- Components in `src/components/ui` use Base UI: compose with the `render` prop, not `asChild`.
- After changing the API, run `npm run api:types` while it is running. Never edit `api-types.ts`.
- Every page handles loading, empty, error and no-permission states, works from 390 px wide, by
  keyboard, and in both themes.
- Status is always an icon and a word, never colour alone.
- Do not add a control that does nothing. Features that do not exist yet are labelled as such.

## Commits

Use [Conventional Commits](https://www.conventionalcommits.org) with a scope, for example
`feat(api): add agent versions`. Keep each commit to one logical change.
