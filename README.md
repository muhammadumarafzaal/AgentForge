# AgentForge

A multi-tenant platform for building, running, evaluating and deploying AI agents.

> **Status: feature complete for its first version, not yet used in production.** No real model provider has been
> called so far. [PROJECT_STATUS.md](PROJECT_STATUS.md) lists what works and every known gap.

## Stack

| Layer | Technology |
| --- | --- |
| Web | Next.js (App Router), TypeScript, Tailwind CSS, TanStack Query, React Flow |
| API | FastAPI, Pydantic, SQLAlchemy, Alembic |
| Execution | arq workers, LangGraph, MCP |
| Data | PostgreSQL with pgvector and row-level security, Redis |

## Quick start

To try it, you need Docker and Python.

```bash
python scripts/bootstrap_env.py        # writes .env with generated secrets
docker compose --profile app up -d --build --wait
```

Open http://localhost:3000 and create an account. No model provider key is needed: the built-in **mock**
provider returns clearly labelled canned output. To use a real model for free, see
[Free hosted models](docs/DEVELOPMENT_GUIDE.md#free-hosted-models).

## Development

Requirements: Docker, Python 3.12, [uv](https://docs.astral.sh/uv/), Node.js 22.

```bash
python scripts/bootstrap_env.py
docker compose up -d --wait            # PostgreSQL and Redis only

cd apps/api
uv sync
uv run alembic upgrade head
uv run uvicorn agentforge.main:app --port 8000
uv run arq agentforge.worker.WorkerSettings   # in a second terminal

cd ../web
npm ci
npm run dev                            # http://localhost:3000
```

## Documentation

- [Architecture](docs/ARCHITECTURE.md)
- [Development guide](docs/DEVELOPMENT_GUIDE.md)
- [API](docs/API_DOCUMENTATION.md)
- [Database schema](docs/DATABASE_SCHEMA.md)
- [Testing guide](docs/TESTING_GUIDE.md)
- [Deployment guide](docs/DEPLOYMENT_GUIDE.md)
- [Security](SECURITY.md)
- [Contributing](CONTRIBUTING.md)
- [Project status](PROJECT_STATUS.md)
- [Roadmap](ROADMAP.md)

## License

[MIT](LICENSE)
